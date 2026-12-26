"""Selected Earth Engine Sentinel-5P L3 bands, primary band first."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import inf


@dataclass(frozen=True)
class ProductSpec:
    key: str
    processing_mode: str
    collection_id: str
    bands: tuple[str, ...]
    valid_ranges: tuple[tuple[float, float], ...]
    units: tuple[str, ...] = ()


_AER_AI = ProductSpec(
        key="aer_ai",
        processing_mode="nrti",
        collection_id="COPERNICUS/S5P/NRTI/L3_AER_AI",
        bands=(
            "absorbing_aerosol_index",
            "sensor_altitude",
            "sensor_azimuth_angle",
            "sensor_zenith_angle",
            "solar_azimuth_angle",
            "solar_zenith_angle",
        ),
        units=("1", "m", "degree", "degree", "degree", "degree"),
        valid_ranges=(
            (-100.0, 100.0),
            (700_000.0, 1_000_000.0),
            (-180.0, 180.0),
            (0.0, 90.0),
            (-180.0, 180.0),
            (0.0, 180.0),
        ),
    )
_CLOUD = ProductSpec(
        key="cloud",
        processing_mode="nrti",
        collection_id="COPERNICUS/S5P/NRTI/L3_CLOUD",
        bands=(
            "cloud_fraction",
            "cloud_top_pressure",
            "cloud_top_height",
            "cloud_base_pressure",
            "cloud_base_height",
            "cloud_optical_depth",
            "surface_albedo",
            "sensor_azimuth_angle",
            "sensor_zenith_angle",
            "solar_azimuth_angle",
            "solar_zenith_angle",
        ),
        units=("1", "Pa", "m", "Pa", "m", "1", "1", "degree", "degree", "degree", "degree"),
        valid_ranges=(
            (0.0, 1.0),
            (0.0, 120_000.0),
            (-1_000.0, 30_000.0),
            (0.0, 120_000.0),
            (-1_000.0, 30_000.0),
            (0.0, 500.0),
            (0.0, 1.0),
            (-180.0, 180.0),
            (0.0, 90.0),
            (-180.0, 180.0),
            (0.0, 180.0),
        ),
    )

# Catalog extrema are estimates. Retain signed retrievals, including low signals.
_UNBOUNDED = (-inf, inf)
_NO2 = ProductSpec(
    key="no2",
    processing_mode="nrti",
    collection_id="COPERNICUS/S5P/NRTI/L3_NO2",
    bands=("tropospheric_NO2_column_number_density", "NO2_column_number_density", "cloud_fraction"),
    units=("mol m-2", "mol m-2", "1"),
    valid_ranges=(_UNBOUNDED, _UNBOUNDED, (0.0, 1.0)),
)
_SO2 = ProductSpec(
    key="so2",
    processing_mode="nrti",
    collection_id="COPERNICUS/S5P/NRTI/L3_SO2",
    bands=("SO2_column_number_density", "cloud_fraction"),
    units=("mol m-2", "1"),
    valid_ranges=(_UNBOUNDED, (0.0, 1.0)),
)
_CO = ProductSpec(
    key="co",
    processing_mode="nrti",
    collection_id="COPERNICUS/S5P/NRTI/L3_CO",
    bands=("CO_column_number_density", "cloud_height"),
    units=("mol m-2", "m"),
    valid_ranges=(_UNBOUNDED, _UNBOUNDED),
)


def _with_processing(spec: ProductSpec, processing_mode: str) -> ProductSpec:
    if processing_mode not in {"offl", "nrti"}:
        raise ValueError("processing_mode must be 'offl' or 'nrti'")
    collection_id = spec.collection_id.replace("/NRTI/", f"/{processing_mode.upper()}/")
    return replace(spec, processing_mode=processing_mode, collection_id=collection_id)


PRODUCTS: dict[str, ProductSpec] = {
    "aer_ai": _AER_AI,
    "cloud": _CLOUD,
    "no2": _NO2,
    "so2": _SO2,
    "co": _CO,
}


def product_spec(key: str, processing_mode: str = "nrti") -> ProductSpec:
    try:
        return _with_processing(PRODUCTS[key], processing_mode)
    except KeyError as exc:
        raise ValueError(f"Unknown product {key!r}; choose from {sorted(PRODUCTS)}") from exc
