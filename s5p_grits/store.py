"""Sparse writes into deterministic 5-degree Zarr v3 containers."""

from __future__ import annotations

import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import zarr
from zarr.codecs import ZstdCodec

from . import __version__
from .grid import (
    GRID_VERSION,
    PARENT_PIXELS,
    PIXEL_SIZE_DEGREES,
    GridCell,
    parent_coordinates,
    parse_grid_id,
)
from .products import ProductSpec, product_spec
from .resources import preflight_path

STORE_SCHEMA = "s5p-grits-orbit-v1"


def validate_observations(
    group: zarr.Group, rows: pd.DataFrame, *,
    allow_legacy_pilot: bool = True, primary_only: bool = False,
) -> None:
    """Check catalog references without loading 4-D science or mask chunks."""
    required = {
        "product_key", "collection_id", "parent_grid_id", "system_index",
        "observation_index", "time_start_ms", "orbit",
    }
    missing = required.difference(rows.columns)
    if missing:
        raise ValueError(f"Missing catalog columns: {sorted(missing)}")
    if rows[list(required)].isna().any().any():
        raise ValueError("Null observation reference in catalog")
    attrs = group.attrs.asdict()
    keys = set(group.array_keys())
    legacy = (
        allow_legacy_pilot
        and keys == {"data", "valid_mask"}
        and "schema_version" not in attrs
        and "processing_mode" not in attrs
    )
    if legacy:
        parts = attrs.get("collection_id", "").split("/")
        if len(parts) != 4:
            raise ValueError("Invalid legacy collection_id")
        attrs["processing_mode"] = parts[2].lower()
    for field in ("product_key", "processing_mode", "collection_id", "parent_grid_id"):
        if field not in attrs or (field in rows and set(rows[field]) != {attrs[field]}):
            raise ValueError(f"{field} differs from store")
    spec = product_spec(attrs["product_key"], attrs["processing_mode"])
    parent = parse_grid_id(attrs["parent_grid_id"].removesuffix("_5D"))
    if (
        attrs.get("bands") != list(spec.bands)
        or attrs["collection_id"] != spec.collection_id
        or attrs["parent_grid_id"] != parent.parent_grid_id
        or attrs.get("parent_west") != parent.parent_west
        or attrs.get("parent_south") != parent.parent_south
        or attrs.get("crs") != "EPSG:4326"
        or attrs.get("pixel_size_degree") != PIXEL_SIZE_DEGREES
        or attrs.get("grid_version") != GRID_VERSION
    ):
        raise ValueError("Product or grid signature differs from store")
    if "grid_id" in rows:
        grids = rows[rows.task_kind == "grid"] if "task_kind" in rows else rows
        for grid_id in grids["grid_id"].unique():
            if parse_grid_id(grid_id).parent_grid_id != parent.parent_grid_id:
                raise ValueError(f"parent grid mismatch for {grid_id}")
    arrays = {"data", "valid_mask"}
    if not legacy:
        arrays.update(("observation_time_ms", "orbit"))
    if "schema_version" in attrs:
        if attrs["schema_version"] != STORE_SCHEMA or attrs.get("band_units") != list(spec.units):
            raise ValueError("Store schema or band_units mismatch")
        arrays.update(("longitude", "latitude"))
    missing = arrays.difference(keys)
    if missing:
        raise ValueError(f"Missing arrays: {sorted(missing)}")
    if "longitude" in arrays:
        x, y = parent_coordinates(parent.parent_west, parent.parent_south)
        if not np.array_equal(group["longitude"][:], x) or not np.array_equal(group["latitude"][:], y):
            raise ValueError("Pixel centers differ from parent grid")
    identifiers = attrs.get("observation_ids", [])
    count = len(identifiers)
    expected = (count, len(spec.bands), PARENT_PIXELS, PARENT_PIXELS)
    mask_shape = group["valid_mask"].shape
    shared_mask = (
        legacy and primary_only and spec.key in {"aer_ai", "cloud"}
        and mask_shape == (count, PARENT_PIXELS, PARENT_PIXELS)
    )
    if group["data"].shape != expected or (mask_shape != expected and not shared_mask):
        raise ValueError(f"Data or per-band mask dimensions differ from {expected}")
    if group["data"].dtype != np.float32 or group["valid_mask"].dtype != np.uint8:
        raise ValueError("Expected float32 data and uint8 mask")
    indices = rows["observation_index"]
    if not pd.api.types.is_integer_dtype(indices) or not indices.between(0, count - 1).all():
        raise ValueError(f"observation index outside [0,{count}) or not an integer")
    indexes = indices.to_numpy(dtype=np.intp)
    if len(set(identifiers)) != count or not np.array_equal(
        np.asarray(identifiers)[indexes], rows["system_index"]
    ):
        raise ValueError("system_index differs or observation IDs are duplicated")
    if legacy:
        message = "Legacy pilot has no time or orbit arrays. These values come from the catalog only."
        if shared_mask:
            message += " The shared mask may be used only for the primary band."
        warnings.warn(message, stacklevel=2)
        return
    for array_name, column in (("observation_time_ms", "time_start_ms"), ("orbit", "orbit")):
        array = group[array_name]
        if array.shape != (count,) or not np.array_equal(array[:][indexes], rows[column]):
            raise ValueError(f"{column} differs from {array_name}")


def preflight_store_path(path: Path) -> None:
    # Zarr 3.5 replaces .json with a UUID and .partial for atomic local writes.
    temporary = path / "observation_time_ms" / ("zarr." + "0" * 32 + ".partial")
    preflight_path(temporary, "Zarr output (--output-root or --out)")


class OrbitStore:
    def __init__(self, path: Path, spec: ProductSpec, cell: GridCell):
        self.path = Path(path)
        preflight_store_path(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.group = zarr.open_group(self.path, mode="a", zarr_format=3)
        if "data" not in self.group:
            self.group.create_array(
                "data",
                shape=(0, len(spec.bands), PARENT_PIXELS, PARENT_PIXELS),
                chunks=(1, 1, 256, 256),
                dtype="float32",
                fill_value=np.nan,
                compressors=[ZstdCodec(level=7)],
                dimension_names=("observation", "band", "y", "x"),
                attributes={
                    "coordinates": "observation_time_ms orbit latitude longitude",
                    "ancillary_variables": "valid_mask",
                },
            )
            self.group.create_array(
                "valid_mask",
                shape=(0, len(spec.bands), PARENT_PIXELS, PARENT_PIXELS),
                chunks=(1, 1, 256, 256),
                dtype="uint8",
                fill_value=0,
                compressors=[ZstdCodec(level=7)],
                dimension_names=("observation", "band", "y", "x"),
                attributes={
                    "flag_values": [0, 1],
                    "flag_meanings": "invalid_or_unwritten valid",
                    "description": "Per-band source mask, finite non-fill values and local range checks",
                },
            )
            longitude, latitude = parent_coordinates(cell.parent_west, cell.parent_south)
            for name, values, axis, unit in (
                ("longitude", longitude, "x", "degrees_east"),
                ("latitude", latitude, "y", "degrees_north"),
            ):
                self.group.create_array(
                    name, data=values, dimension_names=(axis,),
                    attributes={"standard_name": name, "units": unit, "location": "pixel_center"},
                )
            self.group.attrs.update(
                {
                    "schema_version": STORE_SCHEMA,
                    "software_version": __version__,
                    "source": "Google Earth Engine / Copernicus Sentinel-5P TROPOMI L3",
                    "product_key": spec.key,
                    "processing_mode": spec.processing_mode,
                    "collection_id": spec.collection_id,
                    "bands": list(spec.bands),
                    "band_units": list(spec.units),
                    "band_valid_ranges": [
                        [limit if np.isfinite(limit) else None for limit in bounds]
                        for bounds in spec.valid_ranges
                    ],
                    "grid_version": GRID_VERSION,
                    "parent_grid_id": cell.parent_grid_id,
                    "parent_west": cell.parent_west,
                    "parent_south": cell.parent_south,
                    "pixel_size_degree": PIXEL_SIZE_DEGREES,
                    "crs": "EPSG:4326",
                    "observation_ids": [],
                }
            )
        self._check_signature(spec, cell)
        self._ensure_coordinate_arrays()

    def _ensure_coordinate_arrays(self) -> None:
        count = self.group["data"].shape[0]
        if count and ("observation_time_ms" not in self.group or "orbit" not in self.group):
            raise ValueError("Cannot append to a store with missing observation coordinates")
        if "observation_time_ms" not in self.group:
            self.group.create_array(
                "observation_time_ms",
                shape=(count,),
                chunks=(1024,),
                dtype="int64",
                fill_value=-1,
                compressors=[ZstdCodec(level=7)],
                dimension_names=("observation",),
                attributes={
                    "standard_name": "time",
                    "units": "milliseconds since 1970-01-01 00:00:00 UTC",
                    "long_name": "Earth Engine asset start time (system:time_start)",
                    "missing_value": -1,
                },
            )
        if "orbit" not in self.group:
            self.group.create_array(
                "orbit",
                shape=(count,),
                chunks=(1024,),
                dtype="int32",
                fill_value=-1,
                compressors=[ZstdCodec(level=7)],
                dimension_names=("observation",),
                attributes={"long_name": "Sentinel-5P orbit number (ORBIT)", "missing_value": -1},
            )

    def _check_signature(self, spec: ProductSpec, cell: GridCell) -> None:
        attrs = self.group.attrs
        expected = (
            spec.key,
            spec.processing_mode,
            spec.collection_id,
            cell.parent_grid_id,
            list(spec.bands),
        )
        found = (
            attrs.get("product_key"),
            attrs.get("processing_mode"),
            attrs.get("collection_id"),
            attrs.get("parent_grid_id"),
            attrs.get("bands"),
        )
        if found != expected:
            raise ValueError(f"Existing Zarr signature differs: expected={expected}, found={found}")

    def observation_index(self, observation_id: str) -> int:
        identifiers = list(self.group.attrs.get("observation_ids", []))
        if observation_id in identifiers:
            return identifiers.index(observation_id)
        index = len(identifiers)
        identifiers.append(observation_id)
        self.group["data"].resize((index + 1, *self.group["data"].shape[1:]))
        self.group["valid_mask"].resize((index + 1, *self.group["valid_mask"].shape[1:]))
        self.group["observation_time_ms"].resize((index + 1,))
        self.group["orbit"].resize((index + 1,))
        self.group.attrs["observation_ids"] = identifiers
        return index

    def write(
        self,
        observation_id: str,
        cell: GridCell,
        values: np.ndarray,
        valid: np.ndarray,
        time_start_ms: int = -1,
        orbit: int = -1,
    ) -> int:
        if cell.parent_grid_id != self.group.attrs["parent_grid_id"]:
            raise ValueError("Cell is outside the 5-degree parent store")
        return self.write_region(
            observation_id,
            cell.y_slice,
            cell.x_slice,
            values,
            valid,
            time_start_ms,
            orbit,
        )

    def write_region(
        self,
        observation_id: str,
        y_slice: slice,
        x_slice: slice,
        values: np.ndarray,
        valid: np.ndarray,
        time_start_ms: int = -1,
        orbit: int = -1,
    ) -> int:
        height = int(y_slice.stop - y_slice.start)
        width = int(x_slice.stop - x_slice.start)
        if y_slice.start < 0 or x_slice.start < 0 or y_slice.stop > PARENT_PIXELS or x_slice.stop > PARENT_PIXELS:
            raise ValueError("Write region is outside the 5-degree parent store")
        if values.shape != (self.group["data"].shape[1], height, width):
            raise ValueError(f"Unexpected values shape: {values.shape}")
        if valid.shape != values.shape:
            raise ValueError(f"Unexpected mask shape: {valid.shape}")
        if not observation_id:
            raise ValueError("An observation ID is required")
        index = self.observation_index(observation_id)
        for name, value in (("observation_time_ms", time_start_ms), ("orbit", orbit)):
            previous = int(self.group[name][index])
            if previous != -1 and previous != value:
                raise ValueError(f"{name} conflicts with existing observation {observation_id}")
        self.group["observation_time_ms"][index] = time_start_ms
        self.group["orbit"][index] = orbit
        self.group["data"][index, :, y_slice, x_slice] = values
        self.group["valid_mask"][index, :, y_slice, x_slice] = valid.astype(np.uint8)
        return index

    def validate_window(self, index: int, cell: GridCell, values: np.ndarray, valid: np.ndarray) -> None:
        self.validate_region(index, cell.y_slice, cell.x_slice, values, valid)

    def validate_region(
        self, index: int, y_slice: slice, x_slice: slice, values: np.ndarray, valid: np.ndarray
    ) -> None:
        restored = self.group["data"][index, :, y_slice, x_slice]
        restored_mask = self.group["valid_mask"][index, :, y_slice, x_slice].astype(bool)
        if not np.array_equal(restored, values, equal_nan=True):
            raise ValueError("Zarr data validation failed")
        if not np.array_equal(restored_mask, valid):
            raise ValueError("Zarr mask validation failed")
