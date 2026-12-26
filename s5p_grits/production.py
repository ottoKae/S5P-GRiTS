"""Manifest-driven, resumable GEE reader with a single Zarr writer."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from importlib.util import find_spec
from pathlib import Path

import numpy as np
import pandas as pd

from . import resources
from .auth import initialize_ee
from .gee import read_asset, read_asset_window
from .grid import parse_grid_id
from .ledger import TaskLedger
from .products import product_spec
from .retry import RetryPolicy, call_with_retry, is_retryable
from .store import OrbitStore, preflight_store_path


def _write_with_retry(store, row, target, values, valid, attempts: int = 6) -> int:
    """Retry transient local file locks without repeating an Earth Engine request."""
    for attempt in range(1, attempts + 1):
        try:
            if getattr(row, "task_kind", "grid") == "site_window":
                index = store.write_region(
                    row.system_index, target.y_slice, target.x_slice, values, valid,
                    int(row.time_start_ms), int(row.orbit),
                )
                store.validate_region(index, target.y_slice, target.x_slice, values, valid)
            else:
                index = store.write(
                    row.system_index, target, values, valid, int(row.time_start_ms), int(row.orbit)
                )
                store.validate_window(index, target, values, valid)
            return index
        except PermissionError:
            if attempt == attempts:
                raise
            time.sleep(min(2.0, 0.1 * 2 ** (attempt - 1)))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_plan(plan_dir: Path, confirm_plan_id: str) -> tuple[dict, pd.DataFrame]:
    plan_dir = Path(plan_dir)
    plan = json.loads((plan_dir / "plan.json").read_text(encoding="utf-8"))
    if confirm_plan_id != plan["plan_id"]:
        raise ValueError("--confirm-plan-id does not match plan.json")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", confirm_plan_id):
        raise ValueError("Invalid plan ID for a local archive")
    manifest_path = plan_dir / "manifest.parquet"
    if _sha256(manifest_path) != plan["manifest_sha256"]:
        raise ValueError("Manifest checksum differs from plan.json")
    manifest = pd.read_parquet(manifest_path)
    if len(manifest) != plan["tasks"]:
        raise ValueError("Manifest row count differs from plan.json")
    if manifest["task_id"].isna().any() or manifest["task_id"].duplicated().any():
        raise ValueError("Task IDs must be present and unique")
    if "task_kind" in manifest:
        allowed = {"grid"}
        if find_spec(f"{__package__}.nested_aoi") is not None:
            allowed.add("site_window")
        if not manifest["task_kind"].isin(allowed).all():
            raise ValueError("This plan contains tasks unsupported by the installed application")
    return plan, manifest


def _fetch(ee, row, retry_policy: RetryPolicy) -> tuple[np.ndarray, np.ndarray, float, int]:
    started = time.perf_counter()
    spec = product_spec(row.product_key, row.processing_mode)
    if getattr(row, "task_kind", "grid") == "site_window":
        from .nested_aoi import circle_mask, site_window_from_record

        window = site_window_from_record(row)
        result, attempts = call_with_retry(
            lambda: read_asset_window(ee, spec, row.system_index, window), retry_policy
        )
        values, valid = result
        spatial_mask = circle_mask(
            window, float(row.center_longitude), float(row.center_latitude), float(row.radius_km)
        )
        valid &= spatial_mask[None, :, :]
        values[~valid] = np.nan
        return values, valid, time.perf_counter() - started, attempts
    result, attempts = call_with_retry(
        lambda: read_asset(ee, spec, row.system_index, parse_grid_id(row.grid_id)), retry_policy
    )
    values, valid = result
    return values, valid, time.perf_counter() - started, attempts


def _append_telemetry(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _catalog_from_ledger(
    ledger: TaskLedger, manifest: pd.DataFrame, output_root: Path, plan_id: str
) -> Path:
    results = ledger.results()
    catalog_root = Path(output_root) / "catalog"
    catalog_root.mkdir(parents=True, exist_ok=True)
    path = catalog_root / f"{plan_id}.parquet"
    catalog = manifest.merge(results, on="task_id", how="inner", validate="one_to_one")
    temporary = path.with_name(f".{path.name}.tmp")
    catalog.to_parquet(temporary, index=False)
    temporary.replace(path)
    return path


def _store_path(output_root: Path, row) -> Path:
    return (
        Path(output_root)
        / "zarr"
        / f"processing={row.processing_mode}"
        / f"product={row.product_key}"
        / f"parent={row.parent_grid_id}"
        / f"year={int(row.year)}"
        / "cube.zarr"
    )


def run_plan(
    ee,
    plan_dir: Path,
    confirm_plan_id: str,
    output_root: Path,
    state_root: Path,
    readers: int = 2,
    limit: int | None = None,
    deadline_seconds: float = 120.0,
    retry_attempts: int = 5,
    minimum_free_gib: float = 20.0,
    max_uncompressed_gib: float = 5.0,
    failure_threshold: int = 8,
    only_task_ids: list[str] | None = None,
    *,
    project: str | None = None,
) -> dict[str, object]:
    if readers < 1 or readers > 8:
        raise ValueError("readers must be between 1 and 8")
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    if deadline_seconds < 10 or deadline_seconds > 1800:
        raise ValueError("deadline_seconds must be between 10 and 1800")
    if max_uncompressed_gib <= 0:
        raise ValueError("max_uncompressed_gib must be positive")
    if failure_threshold < 1:
        raise ValueError("failure_threshold must be positive")
    plan, manifest = load_plan(plan_dir, confirm_plan_id)
    plan_id = plan["plan_id"]
    ledger_path = Path(state_root) / plan_id / "ledger.sqlite"
    telemetry_path = ledger_path.parent / "telemetry.jsonl"
    selected = manifest
    if only_task_ids:
        unknown = sorted(set(only_task_ids) - set(manifest["task_id"]))
        if unknown:
            raise ValueError(f"Requested task IDs are absent from manifest: {unknown}")
        selected = manifest[manifest["task_id"].isin(only_task_ids)]
    if resources.WINDOWS_MAX_PATH is not None:
        resources.preflight_path(ledger_path.with_suffix(".sqlite-journal"), "--state-root")
        resources.preflight_path(Path(output_root) / "catalog" / f".{plan_id}.parquet.tmp", "--output-root")
        columns = ["processing_mode", "product_key", "parent_grid_id", "year"]
        for row in selected[columns].drop_duplicates().itertuples(index=False):
            preflight_store_path(_store_path(output_root, row))
    if ee is None:
        ee, _ = initialize_ee(project)
    ee.data.setDeadline(deadline_seconds * 1000)
    with TaskLedger(ledger_path, plan_id) as ledger:
        ledger.bind_archive(output_root, plan["manifest_sha256"])
        ledger.register(manifest["task_id"].tolist())
        recovered_tasks = ledger.recover_interrupted_and_transient_writes()
        pending = ledger.pending_ids()
        work = selected[selected["task_id"].isin(pending)].copy()
        work = work.sort_values(
            ["year", "product_key", "parent_grid_id", "time_start_ms", "grid_id"]
        )
        if limit is not None:
            work = work.head(limit)
        selected_bytes = int(work["uncompressed_bytes"].sum()) if not work.empty else 0
        if selected_bytes > max_uncompressed_gib * 1024**3:
            raise RuntimeError(
                f"Selected tasks require {selected_bytes / 1024**3:.2f} GiB uncompressed, "
                f"above --max-uncompressed-gib={max_uncompressed_gib}"
            )
        disk = resources.preflight_disk(output_root, selected_bytes, minimum_free_gib)
        retry_policy = RetryPolicy(attempts=retry_attempts)
        _append_telemetry(
            telemetry_path,
            {
                "event": "run_start",
                "time": time.time(),
                "plan_id": plan_id,
                "selected_tasks": len(work),
                "selected_uncompressed_bytes": selected_bytes,
                "readers": readers,
                "deadline_seconds": deadline_seconds,
                "disk": disk,
                "rss_bytes": resources.process_rss_bytes(),
                "recovered_tasks": recovered_tasks,
            },
        )
        stores: dict[tuple[str, str, str, int], OrbitStore] = {}
        futures: dict[Future, tuple] = {}
        rows = iter(work.itertuples(index=False))
        completed_this_run = 0
        failed_this_run = 0
        skipped_empty_this_run = 0
        consecutive_failures = 0
        circuit_open = False
        run_started = time.perf_counter()
        selected_tasks = len(work)

        def submit_one(pool) -> bool:
            try:
                row = next(rows)
            except StopIteration:
                return False
            ledger.start(row.task_id)
            futures[pool.submit(_fetch, ee, row, retry_policy)] = row
            return True

        with ThreadPoolExecutor(max_workers=readers, thread_name_prefix="s5p-reader") as pool:
            for _ in range(min(readers * 2, len(work))):
                if not submit_one(pool):
                    break
            while futures:
                done, _ = wait(futures, return_when=FIRST_COMPLETED)
                for future in done:
                    row = futures.pop(future)
                    try:
                        values, valid, elapsed, request_attempts = future.result()
                        valid_pixels = int(valid[0].sum())
                        if not valid_pixels:
                            ledger.skip_empty(row.task_id)
                            skipped_empty_this_run += 1
                        else:
                            ledger.mark_writing(row.task_id)
                            key = (
                                row.processing_mode,
                                row.product_key,
                                row.parent_grid_id,
                                int(row.year),
                            )
                            if getattr(row, "task_kind", "grid") == "site_window":
                                from .nested_aoi import site_window_from_record

                                target = site_window_from_record(row)
                            else:
                                target = parse_grid_id(row.grid_id)
                            if target.parent_grid_id != row.parent_grid_id:
                                raise ValueError(f"Parent grid mismatch for task {row.task_id}")
                            if key not in stores:
                                path = _store_path(output_root, row)
                                if not path.resolve().is_relative_to(Path(output_root).resolve()):
                                    raise ValueError(f"Store path escapes output root: {path}")
                                stores[key] = OrbitStore(
                                    path, product_spec(row.product_key, row.processing_mode), target
                                )
                            store = stores[key]
                            index = _write_with_retry(store, row, target, values, valid)
                            relative = store.path.resolve().relative_to(Path(output_root).resolve())
                            ledger.commit_result(
                                row.task_id,
                                relative.as_posix(),
                                index,
                                valid.reshape(valid.shape[0], -1).sum(axis=1).astype(int).tolist(),
                                elapsed,
                            )
                            completed_this_run += 1
                    except Exception as exc:  # noqa: BLE001 - record remote and local task failures
                        retryable = is_retryable(exc) or "no valid primary pixels" in str(exc)
                        ledger.fail(row.task_id, exc, retryable=retryable)
                        failed_this_run += 1
                        consecutive_failures += 1
                        _append_telemetry(
                            telemetry_path,
                            {
                                "event": "task_failed",
                                "time": time.time(),
                                "task_id": row.task_id,
                                "retryable": retryable,
                                "error_class": type(exc).__name__,
                                "error": str(exc)[:1000],
                            },
                        )
                        if consecutive_failures >= failure_threshold:
                            circuit_open = True
                    else:
                        # A telemetry failure must never downgrade a durable task result.
                        consecutive_failures = 0
                        payload = {
                            "event": "task_committed" if valid_pixels else "task_skipped_empty",
                            "time": time.time(),
                            "task_id": row.task_id,
                            "elapsed_seconds": elapsed,
                            "request_attempts": request_attempts,
                        }
                        if valid_pixels:
                            payload.update(
                                valid_pixels=valid_pixels, disk=resources.disk_snapshot(output_root),
                                rss_bytes=resources.process_rss_bytes(),
                            )
                        _append_telemetry(telemetry_path, payload)
                    finished = completed_this_run + skipped_empty_this_run + failed_this_run
                    elapsed_run = time.perf_counter() - run_started
                    rate = finished / elapsed_run if elapsed_run > 0 else 0.0
                    remaining = max(0, selected_tasks - finished)
                    print(
                        json.dumps(
                            {
                                "event": "progress",
                                "finished": finished,
                                "selected": selected_tasks,
                                "committed": completed_this_run,
                                "skipped_empty": skipped_empty_this_run,
                                "failed": failed_this_run,
                                "eta_seconds": remaining / rate if rate > 0 else None,
                                "circuit_open": circuit_open,
                            }
                        ),
                        flush=True,
                    )
                    if not circuit_open:
                        submit_one(pool)
        catalog = _catalog_from_ledger(ledger, manifest, output_root, plan_id)
        summary = ledger.summary()
        _append_telemetry(
            telemetry_path,
            {
                "event": "run_end",
                "time": time.time(),
                "plan_id": plan_id,
                "completed_this_run": completed_this_run,
                "failed_this_run": failed_this_run,
                "skipped_empty_this_run": skipped_empty_this_run,
                "circuit_open": circuit_open,
                "task_status": summary,
            },
        )
    unfinished = sum(
        count for state, count in summary.items()
        if state not in {"committed", "skipped_empty", "failed_terminal"}
    )
    return {
        "status": "partial" if circuit_open or failed_this_run or unfinished or summary.get("failed_terminal") else "ok",
        "plan_id": plan_id,
        "completed_this_run": completed_this_run,
        "failed_this_run": failed_this_run,
        "skipped_empty_this_run": skipped_empty_this_run,
        "circuit_open": circuit_open,
        "ledger": str(ledger_path.resolve()),
        "catalog": str(catalog.resolve()),
        "task_status": summary,
        "telemetry": str(telemetry_path.resolve()),
    }
