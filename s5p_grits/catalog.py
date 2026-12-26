"""Atomic Parquet catalog updates for completed logical windows."""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd

CATALOG_COLUMNS = [
    "product_key",
    "processing_mode",
    "collection_id",
    "grid_id",
    "parent_grid_id",
    "system_index",
    "time_start_ms",
    "time_iso",
    "orbit",
    "product_id",
    "processor_version",
    "algorithm_version",
    "zarr_path",
    "observation_index",
    "valid_pixels",
]


def resolve_store_path(row, catalog_path: Path, data_root: Path | None = None) -> Path:
    """Resolve a pilot or batch catalog reference, enforcing any explicit data root."""
    reference = getattr(row, "zarr_path", None)
    if not isinstance(reference, (str, Path)) or not str(reference).strip():
        raise ValueError("Missing zarr_path in catalog")
    path = Path(reference)
    if data_root is None and path.is_absolute():
        return path.resolve()
    if data_root is None:
        parent = Path(catalog_path).parent
        default = parent.parent if parent.name == "catalog" else parent
        data_root = getattr(row, "data_root", default)
        if pd.isna(data_root):
            data_root = default
    root = Path(data_root).resolve()
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"Store path escapes data root: {path}")
    return resolved


def append_catalog(path: Path, record: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        frame = pd.read_parquet(path)
        if "processing_mode" not in frame:
            frame["processing_mode"] = frame["collection_id"].str.split("/").str[2].str.lower()
    else:
        frame = pd.DataFrame(columns=CATALOG_COLUMNS)
    key = ["collection_id", "grid_id", "system_index"]
    if not frame.empty:
        duplicate = (frame[key] == pd.Series({name: record[name] for name in key})).all(axis=1)
        frame = frame.loc[~duplicate]
    frame = pd.concat([frame, pd.DataFrame([record], columns=CATALOG_COLUMNS)], ignore_index=True)
    frame = frame.sort_values(["product_key", "time_start_ms", "grid_id", "system_index"])
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, path)
