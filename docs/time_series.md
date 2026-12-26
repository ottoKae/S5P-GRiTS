# Local time series and maps

Use `s5p-grits query` to extract a CSV, `series` for a pandas table, or
`read_window` for an xarray Dataset. All three read local files without
contacting Earth Engine. Try the [offline notebooks](../notebooks/01_quickstart.ipynb)
from a source checkout. The demo's `synthetic` flag follows its values into
CSV, xarray and GeoTIFF outputs. A query that combines marked synthetic
stores with unmarked stores raises an error.

## Extract an observation series

The examples use the [README download](../README.md) for June 1–2, 2024 UTC.
Replace `PLAN_ID` with your plan ID and adjust the dates to match your catalog.
This query reads the primary NO₂ band within a 3 × 3 neighborhood and writes
one row per catalogued observation.

```console
s5p-grits query --catalog run/data/catalog/PLAN_ID.parquet --data-root run/data --products no2 --processing offl --point 116.4 39.9 --size 3 --start 2024-06-01 --end 2024-06-03 --out results/no2.csv
```

Use a new filename. The CLI opens the CSV in exclusive creation mode.
The `--start` instant is inclusive and `--end` is exclusive. Times without
an offset are UTC. The filter applies to the observation start recorded in
the catalog. This is a scene timestamp, so individual pixel times may differ.

Choose one spatial selector. All inputs use longitude, latitude in degrees
on the EPSG:4326 grid with 0.01° spacing.

| CLI selector | Python argument | Included pixels |
| --- | --- | --- |
| `--point 116.4 39.9 --size 3` | `point=(116.4, 39.9), size=3` | The containing cell and its neighbors in a centered square. Widths are 1 (default), 3, 5 or 7. On a grid line, choose the cell to the east or south. |
| `--bbox 116.2 39.7 116.6 39.95` | `bbox=(116.2, 39.7, 116.6, 39.95)` | Centers in west, south, east, north bounds. Include the west and north edges, exclude the east and south edges. |
| `--geojson area.geojson` | `geojson="area.geojson"` | Centers inside or on the boundary of a Polygon or MultiPolygon. The Python API also accepts a GeoJSON dictionary. Features are combined by union, including support for holes. |

The query joins adjacent 1° catalog windows, including across 5° parent
boundaries and year partitions. It reads the selected band's intersecting
Zarr slices. A single request can span up to 500 rows and 500 columns.
Split larger areas or antimeridian crossings into local windows. Windows
outside the global grid and areas containing no pixel centers raise errors.

Use trusted local catalogs and stores. The default data root is the parent
of the `catalog` directory or the containing directory for a standalone
Parquet file. Older catalogs may supply absolute store paths or a row-level
data root. Set `data_root` explicitly to restrict store references to a
known directory. For pilot catalogs, point it to the original output root.
Early pilots without time or orbit arrays use the catalog's timestamps and
orbits with a warning. A legacy three-dimensional mask supports only the
primary band.

## Compare products by month

```python
from pathlib import Path
from s5p_grits.query import series

catalog = Path("run/data/catalog/PLAN_ID.parquet")
box = (116.2, 39.7, 116.6, 39.95)
monthly = series(
    catalog, products=["no2", "co"], processing="offl", bbox=box,
    start="2024-06-01", end="2024-06-03", period="month",
)
print(monthly.pivot(index="time", columns=["product_key", "band", "units"], values="mean"))
```

This example requires both products in the selected catalog and area.
The two-day sample gives one partial June summary per product. For a longer
series, use a catalog spanning multiple months and extend the query dates.
Omit `products` to include all available products for a single processing
mode. The default is `offl`. Set `processing="nrti"` for near-real-time
observations. Each product uses its own primary band unless you specify
`band` by exact name. A band override must exist in every selected product.

### Interpret coverage and missing values

For `period="orbit"`, a row represents one product and source
`system_index`. Different products keep their own timestamps and orbit IDs.
The query counts each position once when windows overlap. It uses the
union of valid pixels and raises an error if two valid values disagree at
the same position in one observation.

| Column | Meaning per observation |
| --- | --- |
| `selected_pixels` | Number of requested grid centers after the spatial mask |
| `covered_pixels` | Selected centers in a catalogued window for this observation |
| `valid_pixels` | Covered centers that pass the stored band mask |
| `mean` | Arithmetic mean of valid values, with equal weight per cell |
| `valid_observations` | 1 when at least one pixel is valid, otherwise 0 |

For a 3 × 3 query, counts of 9 selected, 6 covered and 5 valid mean that
three centers are outside the available catalog windows and one covered
center failed its mask. The mean uses five values. A fully masked
observation retains its row and has a NaN mean, written as an empty CSV
field. An observation absent from the catalog contributes no row.

Calendar periods `day`, `month` and `year` begin at midnight UTC. Each
observation with a valid mean contributes equal weight. Counts sum across
observations, so pixel counts represent pixel-observation pairs. Periods
with rows but no valid values retain NaN. Gaps are never interpolated.
Inspect coverage before comparing dates, as the contributing cells can
change. Spatial means use the grid cells directly without area weighting.

## Open a map and export a GeoTIFF

Install the `export` extra with `python -m pip install ".[export]"` from
the repository root. Reuse `catalog` and `box` from the monthly example.

```python
from s5p_grits.query import read_window, write_geotiff

ds = read_window(
    catalog, "no2", bbox=box, start="2024-06-01", end="2024-06-03",
)
print(ds.time.values, ds.data.attrs)
print(ds.valid_mask.sum(("latitude", "longitude")))
write_geotiff(ds, "results/first_observation.tif", index=0)
```

`read_window` materializes all matching observations in memory. Restrict
dates for large areas, or use `series` to summarize one observation at a
time. The `data`, `valid_mask` and `covered_mask` arrays use
`(observation, latitude, longitude)`. The two-dimensional `selected_mask`
marks the requested centers. Latitude decreases from north to south.
The observation coordinates include UTC `time`, `system_index` and `orbit`.

The GeoTIFF contains one north-up float32 band, the original grid spacing,
UTC observation time, product and band metadata. Unselected, uncovered
and invalid cells all use NaN nodata. Keep the Dataset to distinguish those
three cases. Existing output files are protected from replacement.
