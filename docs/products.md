# Sentinel-5P product guide

S5P-GRiTS reads selected bands from Google Earth Engine's Copernicus Sentinel-5P Level 3 collections. Earth Engine has already gridded the TROPOMI Level 2 retrievals. The local 0.01° EPSG:4326 grid describes the sampling interval. It does not imply a 0.01° instrument footprint. Each observation refers to an Earth Engine asset, so several observations can share a date.

## Choose a product

The first band drives inventory coverage and quicklooks. Product keys are lowercase and band names are case-sensitive. Both processing modes use the same local band order. The links open the official Earth Engine catalog for each collection.

| Key | Primary band | Interpretation | Catalog |
| --- | --- | --- | --- |
| `aer_ai` | `absorbing_aerosol_index` | UV absorbing aerosol index, dimensionless | [OFFL](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S5P_OFFL_L3_AER_AI) · [NRTI](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S5P_NRTI_L3_AER_AI) |
| `cloud` | `cloud_fraction` | Effective radiometric cloud fraction, 0–1 | [OFFL](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S5P_OFFL_L3_CLOUD) · [NRTI](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S5P_NRTI_L3_CLOUD) |
| `no2` | `tropospheric_NO2_column_number_density` | Tropospheric NO₂ vertical column, mol m⁻² | [OFFL](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S5P_OFFL_L3_NO2) · [NRTI](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S5P_NRTI_L3_NO2) |
| `so2` | `SO2_column_number_density` | SO₂ vertical column for the ground-level retrieval, mol m⁻² | [OFFL](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S5P_OFFL_L3_SO2) · [NRTI](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S5P_NRTI_L3_SO2) |
| `co` | `CO_column_number_density` | Vertically integrated CO column, mol m⁻² | [OFFL](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S5P_OFFL_L3_CO) · [NRTI](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S5P_NRTI_L3_CO) |

Choose `offl` for offline processing or `nrti` for near-real-time processing. Check coverage for the requested interval in the linked catalog and run inventory before downloading. Date ranges and gaps vary by product and mode. Keep modes separate when counting observations or comparing time series. Column amounts alone cannot establish surface concentrations or emissions.

## Additional bands in storage order

- `aer_ai` adds `sensor_altitude` (m) followed by the four viewing and illumination angles below.
- `cloud` adds `cloud_top_pressure` (Pa), `cloud_top_height` (m), `cloud_base_pressure` (Pa), `cloud_base_height` (m), `cloud_optical_depth` (1), `surface_albedo` (1), then the same four angles.
- `no2` adds `NO2_column_number_density` (total vertical column, mol m⁻²) and `cloud_fraction` (1). The tropospheric and total columns are distinct retrievals.
- `so2` adds `cloud_fraction` (1). The alternate 15 km SO₂ retrieval is outside this selection.
- `co` adds `cloud_height` (scattering layer height, m). This product has no `cloud_fraction` band.

The four angles, in degrees, are `sensor_azimuth_angle`, `sensor_zenith_angle`, `solar_azimuth_angle` and `solar_zenith_angle`. A unit of `1` denotes a dimensionless quantity. Read the selected names and units together from the Zarr group attributes `bands` and `band_units` in newly created stores, or inspect the registry offline.

```python
from s5p_grits.products import product_spec

spec = product_spec("no2", "offl")
print(spec.collection_id)
for name, unit in zip(spec.bands, spec.units, strict=True):
    print(name, unit)
```

## Interpreting masks and coverage

Earth Engine applies product-specific quality screening during L3 ingestion. The original L2 `qa_value` field is unavailable in this selection. For each band the local `valid_mask` requires a positive [source mask](https://developers.google.com/earth-engine/apidocs/ee-image-mask), a finite value distinct from the transport fill value and any applicable inclusive range in [products.py](../s5p_grits/products.py). Invalid samples become NaN. Check the mask of each band you use. A valid gas retrieval can have missing cloud information.

The `primary-mask-0.01deg-global-fill-v2` rule tests masks before converting to integers, so positive fractions count as valid. [Earth Engine unmask](https://developers.google.com/earth-engine/apidocs/ee-image-unmask) uses `sameFootprint=False` for both values and masks to avoid clipping a requested window to a misleading dateline-crossing footprint. The coverage check uses the same 0.01° pixel boundaries as the download and accepts Earth Engine's single-band reducer field as well as multi-band results. Filled pixels have a zero mask and cannot create valid observations. When upgrading from an earlier pilot, start a new plan directory and keep prior results separate.

The local checks retain signed gas columns and CO scattering layer heights. Near-zero gas retrievals can be negative. The catalog's estimated extrema are descriptive and the pipeline applies no extra outlier cutoff. For scientific use, document any further filtering, including how you treat extremes. Cloud fractions must lie in [0, 1]. No extra cloud-clear threshold is imposed.

The bounded pilot checks asset bounds first. A swath can span almost the entire longitude range in metadata. Broad bounds remain candidates even for inland grids, and only the local primary-band mask can confirm a usable observation. The candidate limit can truncate a pilot search.

The batch manifest covers all requested products with primary-band coverage. An empty manifest means there were no candidate tasks for the interval and area. The auxiliary `orbit_pairs.parquet` describes only the original aerosol and cloud comparison. A gas-only plan has an empty pair table even when its manifest has tasks.

After enumeration, `inventory_request.json` records the exact request and SHA-256 of `inventory.parquet`. If coverage screening stops, repeat the original command with `--reuse-inventory`. The interval, products, processing mode, AOI file content, selection and coverage rule must match. Reusing a completed plan verifies its inventory, coverage, manifest and pair files and returns the frozen plan unchanged. Use a fresh `--out` for changed requests, a new snapshot or an interrupted enumeration that did not finish writing both inventory files.

Quicklooks show the latest observation per collection. OFFL and NRTI for the same product appear in separate panels, each labeled with its mode and UTC timestamp. Synthetic examples carry a visible label. Choose a new output path for each figure. Gray marks invalid pixels. Cloud fraction uses a fixed scale of 0–1. Other panels use their own 2nd–98th percentiles when distinct. Use a shared physical scale for comparisons across dates.
