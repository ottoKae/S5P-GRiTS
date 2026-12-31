# Data access

The software reads selected Level 3 bands from [Copernicus Sentinel-5P on Google Earth Engine](https://developers.google.com/earth-engine/datasets/catalog/sentinel-5p). The [product guide](docs/products.md) links directly to all ten OFFL and NRTI collections. It describes the upstream L2-to-L3 processing, retained variables, units and local masks. No satellite files, credentials or service entitlements are bundled.

## Offline use

Grid generation, the synthetic examples, notebook execution, validation, local queries and plots work without Earth Engine access after dependencies are installed. The `inventory`, `download` and `gee-download` commands contact Google. Even a pilot `--dry-run` queries live metadata.

## Connect your own project

1. Follow Google's [access guide](https://developers.google.com/earth-engine/guides/access). Use a Google account authorized for a Cloud project registered for Earth Engine, with the Earth Engine API enabled. Check the applicable commercial or noncommercial terms and [project quotas](https://developers.google.com/earth-engine/guides/usage).
2. In the environment containing S5P-GRiTS, run `earthengine authenticate` and follow the [official authentication instructions](https://developers.google.com/earth-engine/guides/auth). The CLI uses local credentials without starting a browser login itself.
3. Pass `--project YOUR_PROJECT_ID` or set a project identifier in the current shell. On PowerShell use `$env:S5P_GRITS_PROJECT = "YOUR_PROJECT_ID"`. On a POSIX shell use `export S5P_GRITS_PROJECT=YOUR_PROJECT_ID`. An identifier is not a token. Never paste passwords, access tokens or service account keys into these commands.
4. Test a small metadata query before approving a download.

```sh
s5p-grits gee-download --processing offl --product no2 --grid N39_E116 --start 2024-06-01 --end 2024-06-03 --state-root pilot/state --dry-run
```

Project resolution checks `--project`, `S5P_GRITS_PROJECT`, `GOOGLE_CLOUD_PROJECT` and the Earth Engine credentials file's project field in that order. If no value is found, the Earth Engine client attempts its own initialization. For authorization failures check account, project access and API registration. If quota is restricted, reduce demand or wait for capacity. Check [SECURITY.md](SECURITY.md) before sharing logs.

## Attribution

The [GRiTS Noncommercial Software License 1.0](LICENSE) covers the software. Access to Earth Engine and use of Copernicus data remain subject to their respective terms. Consult the [Copernicus Sentinel legal notice](https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice) and the specific collection page before redistribution. For a derived 2024 map, an example acknowledgment is “Contains modified Copernicus Sentinel data 2024”. Use the actual years. Cite the collection ID, processing mode, band, acquisition interval, grid, filters and aggregation. Keep product IDs and processor versions with the analysis. Cite the software separately using [CITATION.cff](CITATION.cff).
