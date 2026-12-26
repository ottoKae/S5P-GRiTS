"""Read local windows and unpaired Sentinel-5P observations from a Parquet catalog."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
import xarray as xr
import zarr

from .catalog import resolve_store_path
from .grid import (
    LOGICAL_PIXELS,
    PARENT_PIXELS,
    PIXEL_SIZE_DEGREES,
    parent_id,
    parse_grid_id,
)
from .products import PRODUCTS, product_spec
from .store import validate_observations


def _polygon(geojson):
    obj = geojson if isinstance(geojson, dict) else json.loads(Path(geojson).read_text("utf-8"))
    if "crs" in obj:
        raise ValueError("Use RFC 7946 GeoJSON in WGS84 longitude, latitude order")
    features = obj["features"] if obj["type"] == "FeatureCollection" else [obj]
    polygons = []
    for feature in features:
        geom = feature.get("geometry", feature)
        if not geom or geom["type"] not in {"Polygon", "MultiPolygon"}:
            raise ValueError("Expected a Polygon or MultiPolygon")
        polygon = shapely.geometry.shape(geom)
        if polygon.is_empty or not polygon.is_valid:
            raise ValueError("Invalid or empty GeoJSON polygon")
        polygons.append(polygon)
    if not polygons:
        raise ValueError("Empty GeoJSON collection")
    return shapely.union_all(polygons)


def _area(point, size, bbox, geojson):
    if sum(v is not None for v in (point, bbox, geojson)) != 1:
        raise ValueError("Specify exactly one of point, bbox or geojson")
    if size not in (1, 3, 5, 7) or (size != 1 and point is None):
        raise ValueError("Point size must be 1, 3, 5 or 7")
    # Signed global pixel indices increase eastward and southward.
    n = LOGICAL_PIXELS
    if point is not None:
        lon, lat = point
        if not (-180 <= lon < 180 and -90 < lat <= 90):
            raise ValueError("Point outside the global grid")
        offsets = np.arange(size) - size // 2
        x = math.floor(round(lon * n, 9)) + offsets
        y = math.floor(round(-lat * n, 9)) + offsets
        if x[0] < -180 * n or x[-1] >= 180 * n or y[0] < -90 * n or y[-1] >= 90 * n:
            raise ValueError("Point or neighborhood outside the global grid")
        return x, y, np.ones((size, size), dtype=bool)

    polygon = _polygon(geojson) if geojson is not None else None
    west, south, east, north = polygon.bounds if polygon is not None else bbox
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError("Invalid WGS84 bounds or antimeridian crossing")
    x = np.arange(math.floor(west * n), math.ceil(east * n))
    y = np.arange(math.floor(-north * n), math.ceil(-south * n))
    lon, lat = (x + 0.5) / n, -(y + 0.5) / n
    if polygon is None:
        x = x[(lon >= west) & (lon < east)]
        y = y[(lat > south) & (lat <= north)]
    else:
        x = x[(lon >= west) & (lon <= east)]
        y = y[(lat >= south) & (lat <= north)]
    if max(len(x), len(y)) > PARENT_PIXELS:
        raise ValueError(f"Split the query into windows of at most {PARENT_PIXELS} rows and columns")
    selected = np.ones((len(y), len(x)), dtype=bool)
    if polygon is not None:
        selected = shapely.intersects_xy(polygon, (x + 0.5) / n, -(y[:, None] + 0.5) / n)
    if not selected.any():
        raise ValueError("No grid cell centers in the requested area")
    return x, y, selected


def _intersection(row, area):
    """Return matching destination and parent array slices for this catalog window."""
    x, y, selected = area
    n = LOGICAL_PIXELS
    if getattr(row, "task_kind", "grid") == "site_window":
        cell = parse_grid_id(row.parent_grid_id.removesuffix("_5D"))
        west, north = row.window_west, row.window_north
        width, height = int(row.window_width), int(row.window_height)
        if (row.parent_west, row.parent_south) != (cell.parent_west, cell.parent_south):
            raise ValueError("Catalog parent mismatch")
    else:
        cell = parse_grid_id(row.grid_id)
        if cell.parent_grid_id != row.parent_grid_id:
            raise ValueError("Catalog parent mismatch")
        west, north, width, height = cell.west, cell.north, n, n
    parent_x, parent_y = cell.parent_west * n, -cell.parent_north * n
    left, top = round(west * n), round(-north * n)
    right, bottom = left + width, top + height
    if not (
        parent_x <= left < right <= parent_x + PARENT_PIXELS
        and parent_y <= top < bottom <= parent_y + PARENT_PIXELS
    ):
        raise ValueError("Catalog window outside its parent")
    left, right = max(left, x[0]), min(right, x[-1] + 1)
    top, bottom = max(top, y[0]), min(bottom, y[-1] + 1)
    if left >= right or top >= bottom:
        return None
    dst = slice(top - y[0], bottom - y[0]), slice(left - x[0], right - x[0])
    if not selected[dst].any():
        return None
    src = slice(top - parent_y, bottom - parent_y), slice(left - parent_x, right - parent_x)
    return dst, src


def _frames(catalog, data_root, products, processing, band, start, end, area):
    x, y, selected = area
    parents = {
        parent_id(int(j // LOGICAL_PIXELS), int(i // LOGICAL_PIXELS))
        for i in (x[0], x[-1])
        for j in (-y[0] - 1, -y[-1] - 1)
    }
    if isinstance(products, str):
        products = [products]
    specs = [product_spec(key, processing) for key in (PRODUCTS if products is None else products)]
    filters = [
        ("parent_grid_id", "in", sorted(parents)),
        ("collection_id", "in", [spec.collection_id for spec in specs]),
    ]
    for value, op in ((start, ">="), (end, "<")):
        if value is not None:
            stamp = pd.to_datetime(value, utc=True).ceil("ms")
            if pd.isna(stamp):
                raise ValueError("Invalid UTC date")
            filters.append(("time_start_ms", op, stamp.value // 1_000_000))
    catalog = Path(catalog)
    rows = pd.read_parquet(catalog, filters=filters)
    rows["piece"] = [_intersection(row, area) for row in rows.itertuples()]
    rows = rows.dropna(subset=["piece"]).copy()
    if rows.empty:
        raise ValueError("No catalog observations intersect this area, mode and time range")
    if products is not None and (missing := set(products) - set(rows.product_key)):
        raise ValueError(f"No matching observations for {sorted(missing)}")
    rows["path"] = [resolve_store_path(row, catalog, data_root) for row in rows.itertuples()]
    stores = {}
    synthetic = set()
    for path, group in rows.groupby("path", sort=False):
        store = zarr.open_group(path, mode="r")
        validate_observations(store, group, primary_only=True)
        synthetic.add(bool(store.attrs.get("synthetic", False)))
        stores[path] = store["data"], store["valid_mask"]
    if len(synthetic) != 1 or ("synthetic" in rows and set(rows.synthetic) != synthetic):
        raise ValueError("Mixed or inconsistent synthetic data flags")

    rows = rows.sort_values(["time_start_ms", "product_key", "system_index"])
    for (key, identifier), group in rows.groupby(["product_key", "system_index"], sort=False):
        spec = product_spec(key, processing)
        name = band if band is not None else spec.bands[0]
        if name not in spec.bands:
            raise ValueError(f"Unknown band {name!r} for {key}")
        b = spec.bands.index(name)
        if group.time_start_ms.nunique() != 1 or group.orbit.nunique() != 1:
            raise ValueError(f"Inconsistent observation metadata for {identifier}")
        values = np.full(selected.shape, np.nan, dtype=np.float32)
        covered = np.zeros_like(selected)
        for row in group.itertuples():
            dst, src = row.piece
            data, mask = stores[row.path]
            idx = int(row.observation_index)
            if mask.ndim == 3 and b != 0:
                raise ValueError("Legacy pilot mask supports only the primary band")
            flags = mask[idx, *src] if mask.ndim == 3 else mask[idx, b, *src]
            if (flags > 1).any():
                raise ValueError(f"Invalid mask values for {identifier}")
            part = data[idx, b, *src]
            valid = flags.astype(bool) & selected[dst]
            if not np.isfinite(part[valid]).all():
                raise ValueError(f"Non-finite valid pixel for {identifier}")
            overlap = valid & np.isfinite(values[dst])
            if not np.array_equal(values[dst][overlap], part[overlap]):
                raise ValueError(f"Conflicting overlapping values for {identifier}")
            values[dst][valid] = part[valid]
            covered[dst] = selected[dst]
        metadata = {
            "product_key": key,
            "processing_mode": processing,
            "collection_id": spec.collection_id,
            "band": name,
            "units": spec.units[b],
            "system_index": identifier,
            "orbit": int(row.orbit),
            "time": pd.to_datetime(row.time_start_ms, unit="ms", utc=True),
        }
        if True in synthetic:
            metadata["synthetic"] = True
        yield metadata, values, covered


def series(
    catalog,
    *,
    data_root=None,
    products=None,
    processing="offl",
    band=None,
    start=None,
    end=None,
    point=None,
    size=1,
    bbox=None,
    geojson=None,
    period="orbit",
) -> pd.DataFrame:
    """Mean of valid pixels per observation, optionally averaged over UTC calendar periods."""
    if period not in ("orbit", "day", "month", "year"):
        raise ValueError("period must be orbit, day, month or year")
    area = _area(point, size, bbox, geojson)
    records = []
    for meta, values, covered in _frames(
        catalog, data_root, products, processing, band, start, end, area
    ):
        valid = values[np.isfinite(values)]
        records.append(
            dict(
                **meta,
                observations=1,
                valid_observations=int(valid.size > 0),
                selected_pixels=int(area[2].sum()),
                covered_pixels=int(covered.sum()),
                valid_pixels=valid.size,
                mean=valid.mean(dtype="float64") if valid.size else np.nan,
            )
        )
    frame = pd.DataFrame(records)
    if period == "orbit":
        return frame
    fmt = {"day": "%Y-%m-%d", "month": "%Y-%m-01", "year": "%Y-01-01"}[period]
    frame["time"] = pd.to_datetime(frame.time.dt.strftime(fmt), utc=True)
    keys = ["time", "product_key", "processing_mode", "collection_id", "band", "units"]
    if "synthetic" in frame:
        keys.append("synthetic")
    counts = ["observations", "valid_observations", "selected_pixels", "covered_pixels", "valid_pixels"]
    return frame.groupby(keys, as_index=False).agg({**dict.fromkeys(counts, "sum"), "mean": "mean"})


def read_window(
    catalog,
    product,
    *,
    data_root=None,
    processing="offl",
    band=None,
    start=None,
    end=None,
    point=None,
    size=1,
    bbox=None,
    geojson=None,
) -> xr.Dataset:
    """Materialize one product and band for a local area. Limit dates for large windows."""
    area = _area(point, size, bbox, geojson)
    x, y, selected = area
    frames = _frames(catalog, data_root, [product], processing, band, start, end, area)
    metadata, values, coverage = zip(*frames)
    meta = metadata[0]
    data = np.stack(values)
    dims = ("observation", "latitude", "longitude")
    return xr.Dataset(
        data_vars={
            "data": (dims, data, {"units": meta["units"], "long_name": meta["band"]}),
            "valid_mask": (dims, np.isfinite(data)),
            "covered_mask": (dims, np.stack(coverage)),
            "selected_mask": (dims[1:], selected),
        },
        coords={
            "time": ("observation", [m["time"].to_datetime64() for m in metadata], {"timezone": "UTC"}),
            "system_index": ("observation", [m["system_index"] for m in metadata]),
            "orbit": ("observation", [m["orbit"] for m in metadata]),
            "longitude": ("longitude", (x + 0.5) / LOGICAL_PIXELS, {"units": "degrees_east"}),
            "latitude": ("latitude", -(y + 0.5) / LOGICAL_PIXELS, {"units": "degrees_north"}),
        },
        attrs={
            "crs": "EPSG:4326",
            **{k: v for k, v in meta.items() if k not in ("system_index", "orbit", "time")},
        },
    )


def write_geotiff(ds: xr.Dataset, path, index=0) -> Path:
    """Export one observation from read_window without replacing an existing file."""
    try:
        from rasterio.io import MemoryFile
        from rasterio.transform import from_origin
    except ImportError as exc:
        raise ImportError("GeoTIFF export requires s5p-grits[export]") from exc
    layer = ds.isel(observation=index)
    step = PIXEL_SIZE_DEGREES
    if not (np.allclose(np.diff(ds.longitude), step) and np.allclose(np.diff(ds.latitude), -step)):
        raise ValueError("Expected contiguous grid coordinates, north up")
    transform = from_origin(
        float(ds.longitude[0]) - step / 2, float(ds.latitude[0]) + step / 2, step, step
    )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with MemoryFile() as memory:
        with memory.open(
            driver="GTiff",
            height=ds.sizes["latitude"],
            width=ds.sizes["longitude"],
            count=1,
            dtype="float32",
            crs=ds.attrs["crs"],
            transform=transform,
            nodata=np.nan,
            compress="deflate",
        ) as raster:
            raster.write(layer.data.transpose("latitude", "longitude").values, 1)
            raster.set_band_description(1, ds.attrs["band"])
            raster.set_band_unit(1, ds.attrs["units"])
            raster.update_tags(
                **ds.attrs,
                system_index=layer.system_index.item(),
                orbit=layer.orbit.item(),
                time=f"{layer.time.values}Z",
            )
        with path.open("xb") as out:
            out.write(memory.read())
    return path


def add_parser(sub):
    parser = sub.add_parser("query", help="Extract a local time series to a new CSV file")
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--products", nargs="+", choices=sorted(PRODUCTS))
    parser.add_argument("--processing", choices=("offl", "nrti"), default="offl")
    parser.add_argument("--band")
    parser.add_argument("--start")
    parser.add_argument("--end")
    region = parser.add_mutually_exclusive_group(required=True)
    region.add_argument("--point", type=float, nargs=2, metavar=("LON", "LAT"))
    region.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"))
    region.add_argument("--geojson", type=Path)
    parser.add_argument("--size", type=int, choices=(1, 3, 5, 7), default=1)
    parser.add_argument("--period", choices=("orbit", "day", "month", "year"), default="orbit")
    parser.add_argument("--out", type=Path, required=True)


def run(args) -> int:
    result = series(
        args.catalog,
        data_root=args.data_root,
        products=args.products,
        processing=args.processing,
        band=args.band,
        start=args.start,
        end=args.end,
        point=args.point,
        size=args.size,
        bbox=args.bbox,
        geojson=args.geojson,
        period=args.period,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    result.to_csv(args.out, index=False, mode="x")
    print(json.dumps({"rows": len(result), "output": str(args.out)}))
    return 0
