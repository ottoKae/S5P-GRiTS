# S5P-GRiTS cube metadata

A Parquet catalog row identifies an observed window in a Zarr v3 group. Keep the catalog with the stores. It records the window, the source asset and product versions, while a store can include many windows and large unwritten areas. The software_version attribute records the creating software version. The current group schema is `s5p-grits-orbit-v1`.

## Spatial grid

The output grid uses longitude and latitude in EPSG:4326. Each 1° logical cell has 100 × 100 pixels of 0.01° and belongs to a 5° × 5° parent with 500 × 500 pixels. This is the target grid requested from Earth Engine for its Sentinel-5P Level 3 images. Grid spacing describes the output samples. It does not establish the ground resolution of a sensor footprint.

Grid IDs encode the southwest corner. For example, `N39_E116` covers 116–117° E, 39–40° N and belongs to `N35_E115_5D`. Parent boundaries use floor division, so `S01_W001` belongs to `S05_W005_5D`. Run `s5p-grits grid-build` to generate the 64,800-cell GeoParquet index at `outputs/grids/s5p_grid_1deg.parquet`. Use `--out` for a different location. The command refuses to overwrite existing files.

Columns increase eastward and rows increase southward. For zero-based parent indices, the pixel center is given by

```python
longitude = parent_west + (x + 0.5) * 0.01
latitude = parent_south + 5 - (y + 0.5) * 0.01
```

## Group and array contract

| Array | Dimensions | Stored type | Meaning |
| --- | --- | --- | --- |
| `data` | observation, band, y, x | float32 | Source values in the units of the selected band. Unwritten pixels default to NaN. |
| `valid_mask` | observation, band, y, x | uint8 | 1 for a valid pixel in this band, 0 for invalid or unwritten. |
| `observation_time_ms` | observation | int64 | Earth Engine `system:time_start` in UTC milliseconds since 1970-01-01. This is the image start time. Individual pixel acquisition times may differ. |
| `orbit` | observation | int32 | Source `ORBIT` number. The missing sentinel for both observation coordinates is −1. |
| `longitude` | x | float64 | Pixel centers, degrees east. |
| `latitude` | y | float64 | Pixel centers, degrees north. |

The science and mask arrays use chunks of `(1, 1, 256, 256)` and Zstandard compression. The observation axis follows write order. Sort by time for analysis and retain `system_index` to distinguish assets. More than one observation may occur on a date.

The group attributes `source`, `product_key`, `processing_mode` and `collection_id` describe provenance. For a downloaded observation `i`, the Earth Engine asset ID is `collection_id + "/" + observation_ids[i]`. Processing modes have separate stores. The offline example uses `synthetic=true` and generated IDs. The spatial attributes are `grid_version`, `crs`, `parent_grid_id`, `parent_west`, `parent_south` and `pixel_size_degree`.

Use the same band index in `bands`, `band_units` and `band_valid_ranges`. Index 0 denotes the primary band. A null lower or upper limit means that this side is unbounded. The downloader combines each band's Earth Engine mask with checks for finite values, fill values and the configured inclusive range. A zero can be valid. Some trace gas retrievals can be negative. Use the mask for the selected band, including for cloud auxiliary variables. The mask alone does not establish fitness for a given analysis.

## Catalog and validation

The combination of `collection_id`, `system_index` and `grid_id` identifies a downloaded logical window. The catalog also contains `time_start_ms`, `orbit`, `product_id`, `processor_version` and `algorithm_version` when available. `observation_index` is a zero-based position in the referenced store. `valid_pixels` counts valid primary-band pixels in that window.

Pilot catalogs use absolute `zarr_path` values. Batch paths are relative to the output root, which is normally the directory containing `catalog/`. With a relocated batch catalog, supply `--data-root`. An explicit root restricts resolved paths to that directory, including absolute paths. Use only trusted catalogs. Absolute paths can identify local users and should be removed or replaced before sharing.

To resume an interrupted batch, repeat `download` with the same confirmed plan, state root and output root. The SQLite ledger binds the manifest checksum and resolved output root, and checks for missing store metadata before skipping committed tasks. An interruption after commit can leave the derived catalog behind the ledger. Rerunning the command rebuilds it without repeating completed requests. A batch that contains only empty windows produces an empty catalog with its columns intact. Preserve old ledgers that lack an archive binding and use fresh state and output directories for new downloads.

`s5p-grits validate --catalog state/catalog.parquet` checks the store signature, grid, array dimensions, observation indices, asset IDs, time and orbit alignment, and primary-mask counts for the catalog windows. Add `--all-bands` to read each catalog window's science and mask values and check finiteness and per-band counts when available. Older per-band stores can be read without modification. When an early pilot has only data and mask arrays, a warning identifies the catalog as the sole source for time and orbit. Existing coordinate arrays that disagree with the catalog fail validation.

The earliest shared three-dimensional masks cannot establish per-band validity. Strict validation rejects them. The query interface can inspect the primary band of these early AER_AI and CLOUD pilots with a warning. Use a new download for other bands.

## Read one window

This example reads the first logical-grid row in a pilot catalog, retaining zero values where the source mask is valid.

```python
from pathlib import Path

import numpy as np
import pandas as pd
import zarr

from s5p_grits.catalog import resolve_store_path
from s5p_grits.grid import parse_grid_id
from s5p_grits.store import validate_observations

catalog = Path("state/catalog.parquet")
rows = pd.read_parquet(catalog).head(1)
row = rows.iloc[0]
group = zarr.open_group(resolve_store_path(row, catalog), mode="r")
validate_observations(group, rows)
cell = parse_grid_id(row.grid_id)
key = (int(row.observation_index), 0, cell.y_slice, cell.x_slice)
window = np.where(group["valid_mask"][key] == 1, group["data"][key], np.nan)
print(group.attrs["bands"][0], window.shape, np.isfinite(window).sum())
```

With a Zarr v3 compatible xarray installation, `xr.open_zarr(path, chunks=None, consolidated=False)` exposes the spatial and observation coordinates of new stores. Xarray may decode the time values into datetimes automatically. Use `decode_times=False` to keep the epoch scale.
