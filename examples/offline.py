"""Build a small synthetic two-product cube with no account or network access."""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from s5p_grits.grid import parse_grid_id
from s5p_grits.products import product_spec
from s5p_grits.query import series
from s5p_grits.store import OrbitStore, preflight_store_path


def build_demo(root: Path) -> Path:
    """Write a fresh synthetic demo under root and return its portable catalog."""
    root = Path(root) / "synthetic"
    products = ("no2", "co")
    for key in products:
        preflight_store_path(root / f"{key}.zarr")
    root.mkdir(parents=True, exist_ok=False)
    cell = parse_grid_id("N39_E116")
    y, x = np.mgrid[: cell.height, : cell.width]
    records = []
    for key in products:
        spec = product_spec(key, "offl")
        store = OrbitStore(root / f"{key}.zarr", spec, cell)
        store.group.attrs.update(source="Synthetic example", synthetic=True)
        for month in range(1, 13):
            time = pd.Timestamp(f"2024-{month:02d}-05T05:00:00Z")
            ms = time.value // 1_000_000
            identifier = f"synthetic-{key}-{month:02d}"
            field = np.exp(-((x - 32 - month) ** 2 + (y - 14) ** 2) / 480)
            cloud = ((x + y + month) % 50) / 50
            if key == "no2":
                column = (field * (2 + np.cos(month / 2)) - 0.05) * 1e-4
                values = np.stack([column, column + 4e-5, cloud])
            else:
                values = np.stack([0.03 + field * 0.02, 1800 * cloud])
            values = values.astype("float32")
            valid = np.ones_like(values, dtype=bool)
            valid[0, (x + y + month) % 23 == 0] = False
            values[~valid] = np.nan
            index = store.write(identifier, cell, values, valid, ms, month)
            store.validate_window(index, cell, values, valid)
            records.append(
                {
                    "product_key": key,
                    "processing_mode": "offl",
                    "collection_id": spec.collection_id,
                    "grid_id": cell.grid_id,
                    "parent_grid_id": cell.parent_grid_id,
                    "synthetic": True,
                    "system_index": identifier,
                    "time_start_ms": ms,
                    "time_iso": time.isoformat(),
                    "orbit": month,
                    "product_id": identifier,
                    "zarr_path": store.path.name,
                    "observation_index": index,
                    "valid_pixels": int(valid[0].sum()),
                }
            )
    catalog = root / "catalog.parquet"
    pd.DataFrame(records).to_parquet(catalog, index=False)
    return catalog


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    catalog = build_demo(parser.parse_args().out)
    frame = series(catalog, point=(116.4, 39.9), size=5, period="month")
    frame.to_csv(catalog.with_name("monthly.csv"), index=False, mode="x")
    print(f"Synthetic data only. {len(frame)} monthly rows. Catalog at {catalog}")
