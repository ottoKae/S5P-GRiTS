"""Command-line interface for S5P-GRiTS."""

from __future__ import annotations

import argparse
import json
from importlib.util import find_spec
from pathlib import Path

import numpy as np
import pandas as pd
import zarr

from . import __version__, query
from .auth import initialize_ee
from .catalog import append_catalog, resolve_store_path
from .gee import list_observations, read_observation
from .grid import build_grid_catalog, parse_grid_id
from .inventory import create_gee_plan
from .production import run_plan
from .products import PRODUCTS, product_spec
from .resources import preflight_path
from .store import OrbitStore, preflight_store_path, validate_observations
from .visualize import create_quicklook


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="s5p-grits")
    root.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = root.add_subparsers(dest="command", required=True)

    grid = sub.add_parser("grid-build", help="Create a new global 1-degree grid catalog")
    grid.add_argument("--out", type=Path, default=Path("outputs/grids/s5p_grid_1deg.parquet"))

    download = sub.add_parser("gee-download", help="Download a bounded GEE L3 pilot into Zarr")
    download.add_argument("--product", choices=sorted(PRODUCTS), required=True)
    download.add_argument("--processing", choices=("offl", "nrti"), default="nrti")
    download.add_argument("--grid", required=True)
    download.add_argument("--start", required=True)
    download.add_argument("--end", required=True)
    download.add_argument("--max-images", type=int, default=1)
    download.add_argument(
        "--candidate-limit",
        type=int,
        default=128,
        help="Maximum latitude-intersecting assets inspected for valid pixels",
    )
    download.add_argument("--project")
    download.add_argument("--output-root", type=Path, default=Path("outputs"))
    download.add_argument("--state-root", type=Path, default=Path("state"))
    download.add_argument("--dry-run", action="store_true")

    validate = sub.add_parser("validate", help="Validate catalog rows and referenced Zarr stores")
    validate.add_argument("--catalog", type=Path, default=Path("state/catalog.parquet"))
    validate.add_argument("--data-root", type=Path)
    validate.add_argument(
        "--all-bands",
        action="store_true",
        help="Verify data and masks for every catalog window and band",
    )

    quicklook = sub.add_parser(
        "quicklook", help="Render masked primary-product maps from a download catalog"
    )
    quicklook.add_argument("--catalog", type=Path, required=True)
    quicklook.add_argument("--out", type=Path, required=True)
    quicklook.add_argument("--grid", help="Required only when the catalog contains multiple grids")
    quicklook.add_argument("--data-root", type=Path)
    quicklook.add_argument("--dpi", type=int, default=180)

    inventory = sub.add_parser(
        "inventory", help="Build a complete paginated GEE inventory and immutable task manifest"
    )
    inventory.add_argument("--processing", choices=("offl", "nrti"), default="offl")
    inventory.add_argument("--products", nargs="+", choices=sorted(PRODUCTS), required=True)
    area = inventory.add_mutually_exclusive_group(required=True)
    area.add_argument("--aoi", type=Path, help="Parquet table with a grid_id column")
    area.add_argument("--grid", action="append", help="1-degree grid ID, repeatable")
    inventory.add_argument("--start", required=True)
    inventory.add_argument("--end", required=True)
    inventory.add_argument("--out", type=Path, required=True)
    inventory.add_argument("--project")
    inventory.add_argument("--page-size", type=int, default=500)
    inventory.add_argument("--coverage-batch-size", type=int, default=64)
    inventory.add_argument("--deadline-seconds", type=float, default=180.0)
    inventory.add_argument("--retry-attempts", type=int, default=5)
    inventory.add_argument(
        "--reuse-inventory",
        action="store_true",
        help="Reuse a previously written inventory.parquet after strict request checks",
    )

    production = sub.add_parser("download", help="Execute a confirmed immutable manifest")
    production.add_argument("--plan-dir", type=Path, required=True)
    production.add_argument("--confirm-plan-id", required=True)
    production.add_argument("--output-root", type=Path, default=Path("outputs"))
    production.add_argument("--state-root", type=Path, default=Path("state"))
    production.add_argument("--project")
    production.add_argument("--readers", type=int, default=2)
    production.add_argument("--limit", type=int)
    production.add_argument("--deadline-seconds", type=float, default=120.0)
    production.add_argument("--retry-attempts", type=int, default=5)
    production.add_argument("--minimum-free-gib", type=float, default=20.0)
    production.add_argument("--max-uncompressed-gib", type=float, default=5.0)
    production.add_argument("--failure-threshold", type=int, default=8)
    production.add_argument(
        "--task-id", action="append", help="Restrict execution to specific manifest task IDs"
    )

    query.add_parser(sub)
    if find_spec(f"{__package__}.launch_cli") is not None:
        from .launch_cli import add_parsers

        add_parsers(sub)
        inventory.add_argument(
            "--complex", action="append", help="Restrict an AOI table to launch_complex_id values"
        )
    return root


def grid_build(args) -> int:
    result = build_grid_catalog(args.out)
    print(json.dumps({"status": "ok", "grid_catalog": str(result.resolve())}, ensure_ascii=False))
    return 0


def gee_download(args) -> int:
    if args.max_images < 1 or args.max_images > 32:
        raise ValueError("--max-images must be between 1 and 32 for the pilot downloader")
    if args.candidate_limit < args.max_images or args.candidate_limit > 2048:
        raise ValueError("--candidate-limit must be >= --max-images and <= 2048")
    cell = parse_grid_id(args.grid)
    spec = product_spec(args.product, args.processing)
    plan_path = args.state_root / "last_plan.json"
    catalog_path = args.state_root / "catalog.parquet"
    zarr_path = (
        args.output_root
        / "zarr"
        / f"processing={spec.processing_mode}"
        / cell.parent_grid_id
        / f"{spec.key}_orbit.zarr"
    )
    preflight_path(plan_path, "--state-root")
    if not args.dry_run:
        preflight_path(catalog_path.with_name(".catalog.parquet.tmp"), "--state-root")
        preflight_store_path(zarr_path)
    ee, project = initialize_ee(args.project)
    observations, collection = list_observations(
        ee, spec, cell, args.start, args.end, args.candidate_limit
    )
    plan = {
        "source": "gee",
        "software_version": __version__,
        "product": spec.key,
        "processing_mode": spec.processing_mode,
        "collection_id": spec.collection_id,
        "grid_id": cell.grid_id,
        "parent_grid_id": cell.parent_grid_id,
        "start": args.start,
        "end": args.end,
        "candidate_images": len(observations),
        "max_valid_images": args.max_images,
        "bands": list(spec.bands),
        "request_pixels_per_image": 100 * 100,
        "uncompressed_bytes_per_image": 100 * 100 * len(spec.bands) * (4 + 1),
        "project_configured": bool(project),
    }
    args.state_root.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(plan, ensure_ascii=False))
    if args.dry_run or not observations:
        return 0

    store = None
    downloaded = 0
    skipped_empty = 0
    for observation in observations:
        values, valid = read_observation(ee, spec, collection, observation, cell)
        if not valid[0].any():
            skipped_empty += 1
            print(json.dumps({"skipped_empty": observation.system_index}))
            continue
        if store is None:
            store = OrbitStore(zarr_path, spec, cell)
        index = store.write(
            observation.system_index, cell, values, valid, observation.time_start_ms, observation.orbit
        )
        store.validate_window(index, cell, values, valid)
        append_catalog(
            catalog_path,
            {
                "product_key": spec.key,
                "processing_mode": spec.processing_mode,
                "collection_id": spec.collection_id,
                "grid_id": cell.grid_id,
                "parent_grid_id": cell.parent_grid_id,
                "system_index": observation.system_index,
                "time_start_ms": observation.time_start_ms,
                "time_iso": observation.time_iso,
                "orbit": observation.orbit,
                "product_id": observation.product_id,
                "processor_version": observation.processor_version,
                "algorithm_version": observation.algorithm_version,
                "zarr_path": str(zarr_path.resolve()),
                "observation_index": index,
                "valid_pixels": int(valid[0].sum()),
            },
        )
        print(json.dumps({"downloaded": observation.system_index, "valid_pixels": int(valid[0].sum())}))
        downloaded += 1
        if downloaded >= args.max_images:
            break
    if downloaded == 0:
        raise RuntimeError(
            f"No valid pixels found after inspecting {len(observations)} candidate assets"
        )
    print(json.dumps({"status": "ok", "downloaded_images": downloaded, "skipped_empty": skipped_empty}))
    return 0


def validate(args) -> int:
    frame = pd.read_parquet(args.catalog)
    failures = ["Catalog has no observations"] if frame.empty else []
    groups = {}
    for index, row in enumerate(frame.itertuples(index=False)):
        try:
            path = resolve_store_path(row, args.catalog, args.data_root)
            groups.setdefault(path, []).append(index)
        except (OSError, ValueError) as exc:
            failures.append(f"row {index}: {exc}")
    for path, indices in groups.items():
        try:
            group = zarr.open_group(path, mode="r")
            rows = frame.iloc[indices]
            validate_observations(group, rows)
            for row in rows.itertuples(index=False):
                if getattr(row, "task_kind", "grid") == "site_window":
                    if find_spec(f"{__package__}.nested_aoi") is None:
                        raise ValueError("This catalog requires the original site-window application")
                    from .nested_aoi import site_window_from_record

                    region = site_window_from_record(row)
                else:
                    region = parse_grid_id(row.grid_id)
                if region.parent_grid_id != row.parent_grid_id:
                    raise ValueError(f"parent grid mismatch for {row.grid_id}")
                mask = group["valid_mask"][
                    int(row.observation_index), 0, region.y_slice, region.x_slice
                ]
                if (mask > 1).any():
                    raise ValueError(f"Non-binary primary mask for {row.system_index}")
                count = int(mask.sum())
                if count != row.valid_pixels:
                    failures.append(
                        f"valid pixel mismatch: {row.system_index}/{row.grid_id} "
                        f"catalog={row.valid_pixels} zarr={count}"
                    )
                if args.all_bands:
                    key = (int(row.observation_index), slice(None), region.y_slice, region.x_slice)
                    masks = group["valid_mask"][key]
                    values = group["data"][key]
                    if (masks > 1).any() or not np.array_equal(masks == 1, np.isfinite(values)):
                        raise ValueError(f"Inconsistent data and masks for {row.system_index}")
                    expected = getattr(row, "valid_pixels_by_band", None)
                    if expected is not None and masks.sum(axis=(1, 2)).tolist() != json.loads(expected):
                        raise ValueError(f"Band count mismatch for {row.system_index}")
        except Exception as exc:  # noqa: BLE001 - report each unreadable group and check the rest
            failures.append(f"{path}: {type(exc).__name__}: {exc}")
    result = {"rows": len(frame), "failures": failures, "status": "ok" if not failures else "failed"}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if not failures else 1


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "grid-build":
        return grid_build(args)
    if args.command == "gee-download":
        return gee_download(args)
    if args.command == "validate":
        return validate(args)
    if args.command == "quicklook":
        result = create_quicklook(args.catalog, args.out, args.grid, args.dpi, data_root=args.data_root)
        print(json.dumps({"status": "ok", "quicklook": str(result.resolve())}))
        return 0
    if args.command == "inventory":
        if args.deadline_seconds < 10 or args.deadline_seconds > 1800:
            raise ValueError("--deadline-seconds must be between 10 and 1800")
        aoi = args.aoi
        if args.grid:
            if getattr(args, "complex", None):
                raise ValueError("--complex requires --aoi")
            grids = sorted({parse_grid_id(value).grid_id for value in args.grid})
            args.out.mkdir(parents=True, exist_ok=True)
            aoi = args.out / "selected_grids.parquet"
            if aoi.exists():
                if pd.read_parquet(aoi)["grid_id"].tolist() != grids:
                    raise ValueError("Selected grids changed. Use a new --out directory.")
            else:
                pd.DataFrame({"grid_id": grids}).to_parquet(aoi, index=False)
        ee, _ = initialize_ee(args.project)
        ee.data.setDeadline(args.deadline_seconds * 1000)
        result = create_gee_plan(
            ee=ee,
            processing_mode=args.processing,
            product_keys=args.products,
            aoi_path=aoi,
            start=args.start,
            end=args.end,
            output_dir=args.out,
            page_size=args.page_size,
            complex_ids=getattr(args, "complex", None),
            coverage_batch_size=args.coverage_batch_size,
            retry_attempts=args.retry_attempts,
            reuse_inventory=args.reuse_inventory,
        )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if args.command == "download":
        result = run_plan(
            None,
            args.plan_dir,
            args.confirm_plan_id,
            args.output_root,
            args.state_root,
            args.readers,
            args.limit,
            args.deadline_seconds,
            args.retry_attempts,
            args.minimum_free_gib,
            args.max_uncompressed_gib,
            args.failure_threshold,
            args.task_id,
            project=args.project,
        )
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["status"] == "ok" else 1
    if args.command == "query":
        return query.run(args)
    from .launch_cli import run

    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
