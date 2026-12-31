# Changelog

## Unreleased

- Apply the [GRiTS Noncommercial Software License 1.0](LICENSE) to project-owned
  code starting with `0.1.0rc7`. Commercial use and paid delivery are
  prohibited. Prior grants and third-party terms remain in force.

## 0.1.0rc6

First public prerelease. The earlier release candidates were internal builds.

- Check Windows output paths before requesting pixels or opening the download ledger. The check accounts for temporary Zarr filenames.
- Match Git-tracked paths against the source distribution list before packaging. Keep local research, observation files and interactive viewers out of the distribution.
- Organize the English and Chinese documentation by task and align the time series tutorial with the June 2024 download example.
- Use the MIT license for the software. Data access and use remain subject to the terms of each source.

## 0.1.0rc5

- Added an English screenshot of the same simulated 90-month series as the Chinese preview. The release check verifies both images.
- Aligned the English setup and grid selection instructions with the Chinese guide. Both guides explain how the example and the monthly query summarize observations.

## 0.1.0rc4

- Show 90 synchronized monthly values per site in the static launch-site example. The screenshot uses simulated data. The interactive viewer and observed series stay local.

## 0.1.0rc3

- Replaced the launch-site plot with a static screenshot of the local viewer showing year, product, grid and radius controls. Site and archive inputs are simulated. The viewer and research data remain local.

## 0.1.0rc2

- Limited the launch-site example to one reviewed, synthetic PNG in the source distribution.
- Clarified the five product families, ten Earth Engine collections and local-only data policy.

## 0.1.0rc1

- Added OFFL and NRTI NO₂, SO₂ and CO to aerosol index and cloud products. Added per-band units and signed retrieval handling.
- Unified pilot time and orbit writes with batch storage. Added Zarr v3 pixel centers, mask metadata, source checks and optional all-band validation.
- Fixed missing pixels near broad or split asset footprints. Coverage screening now uses the named primary band.
- Added explicit grid selection, frozen request checks, output-bound recovery, per-observation and calendar queries, xarray windows and optional GeoTIFF export.
- Added an offline demo, six notebooks and fixed-scale NO₂ maps. Separated the launch-site application from the general distribution.

Start new download plans for the revised coverage rule. Existing stores remain readable within the [documented compatibility limits](docs/metadata.md).
