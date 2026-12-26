# Data contract

## Storage and time

| Item | Meaning |
| --- | --- |
| Grid | A southwest-corner ID selects a 1° window on a 0.01° EPSG:4326 grid. A 5° parent holds 500 × 500 samples. |
| Observation | One Earth Engine asset in one collection. Store indices follow write order. Query results use UTC asset start times. The interval is [start, end). |
| Store | Zarr v3 arrays for float32 values and uint8 per-band masks in `(observation, band, y, x)` order, plus time, orbit and pixel centers. |
| Catalog | One record per completed asset window. Keep `collection_id`, `system_index`, `grid_id`, `zarr_path` and `observation_index` together. |
| Coverage | A mask of zero can occur outside downloaded windows. Consult the catalog or `covered_mask` to identify requested areas. Missing retrievals remain NaN. |
| Quality | Apply the mask for the selected band. The source collections have product-specific filtering. The original L2 QA flags cannot be recovered here. |

See [metadata](metadata.md) for shapes, attributes and legacy support, [products](products.md) for band definitions and [queries](time_series.md) for aggregation rules.

## Batch lifecycle

The [quick start](../README.md) uses three separate directories. Keep the plan as a record of what was requested.

On Windows processes subject to the legacy path limit, the preflight allows up to 259 UTF-16 code units for an absolute file path. It includes the SQLite journal, temporary Parquet catalog and the Zarr 3.5 temporary metadata name. It checks the full plan or the subset specified by `--task-id`, even when `--limit` defers part of the work. For `gee-download --dry-run` only the state plan is written. The offline example checks its Zarr paths before creating the demo directory. No system setting is changed.

```text
run/
  plan/    inventory_request.json  inventory.parquet  coverage_checkpoint.sqlite
           coverage.parquet  manifest.parquet  orbit_pairs.parquet  plan.json
  state/   PLAN_ID/ledger.sqlite  PLAN_ID/telemetry.jsonl
  data/    catalog/PLAN_ID.parquet
           zarr/processing=offl/product=no2/parent=N35_E115_5D/year=2024/cube.zarr
```

- Review `plan_id`, dates, products, number of tasks, space and quota before running `download`. The uncompressed estimate counts data and mask values. It excludes storage overhead, network protocol traffic and retries. The default guards require at least 20 GiB of free space and 1.3 times the selected estimate. They cap a selected batch at 5 GiB of uncompressed arrays. These guards do not impose a network byte limit.
- To recover an interrupted coverage check, rerun the exact `inventory` request with `--reuse-inventory` once its request and inventory files are complete. A different date range, product selection, AOI or mask rule needs a new plan directory.
- Use `--limit` or repeated `--task-id` for a subset. Reuse the same plan, state and output roots to finish. Check `task_status`, including empty and failed tasks. A partial result returns a nonzero exit code. A successful query on a partial archive cannot confirm completion.
- The SQLite ledger records commits after a read-back check. A subsequent invocation skips committed tasks, retries eligible failures and recovers interrupted writes. Preserve older, unbound ledgers for audit. Start with fresh state and output paths if binding cannot be established. A changed manifest fails its checksum check.
- For a later time interval, create a new plan. Write to a single archive sequentially, retain each plan's catalog and check for overlapping asset IDs before combining tables. Reprocessed assets can have different IDs. Do not merge OFFL and NRTI as independent observations.
- Run `validate --all-bands` before sharing or analyzing a cube. An empty catalog fails validation. Back up the catalog and Zarr tree together. A moved batch can be read using `--data-root`. Preserve the original location if you intend to resume a download.

## Bounded pilot

`gee-download` is an exploratory one-cell command. It defaults to NRTI while inventory and queries default to OFFL. Specify `--processing` consistently. A [dry run](../DATA_ACCESS.md) contacts Earth Engine for metadata. With `--dry-run` removed, `--max-images 1` stops at the first usable observation. It can inspect several empty images up to `--candidate-limit`. Use an independent output and state directory for each pilot. A pilot catalog uses local absolute paths and lacks the batch ledger.

## Interpretation

An orbit-level region value is the arithmetic mean of valid selected pixels, without area weighting. Daily, monthly and yearly summaries average valid observation means equally. Track changing spatial coverage. Do not fill gaps with zero or compare a single selected overpass with a full monthly mean. The [city example](../examples/city_series.py) expects exactly one selected OFFL NO₂ scene in each month of one year and uses the same color scale across dates.
