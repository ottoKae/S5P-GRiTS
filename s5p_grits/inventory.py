"""Complete Earth Engine inventory and immutable download-plan generation."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import time
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import pandas as pd

from . import __version__
from .grid import PIXEL_SIZE_DEGREES, parse_grid_id
from .products import ProductSpec, product_spec
from .retry import RetryPolicy, call_with_retry

METADATA_KEYS = [
    "system:index",
    "system:time_start",
    "ORBIT",
    "PRODUCT_ID",
    "PROCESSOR_VERSION",
    "ALGORITHM_VERSION",
    "BUILD_DATE",
    "L3_PROCESSING_TIME",
    "LAT_MIN",
    "LAT_MAX",
    "LON_MIN",
    "LON_MAX",
]

COVERAGE_RULE = "primary-mask-0.01deg-global-fill-v2"
MANIFEST_COLUMNS = (
    "task_id", "processing_mode", "product_key", "collection_id", "grid_id",
    "parent_grid_id", "system_index", "time_start_ms", "year", "orbit", "product_id",
    "processor_version", "algorithm_version", "expected_bands", "uncompressed_bytes",
)


def _atomic_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _month_windows(start: str, end: str) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    begin = pd.Timestamp(start, tz="UTC")
    stop = pd.Timestamp(end, tz="UTC")
    if begin >= stop:
        raise ValueError("start must be earlier than end")
    boundaries = [begin]
    cursor = begin
    while cursor < stop:
        next_month = (cursor.tz_localize(None).to_period("M") + 1).start_time.tz_localize("UTC")
        cursor = min(next_month, stop)
        boundaries.append(cursor)
    return list(pairwise(boundaries))


def _page_metadata(
    ee,
    collection,
    page_size: int,
    offset: int,
    retry_policy: RetryPolicy | None = None,
) -> list[dict[str, object]]:
    page = collection.toList(page_size, offset)
    operation = page.map(
        lambda item: ee.Image(item).toDictionary(METADATA_KEYS)
    ).getInfo
    if retry_policy is None:
        return operation()
    result, _ = call_with_retry(operation, retry_policy)
    return result


def enumerate_product(
    ee,
    spec: ProductSpec,
    start: str,
    end: str,
    page_size: int = 500,
    retry_policy: RetryPolicy | None = None,
) -> pd.DataFrame:
    """Enumerate every asset in monthly pages; no user candidate truncation is allowed."""
    if page_size < 1 or page_size > 5000:
        raise ValueError("page_size must be between 1 and 5000")
    records: list[dict[str, object]] = []
    for window_start, window_end in _month_windows(start, end):
        collection = (
            ee.ImageCollection(spec.collection_id)
            .filterDate(window_start.isoformat(), window_end.isoformat())
            .sort("system:time_start")
        )
        count_operation = collection.size().getInfo
        if retry_policy is None:
            count = int(count_operation())
        else:
            count, _ = call_with_retry(count_operation, retry_policy)
            count = int(count)
        month_records: list[dict[str, object]] = []
        for offset in range(0, count, page_size):
            month_records.extend(
                _page_metadata(
                    ee,
                    collection,
                    min(page_size, count - offset),
                    offset,
                    retry_policy,
                )
            )
        if len(month_records) != count:
            raise RuntimeError(
                f"Inventory page mismatch for {spec.key} {window_start:%Y-%m}: "
                f"expected {count}, received {len(month_records)}"
            )
        for info in month_records:
            records.append(
                {
                    "product_key": spec.key,
                    "processing_mode": spec.processing_mode,
                    "collection_id": spec.collection_id,
                    "system_index": str(info.get("system:index", "")),
                    "time_start_ms": int(info.get("system:time_start", 0)),
                    "orbit": int(info.get("ORBIT", -1)),
                    "product_id": str(info.get("PRODUCT_ID", "")),
                    "processor_version": str(info.get("PROCESSOR_VERSION", "")),
                    "algorithm_version": str(info.get("ALGORITHM_VERSION", "")),
                    "build_date": str(info.get("BUILD_DATE", "")),
                    "l3_processing_time": str(info.get("L3_PROCESSING_TIME", "")),
                    "lat_min": float(info.get("LAT_MIN", -90)),
                    "lat_max": float(info.get("LAT_MAX", 90)),
                    "lon_min": float(info.get("LON_MIN", -180)),
                    "lon_max": float(info.get("LON_MAX", 180)),
                    "inventory_month": window_start.strftime("%Y-%m"),
                }
            )
    if not records:
        return pd.DataFrame(columns=[
            "product_key", "processing_mode", "collection_id", "system_index", "time_start_ms",
            "orbit", "product_id", "processor_version", "algorithm_version", "build_date",
            "l3_processing_time", "lat_min", "lat_max", "lon_min", "lon_max", "inventory_month",
        ])
    frame = pd.DataFrame(records)
    duplicate = frame.duplicated(["product_key", "processing_mode", "system_index"], keep=False)
    if duplicate.any():
        repeated = frame.loc[duplicate, "system_index"].unique().tolist()[:10]
        raise ValueError(f"Inventory contains duplicate assets: {repeated}")
    return frame.sort_values(
        ["product_key", "time_start_ms", "system_index"]
    ).reset_index(drop=True)


def _asset_intersects_grid(asset, cell) -> bool:
    """Broad longitude bounds alone cannot rule out a swath, even away from ±180°."""
    if asset.lat_min > cell.north or asset.lat_max < cell.south:
        return False
    width = asset.lon_max - asset.lon_min
    if width >= 300:
        return True
    if width < 0:
        return asset.lon_min <= cell.east or asset.lon_max >= cell.west
    return asset.lon_min <= cell.east and asset.lon_max >= cell.west


class CoverageCheckpoint:
    """Transactional coverage-batch ledger bound to one inventory/AOI signature."""

    def __init__(self, path: Path, signature: str):
        signature = f"{COVERAGE_RULE}:{signature}"
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS batches (
                batch_id TEXT PRIMARY KEY,
                product_key TEXT NOT NULL,
                begin_index INTEGER NOT NULL,
                asset_count INTEGER NOT NULL,
                hit_count INTEGER NOT NULL,
                completed_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS hits (
                batch_id TEXT NOT NULL,
                product_key TEXT NOT NULL,
                system_index TEXT NOT NULL,
                grid_id TEXT NOT NULL,
                PRIMARY KEY (batch_id, product_key, system_index, grid_id)
            );
            """
        )
        row = self.connection.execute(
            "SELECT value FROM metadata WHERE key = 'signature'"
        ).fetchone()
        if row is not None and row[0] != signature:
            self.connection.close()
            raise ValueError(
                "Coverage checkpoint belongs to a different inventory/AOI request or mask rule. "
                "Use a new plan directory."
            )
        self.connection.execute(
            "INSERT OR IGNORE INTO metadata(key, value) VALUES ('signature', ?)",
            (signature,),
        )
        self.connection.commit()

    def completed(self, batch_id: str) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM batches WHERE batch_id = ?", (batch_id,)
        ).fetchone() is not None

    def commit(
        self,
        batch_id: str,
        product_key: str,
        begin_index: int,
        asset_count: int,
        hits: list[dict[str, object]],
    ) -> None:
        with self.connection:
            self.connection.executemany(
                """
                INSERT OR IGNORE INTO hits(batch_id, product_key, system_index, grid_id)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (batch_id, hit["product_key"], hit["system_index"], hit["grid_id"])
                    for hit in hits
                ],
            )
            self.connection.execute(
                """
                INSERT OR REPLACE INTO batches(
                    batch_id, product_key, begin_index, asset_count, hit_count, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (batch_id, product_key, begin_index, asset_count, len(hits), time.time()),
            )

    def frame(self) -> pd.DataFrame:
        return pd.read_sql_query(
            "SELECT product_key, system_index, grid_id FROM hits", self.connection
        )

    def close(self) -> None:
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()


def _coverage_signature(inventory: pd.DataFrame, grid_ids: list[str]) -> str:
    assets = inventory[["product_key", "collection_id", "system_index"]].sort_values(
        ["product_key", "collection_id", "system_index"]
    )
    digest = hashlib.sha256()
    digest.update("\n".join(grid_ids).encode("utf-8"))
    digest.update(pd.util.hash_pandas_object(assets, index=False).values.tobytes())
    return digest.hexdigest()


def _coverage_batch(ee, features, batch, product_key, collection_id, retry_policy):
    """Reduce source masks on the same pixel boundaries as computePixels."""
    primary_band = product_spec(product_key).bands[0]
    names = [f"c{index:03d}" for index in range(len(batch))]
    masks = [
        ee.Image(f"{collection_id}/{row.system_index}")
        .select(primary_band)
        .mask()
        .gt(0)
        .unmask(0, sameFootprint=False)
        .rename(name)
        .toUint8()
        for name, row in zip(names, batch.itertuples(index=False), strict=True)
    ]
    stack = ee.Image.cat(masks)
    operation = stack.reduceRegions(
        collection=features,
        reducer=ee.Reducer.max(),
        crsTransform=[PIXEL_SIZE_DEGREES, 0, -180, 0, -PIXEL_SIZE_DEGREES, 90],
        crs="EPSG:4326",
        tileScale=4,
    ).getInfo
    if retry_policy is None:
        reduced = operation()
    else:
        reduced, _ = call_with_retry(operation, retry_policy)
    by_name = dict(zip(names, batch["system_index"], strict=True))
    # A single-band reduceRegions uses the reducer name instead of the band name.
    for feature in reduced["features"]:
        properties = feature["properties"]
        if len(names) == 1 and "max" in properties:
            properties[names[0]] = properties["max"]
        if not by_name.keys() <= properties.keys():
            raise ValueError("Unexpected coverage result columns from Earth Engine")
        yield properties, by_name


def screen_grid_coverage(
    ee,
    inventory: pd.DataFrame,
    aoi: pd.DataFrame,
    batch_size: int = 64,
    checkpoint_path: Path | None = None,
    retry_policy: RetryPolicy | None = None,
    progress=None,
) -> pd.DataFrame:
    """Return exact primary-band coverage using batched mask reductions."""
    if batch_size < 1 or batch_size > 128:
        raise ValueError("coverage batch_size must be between 1 and 128")
    grid_ids = sorted(aoi["grid_id"].dropna().unique())
    features = ee.FeatureCollection(
        [
            ee.Feature(
                ee.Geometry.Rectangle(
                    [cell.west, cell.south, cell.east, cell.north],
                    proj="EPSG:4326",
                    geodesic=False,
                ),
                {"grid_id": cell.grid_id},
            )
            for cell in (parse_grid_id(value) for value in grid_ids)
        ]
    )
    groups = list(inventory.groupby(["product_key", "collection_id"], sort=True))
    total_batches = sum((len(group) + batch_size - 1) // batch_size for _, group in groups)
    signature = _coverage_signature(inventory, grid_ids)
    checkpoint = CoverageCheckpoint(
        checkpoint_path or Path(":memory:"), signature
    )
    finished_batches = 0
    try:
        for (product_key, collection_id), group in groups:
            ordered = group.sort_values(["time_start_ms", "system_index"]).reset_index(drop=True)
            for begin in range(0, len(ordered), batch_size):
                batch = ordered.iloc[begin : begin + batch_size]
                identity = "|".join(
                    [product_key, collection_id, *grid_ids, *batch["system_index"].tolist()]
                )
                batch_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
                if checkpoint.completed(batch_id):
                    finished_batches += 1
                    if progress is not None:
                        progress(finished_batches, total_batches, True, 0)
                    continue
                batch_hits: list[dict[str, object]] = []
                for properties, by_name in _coverage_batch(
                    ee, features, batch, product_key, collection_id, retry_policy
                ):
                    selected_grid = str(properties.get("grid_id", ""))
                    for name, system_index in by_name.items():
                        value = properties.get(name)
                        if value is not None and float(value) > 0:
                            batch_hits.append(
                                {
                                    "product_key": product_key,
                                    "system_index": system_index,
                                    "grid_id": selected_grid,
                                }
                            )
                checkpoint.commit(batch_id, product_key, begin, len(batch), batch_hits)
                finished_batches += 1
                if progress is not None:
                    progress(finished_batches, total_batches, False, len(batch_hits))
        result = checkpoint.frame()
    finally:
        checkpoint.close()
    if not result.empty:
        result = result.drop_duplicates().sort_values(
            ["product_key", "system_index", "grid_id"]
        ).reset_index(drop=True)
    return result


def build_manifest(
    inventory: pd.DataFrame,
    aoi: pd.DataFrame,
    processing_mode: str,
    start: str,
    end: str,
    aoi_hash: str,
    coverage: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, dict[str, object]]:
    identifiers = sorted(aoi["grid_id"].dropna().unique())
    cells = [parse_grid_id(value) for value in identifiers]
    tasks: list[dict[str, object]] = []
    inventory_lookup = {
        (row.product_key, row.system_index): row for row in inventory.itertuples(index=False)
    }
    if coverage is None:
        candidates = [
            (asset, cell)
            for asset in inventory.itertuples(index=False)
            for cell in cells
            if _asset_intersects_grid(asset, cell)
        ]
    else:
        candidates = [
            (inventory_lookup[(row.product_key, row.system_index)], parse_grid_id(row.grid_id))
            for row in coverage.itertuples(index=False)
        ]
    for asset, cell in candidates:
        spec = product_spec(asset.product_key, processing_mode)
        task_key = f"{processing_mode}|{asset.product_key}|{cell.grid_id}|{asset.system_index}"
        tasks.append(
            {
                "task_id": hashlib.sha256(task_key.encode("utf-8")).hexdigest()[:24],
                "processing_mode": processing_mode,
                "product_key": asset.product_key,
                "collection_id": asset.collection_id,
                "grid_id": cell.grid_id,
                "parent_grid_id": cell.parent_grid_id,
                "system_index": asset.system_index,
                "time_start_ms": asset.time_start_ms,
                "year": datetime.fromtimestamp(
                    asset.time_start_ms / 1000, tz=UTC
                ).year,
                "orbit": asset.orbit,
                "product_id": getattr(asset, "product_id", ""),
                "processor_version": getattr(asset, "processor_version", ""),
                "algorithm_version": getattr(asset, "algorithm_version", ""),
                "expected_bands": len(spec.bands),
                "uncompressed_bytes": 100 * 100 * len(spec.bands) * 5,
            }
        )
    manifest = pd.DataFrame(tasks, columns=MANIFEST_COLUMNS)
    if not manifest.empty:
        manifest = manifest.sort_values(
            ["year", "product_key", "parent_grid_id", "time_start_ms", "grid_id"]
        ).reset_index(drop=True)
        if manifest["task_id"].duplicated().any():
            raise ValueError("Task ID collision or duplicate manifest row")
    config = {
        "coverage_rule": COVERAGE_RULE,
        "processing_mode": processing_mode,
        "start": str(pd.Timestamp(start, tz="UTC")),
        "end": str(pd.Timestamp(end, tz="UTC")),
        "aoi_sha256": aoi_hash,
        "inventory_rows": len(inventory),
        "task_ids": manifest["task_id"].tolist() if not manifest.empty else [],
    }
    plan_id = hashlib.sha256(
        json.dumps(config, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:20]
    plan = {
        "plan_id": plan_id,
        "software_version": __version__,
        "coverage_rule": COVERAGE_RULE,
        "created_at": datetime.now(UTC).isoformat(),
        "processing_mode": processing_mode,
        "start": start,
        "end": end,
        "aoi_sha256": aoi_hash,
        "logical_grids": len(identifiers),
        "parent_grids": int(manifest["parent_grid_id"].nunique()) if not manifest.empty else 0,
        "inventory_assets": len(inventory),
        "tasks": len(manifest),
        "uncompressed_bytes": int(manifest["uncompressed_bytes"].sum()) if not manifest.empty else 0,
    }
    return manifest, plan


def _git_commit() -> str | None:
    root = Path(__file__).resolve().parents[1]
    if not (root / ".git").exists():
        return None
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def pair_manifest(manifest: pd.DataFrame) -> pd.DataFrame:
    """Pair AER_AI and CLOUD by grid and orbit, retaining unmatched assets."""
    columns = ["grid_id", "parent_grid_id", "year", "orbit"]
    product_frames = {}
    for key in ("aer_ai", "cloud"):
        selected = manifest[manifest["product_key"] == key][
            [*columns, "task_id", "system_index", "time_start_ms"]
        ].copy()
        duplicate = selected.duplicated(columns, keep=False)
        selected["ambiguous"] = duplicate
        product_frames[key] = selected.rename(
            columns={
                "task_id": f"{key}_task_id",
                "system_index": f"{key}_system_index",
                "time_start_ms": f"{key}_time_start_ms",
                "ambiguous": f"{key}_ambiguous",
            }
        )
    paired = product_frames["aer_ai"].merge(
        product_frames["cloud"], on=columns, how="outer", validate="many_to_many", indicator=True
    )
    paired["pair_status"] = paired["_merge"].map(
        {"both": "paired", "left_only": "aer_ai_only", "right_only": "cloud_only"}
    )
    paired["time_delta_ms"] = (
        paired["aer_ai_time_start_ms"] - paired["cloud_time_start_ms"]
    ).abs()
    paired["ambiguous"] = paired["aer_ai_ambiguous"].eq(True) | paired[
        "cloud_ambiguous"
    ].eq(True)
    return paired.drop(columns="_merge").sort_values(
        ["year", "grid_id", "orbit", "pair_status"]
    ).reset_index(drop=True)


def create_gee_plan(
    ee,
    processing_mode: str,
    product_keys: list[str],
    aoi_path: Path,
    start: str,
    end: str,
    output_dir: Path,
    page_size: int = 500,
    complex_ids: list[str] | None = None,
    coverage_batch_size: int = 64,
    retry_attempts: int = 5,
    reuse_inventory: bool = False,
) -> dict[str, object]:
    """Inventory GEE and write a frozen candidate manifest plus plan metadata."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    plan_path = output_dir / "plan.json"
    request_path = output_dir / "inventory_request.json"
    inventory_path = output_dir / "inventory.parquet"
    coverage_checkpoint = output_dir / "coverage_checkpoint.sqlite"
    coverage_path = output_dir / "coverage.parquet"
    manifest_path = output_dir / "manifest.parquet"
    pairs_path = output_dir / "orbit_pairs.parquet"
    artifacts = (coverage_path, manifest_path, pairs_path)
    if not reuse_inventory and any(path.exists() for path in (
        plan_path, request_path, inventory_path, coverage_checkpoint, *artifacts
    )):
        raise FileExistsError("Plan files already exist. Use a new --out or --reuse-inventory.")
    products = sorted(set(product_keys))
    if not products:
        raise ValueError("At least one product is required")
    specs = [product_spec(key, processing_mode) for key in products]
    aoi_path = Path(aoi_path)
    aoi = pd.read_parquet(aoi_path)
    if complex_ids:
        if "launch_complex_id" not in aoi:
            raise ValueError("AOI table has no launch_complex_id column")
        unknown = sorted(set(complex_ids) - set(aoi["launch_complex_id"]))
        if unknown:
            raise ValueError(f"Unknown launch complex IDs: {unknown}")
        aoi = aoi[aoi["launch_complex_id"].isin(complex_ids)].copy()
    if "grid_id" not in aoi or aoi["grid_id"].dropna().empty:
        raise ValueError("AOI table must contain at least one grid_id")
    request = {
        "start": start,
        "end": end,
        "products": products,
        "processing_mode": processing_mode,
        "aoi_sha256": _sha256(aoi_path),
        "coverage_rule": COVERAGE_RULE,
    }
    if complex_ids:
        request["launch_complex_ids"] = sorted(set(complex_ids))
    retry_policy = RetryPolicy(attempts=retry_attempts)
    if reuse_inventory:
        if not request_path.is_file() or not inventory_path.is_file():
            raise FileNotFoundError("Reuse requires both inventory_request.json and inventory.parquet")
        saved = json.loads(request_path.read_text(encoding="utf-8"))
        if saved.get("request") != request:
            raise ValueError("Inventory request differs. Use a new --out for changed requests.")
        inventory_hash = _sha256(inventory_path)
        if saved.get("inventory_sha256") != inventory_hash:
            raise ValueError("Inventory checksum differs from inventory_request.json")
        if plan_path.exists():
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            if any(plan.get(key) != value for key, value in request.items()):
                raise ValueError("Inventory request differs from frozen plan.json")
            if plan.get("inventory_sha256") != inventory_hash:
                raise ValueError("Inventory checksum differs from plan.json")
            for artifact in artifacts:
                if _sha256(artifact) != plan.get(f"{artifact.stem}_sha256"):
                    raise ValueError(f"{artifact.name} checksum differs from plan.json")
            return {"status": "ok", **plan, "plan_reused": True, "output_dir": str(output_dir.resolve())}
        inventory = pd.read_parquet(inventory_path)
        expected = {spec.key: spec.collection_id for spec in specs}
        if not inventory["product_key"].map(expected).eq(inventory["collection_id"]).all():
            raise ValueError("Inventory collection IDs differ from the request")
        if not inventory["processing_mode"].eq(processing_mode).all():
            raise ValueError("Inventory processing mode differs from the request")
        timestamps = pd.to_datetime(inventory["time_start_ms"], unit="ms", utc=True)
        if not timestamps.between(
            pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC"), inclusive="left"
        ).all():
            raise ValueError("Existing inventory contains assets outside the requested interval")
    else:
        frames = [
            enumerate_product(ee, spec, start, end, page_size, retry_policy) for spec in specs
        ]
        inventory = pd.concat(frames, ignore_index=True)
        temporary = inventory_path.with_name(".inventory.parquet.tmp")
        inventory.to_parquet(temporary, index=False)
        temporary.replace(inventory_path)
        inventory_hash = _sha256(inventory_path)
        _atomic_json(request_path, {"request": request, "inventory_sha256": inventory_hash})

    def emit_progress(finished, total, resumed, hits):
        print(
            json.dumps(
                {
                    "event": "coverage_progress",
                    "finished_batches": finished,
                    "total_batches": total,
                    "resumed_batch": resumed,
                    "batch_hits": hits,
                }
            ),
            flush=True,
        )

    coverage = screen_grid_coverage(
        ee,
        inventory,
        aoi,
        batch_size=coverage_batch_size,
        checkpoint_path=coverage_checkpoint,
        retry_policy=retry_policy,
        progress=emit_progress,
    )
    coverage.to_parquet(coverage_path, index=False)
    manifest, plan = build_manifest(
        inventory,
        aoi,
        processing_mode,
        start,
        end,
        request["aoi_sha256"],
        coverage=coverage,
    )
    manifest.to_parquet(manifest_path, index=False)
    pairs = pair_manifest(manifest)
    pairs.to_parquet(pairs_path, index=False)
    plan.update(
        {
            **request,
            "inventory_sha256": inventory_hash,
            "coverage_sha256": _sha256(coverage_path),
            "coverage_rows": len(coverage),
            "manifest_sha256": _sha256(manifest_path),
            "orbit_pairs_sha256": _sha256(pairs_path),
            "paired_grid_orbits": int((pairs["pair_status"] == "paired").sum()),
            "aer_ai_only_grid_orbits": int((pairs["pair_status"] == "aer_ai_only").sum()),
            "cloud_only_grid_orbits": int((pairs["pair_status"] == "cloud_only").sum()),
            "ambiguous_grid_orbits": int(pairs["ambiguous"].sum()),
            "code_commit": _git_commit(),
            "inventory_reused": reuse_inventory,
            "coverage_batch_size": coverage_batch_size,
            "coverage_checkpoint": coverage_checkpoint.name,
        }
    )
    _atomic_json(plan_path, plan)
    return {"status": "ok", **plan, "output_dir": str(output_dir.resolve())}
