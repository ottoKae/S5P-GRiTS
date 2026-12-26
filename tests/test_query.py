"""Synthetic two-parent data, with real Parquet and Zarr reads."""

import argparse
import json

import numpy as np
import pandas as pd
import pytest
import zarr

from s5p_grits import query
from s5p_grits.grid import GRID_VERSION, parse_grid_id
from s5p_grits.products import product_spec
from s5p_grits.store import OrbitStore


def _row(root, day, hour, value, *, grid="N00_E000", key="aer_ai", mode="offl"):
    stamp = pd.Timestamp(f"{day} {hour:02}:00", tz="UTC")
    ms = stamp.value // 1_000_000
    cell = parse_grid_id(grid)
    spec = product_spec(key, mode)
    path = root / "zarr" / mode / key / cell.parent_grid_id / f"year={stamp.year}" / "cube.zarr"
    store = OrbitStore(path, spec, cell)
    values = np.full((len(spec.bands), 100, 100), value, dtype="float32")
    if key == "aer_ai" and np.isfinite(value):
        values[1] = 850_000
    valid = np.isfinite(values)
    if value == 4:
        valid[0, 89, 0] = False
        values[0, 89, 0] = np.nan
    identifier = f"{key}-{ms}"
    index = store.write(identifier, cell, values, valid, ms, 1000 + hour)
    return {
        "product_key": key,
        "collection_id": spec.collection_id,
        "parent_grid_id": cell.parent_grid_id,
        "task_kind": "grid",
        "grid_id": grid,
        "time_start_ms": ms,
        "system_index": identifier,
        "orbit": 1000 + hour,
        "zarr_path": path.relative_to(root).as_posix(),
        "observation_index": index,
    }


@pytest.fixture(scope="module")
def archive(tmp_path_factory):
    root = tmp_path_factory.mktemp("archive")
    day = "2024-01-01"
    west = _row(root, day, 0, 1, grid="N00_W001")
    east = _row(root, day, 0, 4)
    rows = [
        west,
        east,
        west,
        dict(
            east,
            task_kind="site_window",
            window_west=0,
            window_north=0.11,
            window_width=2,
            window_height=1,
            parent_west=0,
            parent_south=0,
        ),
        _row(root, "2023-12-31", 23, 3),
        _row(root, day, 6, -1),
        _row(root, day, 12, np.nan),
        _row(root, day, 7, 0.25, key="cloud"),
        _row(root, day, 5, 0.75, key="cloud", mode="nrti"),
        dict(east, grid_id="N00_E001", zarr_path="not_requested.zarr"),
    ]
    path = root / "catalog" / "observations.parquet"
    path.parent.mkdir()
    pd.DataFrame(rows).to_parquet(path, index=False)
    return path


def test_cross_parent_neighborhood_and_distinct_overlaps(archive):
    result = query.series(
        archive,
        products=["aer_ai"],
        point=(0, 0.105),
        size=3,
        start="2024-01-01T08:00+08:00",
        end="2024-01-02",
    )
    assert result.selected_pixels.tolist() == [9, 9, 9]
    assert result.covered_pixels.tolist() == [9, 6, 6]
    assert result.valid_pixels.tolist() == [8, 6, 0]
    np.testing.assert_allclose(result["mean"], [23 / 8, -1, np.nan])
    assert result.time.dt.hour.tolist() == [0, 6, 12]
    assert result.valid_observations.tolist() == [1, 1, 0]
    single = query.series(archive, products="aer_ai", point=(0, 0.105), end="2024-01-01T06:00Z")
    assert single.time.dt.year.tolist() == [2023, 2024]
    assert single.valid_pixels.tolist() == [1, 0]
    assert single["mean"].isna().tolist() == [False, True]


@pytest.mark.parametrize("period", ["day", "month", "year"])
def test_equal_weight_observations_without_cross_product_pairing(archive, period):
    result = query.series(archive, products=["aer_ai", "cloud"], point=(0, 0.105), size=3, period=period)
    assert result.product_key.tolist() == ["aer_ai", "aer_ai", "cloud"]
    assert result.observations.tolist() == [1, 3, 1]
    assert result.valid_observations.tolist() == [1, 2, 1]
    assert result.valid_pixels.tolist() == [6, 14, 6]
    assert result.selected_pixels.tolist() == [9, 27, 9]
    assert result["mean"].tolist() == [3, (23 / 8 - 1) / 2, 0.25]
    assert result.time.dt.hour.eq(0).all()
    assert result.time.dt.month.tolist() == ([1, 1, 1] if period == "year" else [12, 1, 1])


def test_xarray_bbox_mask_and_geotiff(archive, tmp_path):
    ds = query.read_window(archive, "aer_ai", bbox=(-0.01, 0.09, 0.02, 0.12), start="2024-01-01")
    assert ds.data.dims == ("observation", "latitude", "longitude")
    np.testing.assert_allclose(ds.longitude, [-0.005, 0.005, 0.015])
    np.testing.assert_allclose(ds.latitude, [0.115, 0.105, 0.095])
    assert ds.data.attrs["units"] == "1"
    assert ds.time.attrs["timezone"] == "UTC"
    assert ds.valid_mask.sum(("latitude", "longitude")).values.tolist() == [8, 6, 0]
    assert ds.covered_mask.sum(("latitude", "longitude")).values.tolist() == [9, 6, 6]
    assert np.isnan(ds.data.values[0, 1, 1])
    assert np.isnan(ds.data.values[1, :, 0]).all()
    rasterio = pytest.importorskip("rasterio")
    out = query.write_geotiff(ds, tmp_path / "window.tif")
    with rasterio.open(out) as src:
        assert src.crs.to_epsg() == 4326
        assert src.xy(1, 1) == pytest.approx((0.005, 0.105))
        assert np.isnan(src.nodata)
        assert src.tags()["system_index"] == ds.system_index.values[0]
        assert src.descriptions == ("absorbing_aerosol_index",)
        np.testing.assert_allclose(src.read(1), ds.data.values[0])
    with pytest.raises(FileExistsError):
        query.write_geotiff(ds, out, index=1)


def test_geojson_cli_and_no_overwrite(archive, tmp_path):
    geom = {
        "type": "Polygon",
        "coordinates": [
            [[-0.01, 0.09], [0.02, 0.09], [0.02, 0.12], [-0.01, 0.12], [-0.01, 0.09]],
            [[0, 0.1], [0, 0.11], [0.01, 0.11], [0.01, 0.1], [0, 0.1]],
        ],
    }
    geojson = tmp_path / "area.geojson"
    feature = {"type": "Feature", "geometry": geom, "properties": {}}
    geojson.write_text(json.dumps({"type": "FeatureCollection", "features": [feature, feature]}))
    out = tmp_path / "stats.csv"
    parser = argparse.ArgumentParser()
    query.add_parser(parser.add_subparsers())
    args = parser.parse_args(
        [
            "query",
            "--catalog",
            str(archive),
            "--geojson",
            str(geojson),
            "--start",
            "2024-01-01",
            "--products",
            "aer_ai",
            "--out",
            str(out),
        ]
    )
    assert query.run(args) == 0
    stats = pd.read_csv(out)
    assert stats.selected_pixels.tolist() == [8, 8, 8]
    assert stats.valid_pixels.tolist() == [8, 5, 0]
    with pytest.raises(FileExistsError):
        query.run(args)


def test_pilot_mode_and_explicit_root_boundary(archive, tmp_path):
    root = archive.parent.parent
    frame = pd.read_parquet(archive)
    pilot = frame[frame.collection_id.str.contains("/NRTI/")].copy()
    pilot["zarr_path"] = [str(root / path) for path in pilot.zarr_path]
    catalog = tmp_path / "pilot.parquet"
    pilot.to_parquet(catalog, index=False)
    result = query.series(catalog, data_root=root, processing="nrti", point=(0.1, 0.1))
    assert result["mean"].tolist() == [0.75]
    with pytest.raises(ValueError, match="escapes"):
        query.series(catalog, data_root=tmp_path, processing="nrti", point=(0.1, 0.1))
    with pytest.raises(ValueError, match="No catalog"):
        query.series(catalog, processing="offl", point=(0.1, 0.1))


def test_legacy_primary_mask_never_authorizes_secondary_band(tmp_path):
    spec = product_spec("aer_ai", "nrti")
    group = zarr.open_group(tmp_path / "pilot.zarr", mode="w", zarr_format=3)
    group.create_array("data", shape=(1, len(spec.bands), 500, 500), dtype="float32")
    group.create_array("valid_mask", shape=(1, 500, 500), dtype="uint8")
    group["data"][0, 0, 0, 0] = -1
    group["valid_mask"][0, 0, 0] = 1
    common = {
        "product_key": spec.key,
        "collection_id": spec.collection_id,
        "parent_grid_id": "N00_E000_5D",
    }
    group.attrs.update(
        {
            **common,
            "parent_west": 0,
            "parent_south": 0,
            "bands": list(spec.bands),
            "observation_ids": ["pilot"],
            "grid_version": GRID_VERSION,
            "pixel_size_degree": 0.01,
            "crs": "EPSG:4326",
        }
    )
    catalog = tmp_path / "pilot.parquet"
    pd.DataFrame(
        [
            {
                **common,
                "grid_id": "N04_E000",
                "system_index": "pilot",
                "observation_index": 0,
                "orbit": 1,
                "time_start_ms": 1000,
                "zarr_path": "pilot.zarr",
            }
        ]
    ).to_parquet(catalog, index=False)
    with pytest.warns(UserWarning, match="primary band"):
        data = query.series(catalog, point=(0.005, 4.995), processing="nrti")
    assert data["mean"].tolist() == [-1]
    with pytest.warns(UserWarning), pytest.raises(ValueError, match="primary band"):
        query.series(catalog, point=(0.005, 4.995), processing="nrti", band=spec.bands[1])


def test_secondary_band_and_utc_filter(archive):
    ds = query.read_window(
        archive,
        "aer_ai",
        band="sensor_altitude",
        point=(0, 0.105),
        size=5,
        start="2024-01-01",
        end="2024-01-01T00:00:00.0001Z",
    )
    assert ds.sizes["observation"] == 1
    assert ds.data.attrs["units"] == "m"
    assert ds.data.values[0, 2, 2] == 850_000
    assert ds.valid_mask.sum().item() == 25
    with pytest.raises(ValueError, match="Unknown band"):
        query.series(archive, products=["aer_ai"], point=(0, 0.105), band="unknown")


def test_conflicting_copies_raise(tmp_path):
    rows = []
    for i in (1, 2):
        row = _row(tmp_path / str(i), "2024-02-29", 0, i)
        rows.append(dict(row, zarr_path=f"{i}/{row['zarr_path']}"))
    catalog = tmp_path / "conflict.parquet"
    pd.DataFrame(rows).to_parquet(catalog, index=False)
    with pytest.raises(ValueError, match="Conflicting"):
        query.series(catalog, point=(0.105, 0.105))


def test_synthetic_flag_survives_calendar_aggregation(tmp_path):
    row = _row(tmp_path, "2024-02-29", 0, 1)
    catalog = tmp_path / "demo.parquet"
    pd.DataFrame([{**row, "synthetic": True}]).to_parquet(catalog, index=False)
    with pytest.raises(ValueError, match="synthetic"):
        query.series(catalog, point=(0.105, 0.105))
    zarr.open_group(tmp_path / row["zarr_path"], mode="r+").attrs["synthetic"] = True
    table = query.series(catalog, point=(0.105, 0.105), period="month")
    assert table.synthetic.tolist() == [True]
    assert query.read_window(catalog, "aer_ai", point=(0.105, 0.105)).attrs["synthetic"]


@pytest.mark.parametrize(
    "region",
    [
        {"point": (-180, 0), "size": 3},
        {"point": (0, 0), "size": 2},
        {"point": (0, 0), "bbox": (0, 0, 1, 1)},
        {"bbox": (0, 0, 6, 6)},
        {"bbox": (170, 0, -170, 1)},
        {"bbox": (0, 0, 0.001, 0.001)},
        {"geojson": {"type": "Point", "coordinates": [0, 0]}},
    ],
)
def test_invalid_areas_are_never_clipped(archive, region):
    with pytest.raises(ValueError):
        query.series(archive, **region)
