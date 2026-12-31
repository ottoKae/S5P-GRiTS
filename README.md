<img src="assets/logo.svg" alt="S5P-GRiTS" width="148" align="right">

# S5P-GRiTS

**Build local time series cubes from Sentinel-5P Level 3 observations.**

[简体中文](README.zh-CN.md) · [Data access](DATA_ACCESS.md) · [GRiTS Agent](https://github.com/ottoKae/GRiTS_Data_Cubes_Agent) · [Noncommercial use](LICENSE)

Choose a grid and time span, inspect the download plan, then store observations as **Zarr v3** arrays with a **Parquet** catalog. Once stored, you can query pixels and regions offline and export CSV or GeoTIFF files. Each observation keeps the Earth Engine asset ID, orbit, start time and per-band validity masks.

| Topic | Documentation |
| --- | --- |
| User guides | [Products, bands and masks](docs/products.md) · [Time series, maps and exports](docs/time_series.md) |
| Data specifications | [Grid, storage and recovery](docs/data_contract.md) · [Zarr and Parquet metadata](docs/metadata.md) |
| Development and maintenance | [Release scope and local builds](docs/release.md) |

## Try it offline

Use Python 3.11 or newer in a virtual environment. From the extracted source directory, run the following commands. Only installation needs package access. The demonstration creates synthetic NO₂ and CO data for twelve dates, with deliberate gaps in the primary bands.

```sh
python -m pip install ".[export]"
python examples/offline.py --out demo
s5p-grits validate --catalog demo/synthetic/catalog.parquet --all-bands
s5p-grits quicklook --catalog demo/synthetic/catalog.parquet --out demo/map.png
s5p-grits query --catalog demo/synthetic/catalog.parquet --point 116.4 39.9 --size 5 --products no2 co --period month --out demo/point.csv
```

Open `demo/map.png` and `demo/point.csv`. Expect 24 rows, one per product per month. Check the `synthetic` flag, units and valid counts. Choose new output names to run the demo again.

To plot one simulated NO₂ overpass per month with a shared color scale and a time series of regional means, run the command below. For MP4, install `.[video]` and add `--mp4`.

```sh
python examples/city_series.py --catalog demo/synthetic/catalog.parquet --grid N39_E116 --year 2024 --out demo/sequence
```

## Choose a product

**Five Level 3 products** are available in two processing modes each, for **ten Earth Engine collections**. You can select several products in one inventory. The CLI accepts one processing mode per plan.

| Key | Primary variable | Unit |
| --- | --- | --- |
| `no2` | Tropospheric nitrogen dioxide column | mol m⁻² |
| `so2` | Sulfur dioxide column | mol m⁻² |
| `co` | Carbon monoxide column | mol m⁻² |
| `aer_ai` | UV absorbing aerosol index | dimensionless |
| `cloud` | Effective radiometric cloud fraction | 0–1 |

The offline (`offl`) and near-real-time (`nrti`) [Earth Engine collections](docs/products.md) differ in processing schedules and coverage. Specify the mode explicitly. Estimating surface concentrations or emissions from gas columns requires additional information.

## Build from Earth Engine

1. [Register a Cloud project for Earth Engine and enable the API](DATA_ACCESS.md). Run `earthengine authenticate` locally and set `S5P_GRITS_PROJECT` to your project ID. Both inventory queries and downloads use project quota. Keep credentials outside the repository.
2. Choose a 1° cell by its southwest corner. For example, `N39_E116` covers part of Beijing between 116–117° E and 39–40° N. You can use the ID directly or generate a GeoParquet index of all 64,800 cells with `s5p-grits grid-build`.
3. Build an inventory for the requested UTC interval. The start is inclusive and the end is exclusive. For multiple cells, repeat `--grid` or supply a Parquet table with a `grid_id` column using `--aoi`.

```sh
s5p-grits inventory --products no2 co --processing offl --grid N39_E116 --start 2024-06-01 --end 2024-06-03 --out run/plan
```

4. Review `run/plan/plan.json`, the task count and uncompressed byte estimate. Replace `PLAN_ID` below with the reviewed `plan_id`. With no tasks, check product availability and dates. The download command reads actual pixels.

```sh
s5p-grits download --plan-dir run/plan --confirm-plan-id PLAN_ID --output-root run/data --state-root run/state --readers 1
s5p-grits validate --catalog run/data/catalog/PLAN_ID.parquet --data-root run/data --all-bands
s5p-grits query --catalog run/data/catalog/PLAN_ID.parquet --products no2 co --bbox 116.2 39.7 116.6 39.95 --period orbit --out run/region.csv
```

Repeat the same download command to resume. Keep one writer per archive. On Windows, use short paths for both `--output-root` and `--state-root`. If the process has the legacy path limit, the downloader checks temporary file names before signing in or creating the ledger. If a check fails on a new run, shorten the directory named in the message. [The data contract](docs/data_contract.md) covers size limits, recovery, provenance and the separate bounded pilot command.

## Read a cube

```python
from s5p_grits.query import read_window, write_geotiff

ds = read_window("demo/synthetic/catalog.parquet", "no2", bbox=(116.2, 39.7, 116.6, 39.95))
print(ds.time.values, ds.data.attrs["units"])
write_geotiff(ds, "demo/first.tif", index=0)
```

A 1° window contains 100 × 100 samples in EPSG:4326. A 5° parent stores neighboring windows together. The 0.01° output spacing differs from the instrument footprint. Preserve negative retrievals and valid zeros. Use masks, coverage counts and the [metadata guide](docs/metadata.md) to distinguish gaps from unrequested areas.

## What belongs in this repository

| Component | Role |
| --- | --- |
| `s5p_grits/` | Discover, download, store, validate and query observations for any supported region. |
| `examples/` and `notebooks/` | Learn the workflow offline with synthetic inputs. |
| `docs/` and `tests/` | Document and check the grid, quality rules and data interfaces. |

### 90 months at three launch sites

![Simulated absorbing aerosol index at three sites from July 2018 to December 2025 with March 2024 highlighted across all three charts](assets/launch-sites-demo.en.png)

The plots share a timeline and vertical scale. The dashed line marks March 2024 across all three sites. The values and valid overpass counts on the left refer to that month.

For each overpass, the viewer takes the median absorbing aerosol index (AER_AI, unitless) of valid pixels within 25 km of each site. Each point shows the median of those values for one UTC month. Shading spans the 25th to 75th percentiles. The general [monthly query](docs/time_series.md) averages valid overpass means.

**The sites and observations are simulated.** The source distribution includes static screenshots in English and Chinese. The interactive viewer and research data stay local.

## Learn and contribute

Install `.[notebooks,export]` for the six offline notebooks in a Jupyter environment. Start with [building a demo](notebooks/01_quickstart.ipynb), [planning a download](notebooks/02_download_build.ipynb), [points](notebooks/03_point.ipynb), [regions](notebooks/04_region.ipynb), [maps](notebooks/05_spatial.ipynb) or [multiple products](notebooks/06_multi_product.ipynb).

Read [CONTRIBUTING](CONTRIBUTING.md) and [SECURITY](SECURITY.md) before reporting a problem. Cite the software using [CITATION.cff](CITATION.cff) and cite the collections separately. [Data and service terms](DATA_ACCESS.md) apply independently.

## Software license

**[GRiTS Noncommercial Software License 1.0](LICENSE)**　Starting with `0.1.0rc7`, project-owned code is free for noncommercial research, teaching and personal projects. **Commercial use and paid delivery are prohibited**, including paid client work by universities, internal business use and paid APIs. Earlier versions and third-party materials retain their original terms.
