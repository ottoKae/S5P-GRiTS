"""Bounded Sentinel-5P Earth Engine L3 reads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import numpy as np

from .grid import LOGICAL_PIXELS, PIXEL_SIZE_DEGREES, GridCell
from .inventory import _asset_intersects_grid
from .products import ProductSpec

if TYPE_CHECKING:
    from .nested_aoi import SiteWindow

FILL_VALUE = np.float32(-3.4e38)


@dataclass(frozen=True)
class GeeObservation:
    system_index: str
    time_start_ms: int
    orbit: int
    product_id: str
    processor_version: str
    algorithm_version: str
    lat_min: float
    lat_max: float
    lon_min: float
    lon_max: float

    @property
    def time_iso(self) -> str:
        return datetime.fromtimestamp(
            self.time_start_ms / 1000, tz=UTC
        ).isoformat()


def list_observations(
    ee, spec: ProductSpec, cell: GridCell, start: str, end: str, candidate_limit: int
):
    geometry = ee.Geometry.Rectangle(
        [cell.west, cell.south, cell.east, cell.north], proj="EPSG:4326", geodesic=False
    )
    collection = (
        ee.ImageCollection(spec.collection_id)
        .filterDate(start, end)
        .filterBounds(geometry)
        .filter(ee.Filter.lte("LAT_MIN", cell.north))
        .filter(ee.Filter.gte("LAT_MAX", cell.south))
        .sort("system:time_start")
    )
    count = int(collection.size().getInfo())
    if count == 0:
        return [], collection
    take = min(count, candidate_limit)
    images = collection.toList(take)
    keys = [
        "system:index",
        "system:time_start",
        "ORBIT",
        "PRODUCT_ID",
        "PROCESSOR_VERSION",
        "ALGORITHM_VERSION",
        "LAT_MIN",
        "LAT_MAX",
        "LON_MIN",
        "LON_MAX",
    ]
    metadata = images.map(lambda item: ee.Image(item).toDictionary(keys)).getInfo()
    observations: list[GeeObservation] = []
    for info in metadata:
        observations.append(
            GeeObservation(
                system_index=str(info.get("system:index", "")),
                time_start_ms=int(info.get("system:time_start", 0)),
                orbit=int(info.get("ORBIT", -1)),
                product_id=str(info.get("PRODUCT_ID", "")),
                processor_version=str(info.get("PROCESSOR_VERSION", "")),
                algorithm_version=str(info.get("ALGORITHM_VERSION", "")),
                lat_min=float(info.get("LAT_MIN", -90)),
                lat_max=float(info.get("LAT_MAX", 90)),
                lon_min=float(info.get("LON_MIN", -180)),
                lon_max=float(info.get("LON_MAX", 180)),
            )
        )
    return [item for item in observations if _asset_intersects_grid(item, cell)], collection


def read_observation(ee, spec: ProductSpec, collection, observation: GeeObservation, cell: GridCell):
    image = ee.Image(collection.filter(ee.Filter.eq("system:index", observation.system_index)).first())
    return read_image(ee, spec, image, cell)


def read_asset(ee, spec: ProductSpec, system_index: str, cell: GridCell):
    """Read one named Earth Engine asset into one logical-grid window."""
    image = ee.Image(f"{spec.collection_id}/{system_index}")
    return read_image(ee, spec, image, cell)


def read_asset_window(ee, spec: ProductSpec, system_index: str, window: SiteWindow):
    """Read one named Earth Engine asset into an aligned variable-size window."""
    image = ee.Image(f"{spec.collection_id}/{system_index}")
    return read_image_window(ee, spec, image, window)


def read_image(ee, spec: ProductSpec, image, cell: GridCell):
    return read_image_window(ee, spec, image, cell)


def read_image_window(ee, spec: ProductSpec, image, window: GridCell | SiteWindow):
    science = image.select(list(spec.bands)).toFloat()
    mask_names = [f"valid_{index:02d}" for index in range(len(spec.bands))]
    # Extend both fills beyond unreliable dateline-crossing asset footprints.
    masks = [
        science.select(index)
        .mask()
        .gt(0)
        .rename(mask_names[index])
        .toUint8()
        .unmask(0, sameFootprint=False)
        for index in range(len(spec.bands))
    ]
    validity = ee.Image.cat(masks)
    expression = science.unmask(float(FILL_VALUE), sameFootprint=False).addBands(validity)
    request = {
        "expression": expression,
        "fileFormat": "NUMPY_NDARRAY",
        "bandIds": [*spec.bands, *mask_names],
        "grid": {
            "dimensions": {
                "width": int(getattr(window, "width", LOGICAL_PIXELS)),
                "height": int(getattr(window, "height", LOGICAL_PIXELS)),
            },
            "affineTransform": {
                "scaleX": PIXEL_SIZE_DEGREES,
                "shearX": 0,
                "translateX": window.west,
                "shearY": 0,
                "scaleY": -PIXEL_SIZE_DEGREES,
                "translateY": window.north,
            },
            "crsCode": "EPSG:4326",
        },
        "workloadTag": "s5p_grits_pilot",
    }
    raw = ee.data.computePixels(request)
    expected_shape = (
        int(getattr(window, "height", LOGICAL_PIXELS)),
        int(getattr(window, "width", LOGICAL_PIXELS)),
    )
    if raw.shape != expected_shape or raw.dtype.names is None:
        raise ValueError(f"Unexpected computePixels result: shape={raw.shape}, dtype={raw.dtype}")
    values = np.stack([np.asarray(raw[name], dtype=np.float32) for name in spec.bands])
    valid = np.stack([raw[name] > 0 for name in mask_names])
    for index, (lower, upper) in enumerate(spec.valid_ranges):
        valid[index] &= np.isfinite(values[index])
        valid[index] &= values[index] != FILL_VALUE
        valid[index] &= values[index] >= lower
        valid[index] &= values[index] <= upper
    values[~valid] = np.nan
    return values, valid
