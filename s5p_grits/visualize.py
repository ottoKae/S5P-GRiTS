"""Small, dependency-light quicklooks for downloaded S5P-GRiTS windows."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import zarr

from .catalog import resolve_store_path
from .grid import parse_grid_id
from .products import PRODUCTS
from .store import validate_observations

_STYLES = {
    "aer_ai": ("Absorbing aerosol index", "magma", None),
    "cloud": ("Cloud fraction", "Blues", (0.0, 1.0)),
    "no2": ("Tropospheric NO₂ column", "viridis", None),
    "so2": ("SO₂ vertical column", "inferno", None),
    "co": ("CO column", "cividis", None),
}


def _select_rows(catalog: pd.DataFrame, requested_grid: str | None) -> pd.DataFrame:
    required = {
        "product_key",
        "collection_id",
        "grid_id",
        "time_start_ms",
        "zarr_path",
        "observation_index",
    }
    missing = required.difference(catalog.columns)
    if missing:
        raise ValueError(f"Catalog is missing required columns: {sorted(missing)}")
    grids = sorted(catalog["grid_id"].dropna().unique())
    if requested_grid is None:
        if len(grids) != 1:
            raise ValueError(f"Catalog contains {len(grids)} grids; choose one with --grid")
        requested_grid = grids[0]
    selected = catalog[catalog["grid_id"] == requested_grid]
    if selected.empty:
        raise ValueError(f"Grid {requested_grid!r} is absent from the catalog")
    return (
        selected.sort_values("time_start_ms")
        .groupby(["product_key", "collection_id"], as_index=False, sort=False)
        .tail(1)
    )


def _masked_primary(row, cell, store_path: Path):
    group = zarr.open_group(store_path, mode="r")
    validate_observations(group, pd.DataFrame([row]))
    observation_index = int(row.observation_index)
    values = np.asarray(
        group["data"][observation_index, 0, cell.y_slice, cell.x_slice],
        dtype=np.float32,
    )
    valid = np.asarray(
        group["valid_mask"][observation_index, 0, cell.y_slice, cell.x_slice],
        dtype=bool,
    )
    return np.ma.array(values, mask=~valid), bool(group.attrs.get("synthetic", False))


def create_quicklook(
    catalog_path: Path,
    output_path: Path,
    grid_id: str | None = None,
    dpi: int = 180,
    data_root: Path | None = None,
) -> Path:
    """Plot the latest primary band per collection for one logical grid."""
    output_path = Path(output_path)
    if output_path.exists():
        raise FileExistsError(f"Quicklook already exists: {output_path}")
    if dpi < 72 or dpi > 600:
        raise ValueError("dpi must be between 72 and 600")
    catalog = pd.read_parquet(catalog_path)
    rows = _select_rows(catalog, grid_id)
    rows = rows[rows["product_key"].isin(_STYLES)]
    if rows.empty:
        raise ValueError("Catalog has no supported products to visualize")
    cell = parse_grid_id(str(rows.iloc[0]["grid_id"]))
    panels = []
    synthetic = set()
    for row in rows.itertuples(index=False):
        image, flag = _masked_primary(row, cell, resolve_store_path(row, catalog_path, data_root))
        panels.append((row, image))
        synthetic.add(flag)
    if len(synthetic) != 1 or ("synthetic" in rows and set(rows.synthetic) != synthetic):
        raise ValueError("Mixed or inconsistent synthetic data flags")

    figure, axes = plt.subplots(
        1, len(rows), figsize=(6.6 * len(rows), 5.4), squeeze=False, constrained_layout=True
    )
    for axis, (row, image) in zip(axes[0], panels, strict=True):
        mode = row.collection_id.split("/")[2]
        label, cmap_name, limits = _STYLES[row.product_key]
        unit = PRODUCTS[row.product_key].units[0].replace("m-2", "m⁻²")
        cmap = plt.get_cmap(cmap_name).with_extremes(bad="#d9d9d9")
        kwargs = {}
        if limits is not None:
            kwargs.update(vmin=limits[0], vmax=limits[1])
        elif image.count():
            lower, upper = np.nanpercentile(image.compressed(), [2, 98])
            if lower < upper:
                kwargs.update(vmin=float(lower), vmax=float(upper))
        artist = axis.imshow(
            image,
            origin="upper",
            extent=(cell.west, cell.east, cell.south, cell.north),
            interpolation="nearest",
            cmap=cmap,
            **kwargs,
        )
        time_text = pd.to_datetime(row.time_start_ms, unit="ms", utc=True).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
        axis.set_title(f"{label}\n{mode} · {time_text}", fontsize=12)
        axis.set_xlabel("Longitude (°)")
        axis.set_ylabel("Latitude (°)")
        axis.set_aspect("equal")
        axis.grid(color="white", alpha=0.25, linewidth=0.5)
        figure.colorbar(artist, ax=axis, shrink=0.83, label=f"{label} ({unit})")

    prefix = "SYNTHETIC DATA · " if True in synthetic else ""
    figure.suptitle(f"{prefix}S5P-GRiTS quicklook — {cell.grid_id}", fontsize=15)
    buffer = BytesIO()
    try:
        figure.savefig(buffer, format=output_path.suffix[1:] or "png",
                       dpi=dpi, bbox_inches="tight", facecolor="white")
    finally:
        plt.close(figure)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("xb") as stream:
        stream.write(buffer.getbuffer())
    return output_path
