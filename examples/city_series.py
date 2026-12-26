"""Show one Sentinel-5P OFFL NO₂ overpass per calendar month on one 1° grid."""

import argparse
from contextlib import ExitStack
from pathlib import Path

import matplotlib as mpl
import numpy as np
import pandas as pd
from matplotlib.animation import FFMpegWriter
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import ListedColormap, PowerNorm
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator
from PIL import Image

from s5p_grits.grid import parse_grid_id
from s5p_grits.query import read_window

INK, MUTED, TEAL, ACCENT = "#162841", "#556880", "#097978", "#DF542A"
PAPER, GRID, INVALID = "#FAFBFD", "#DCE3EB", "#B8C5D2"
UNIT = "µmol m⁻²"
MAP = ListedColormap(mpl.colormaps["magma"](np.linspace(0.08, 1, 192))).with_extremes(bad=INVALID)


def _scale(values):
    """Use the full data range, including valid negative retrievals, across all dates."""
    if not np.isfinite(values).any():
        raise ValueError("The selected observations contain no valid NO₂ pixels")
    low, high = min(0, np.nanmin(values)), max(0, np.nanmax(values))
    step = 10 ** (np.floor(np.log10(high - low)) - 1) if high > low else 1
    norm = PowerNorm(0.5, np.floor(low / step) * step, np.ceil(high / step) * step or step)
    ticks = np.unique(np.round(norm.inverse(np.linspace(0, 1, 5)) / step) * step)
    return norm, ticks


def _text(fig, x, y, label, size=12, color=INK, bold=False, align="left"):
    return fig.text(
        x,
        y,
        label,
        fontsize=size,
        color=color,
        va="center",
        ha=align,
        weight="bold" if bold else "normal",
    )


def _header(height, cell, year, synthetic, scale):
    fig = Figure(figsize=(16, height), dpi=100, facecolor=PAPER)
    FigureCanvasAgg(fig)
    location = "Beijing area" if cell.grid_id == "N39_E116" else cell.grid_id
    ew, ns = ("E" if cell.west >= 0 else "W"), ("N" if cell.south >= 0 else "S")
    bounds = f"{abs(cell.west)}–{abs(cell.east)}°{ew}   {abs(cell.south)}–{abs(cell.north)}°{ns}"
    tag = "SYNTHETIC DEMO" if synthetic else "SENTINEL-5P   /   TROPOMI"
    _text(fig, 0.04, 1 - 0.48 / height, f"S5P-GRiTS     /     {tag}", 12, TEAL, True)
    _text(fig, 0.04, 1 - 0.98 / height, f"Tropospheric NO₂   ·   {year}", 29, bold=True)
    _text(
        fig,
        0.04,
        1 - 1.52 / height,
        f"{location}    ·    {bounds}    ·    Single overpass per month (UTC)",
        13,
        MUTED,
    )

    norm, ticks = scale
    _text(fig, 0.69, 1 - 0.48 / height, f"Shared square-root scale   ·   {UNIT}", 12, bold=True)
    ax = fig.add_axes([0.69, 1 - 0.89 / height, 0.27, 0.18 / height])
    bar = fig.colorbar(mpl.cm.ScalarMappable(norm, MAP), cax=ax, orientation="horizontal", ticks=ticks)
    bar.outline.set_visible(False)
    ax.tick_params(length=0, pad=6, colors=INK, labelsize=11)
    _text(fig, 0.69, 1 - 1.52 / height, "■", 13, INVALID)
    _text(fig, 0.704, 1 - 1.52 / height, "No valid value", 10, MUTED)
    source = (
        f"Synthetic example generated locally with S5P-GRiTS ({year})"
        if synthetic
        else f"Contains modified Copernicus Sentinel data ({year})   ·   Sentinel-5P OFFL L3 via Google Earth Engine"
    )
    _text(fig, 0.04, 0.36 / height, source, 10, MUTED)
    _text(
        fig,
        0.96,
        0.36 / height,
        f"{cell.grid_id}    ·    0.01° grid    ·    North up",
        10,
        MUTED,
        align="right",
    )
    return fig


def _map(fig, x, top, width, values, norm):
    height = width * fig.get_figwidth() / fig.get_figheight()
    ax = fig.add_axes([x, top - height, width, height])
    ax.set_axis_off()
    return ax.imshow(values, cmap=MAP, norm=norm, interpolation="nearest", origin="upper")


def _line(fig, rect, times, means, compact=False):
    ax = fig.add_axes(rect, facecolor=PAPER)
    ax.spines[:].set_visible(False)
    ax.grid(axis="y", color=GRID, linewidth=1)
    ax.tick_params(colors=MUTED, labelsize=11, length=0, pad=8)
    ax.plot(
        times,
        means,
        color=TEAL,
        linewidth=2.7,
        marker="o",
        markersize=9,
        markeredgecolor=PAPER,
        markeredgewidth=1.8,
    )
    ax.set_xticks(times, times.strftime("%b" if compact else "%d %b"))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
    low, high = min(0, np.nanmin(means)), max(0, np.nanmax(means))
    span = high - low or 1
    ax.set_ylim(low - 0.05 * span, high + 0.20 * span)
    ax.margins(x=0.03)
    if not compact:
        for i, (date, value) in enumerate(zip(times, means, strict=True)):
            if np.isfinite(value):
                # Move labels away from steep neighboring segments.
                left = i > 0 and means[i - 1] > value + 0.3 * span
                right = i + 1 < len(times) and means[i + 1] > value + 0.3 * span
                offset = 12 * (int(left) - int(right))
                ax.annotate(
                    f"{value:.1f}",
                    (date, value),
                    xytext=(offset, 11),
                    textcoords="offset points",
                    ha="center",
                    fontsize=11,
                    color=INK,
                    weight="bold",
                )
    return ax


def _palette():
    # One GIF palette keeps identical map values the same color across frames.
    colors = list(MAP.colors[:, :3])
    for tone in (INK, MUTED, TEAL, ACCENT, GRID, INVALID):
        colors.extend(np.linspace(mpl.colors.to_rgb(tone), mpl.colors.to_rgb(PAPER), 10))
    palette = Image.new("P", (1, 1))
    palette.putpalette(np.rint(np.array(colors) * 255).astype("uint8").tobytes())
    return palette


def render(catalog, grid, year, out, mp4=False):
    cell = parse_grid_id(grid)
    ds = read_window(
        catalog,
        "no2",
        bbox=(cell.west, cell.south, cell.east, cell.north),
        start=f"{year}-01-01",
        end=f"{year + 1}-01-01",
    )
    times = pd.DatetimeIndex(ds.time.values, tz="UTC")
    if times.month.tolist() != list(range(1, 13)):
        raise ValueError("Choose a catalog with exactly one OFFL NO₂ overpass in each month of the year")
    if ds.attrs["band"] != "tropospheric_NO2_column_number_density" or ds.attrs["units"] != "mol m-2":
        raise ValueError("Expected tropospheric NO₂ in mol m-2")
    values = ds.data.values.astype("float64") * 1e6
    counts = np.isfinite(values).sum(axis=(1, 2))
    means = np.divide(
        np.nansum(values, axis=(1, 2)), counts, where=counts > 0, out=np.full(len(times), np.nan)
    )
    coverage = counts / values[0].size * 100
    scale = _scale(values)
    header = cell, year, ds.attrs.get("synthetic", False), scale
    if mp4:
        from imageio_ffmpeg import get_ffmpeg_exe

        ffmpeg = get_ffmpeg_exe()
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    stem = out / f"no2_{cell.grid_id}_{year}"

    poster = _header(12, *header)
    width = (0.92 - 5 * 0.015) / 6
    for i, date in enumerate(times):
        x, top = 0.04 + (i % 6) * (width + 0.015), 0.792 - (i // 6) * 0.248
        _text(poster, x, top + 0.023, date.strftime("%d %b"), 13, bold=True)
        _text(poster, x + width, top + 0.023, f"{coverage[i]:.1f}% valid", 10, MUTED, align="right")
        _map(poster, x, top, width, values[i], scale[0])
    _text(poster, 0.04, 0.31, f"Mean over valid grid cells   ·   {UNIT}", 16, bold=True)
    _line(poster, [0.084, 0.094, 0.876, 0.176], times, means)
    poster.savefig(stem.with_suffix(".png"), dpi=144)

    movie = _header(9, *header)
    raster = _map(movie, 0.04, 0.775, 0.39, values[0], scale[0])
    date_text = _text(movie, 0.48, 0.715, "", 25, bold=True)
    detail = _text(movie, 0.48, 0.65, "", 13, MUTED)
    _text(movie, 0.48, 0.555, f"Mean over valid grid cells   ·   {UNIT}", 15, bold=True)
    number = _text(movie, 0.96, 0.555, "", 22, ACCENT, True, "right")
    ax = _line(movie, [0.525, 0.147, 0.435, 0.36], times, means, compact=True)
    guide = ax.axvline(times[0], color=ACCENT, alpha=0.6, linewidth=1.5)
    (marker,) = ax.plot(
        [], [], "o", markersize=15, color=ACCENT, markeredgecolor=PAPER, markeredgewidth=2
    )
    frames, palette = [], _palette()
    with ExitStack() as stack:
        if mp4:
            stack.enter_context(mpl.rc_context({"animation.ffmpeg_path": ffmpeg}))
            writer = FFMpegWriter(fps=1, codec="h264", extra_args=["-pix_fmt", "yuv420p", "-crf", "17"])
            stack.enter_context(writer.saving(movie, stem.with_suffix(".mp4"), dpi=100))
        for i, date in enumerate(times):
            raster.set_data(values[i])
            date_text.set_text(date.strftime("%d %B %Y"))
            detail.set_text(f"Scene start {date:%H:%M} UTC    ·    {coverage[i]:.1f}% valid cells")
            number.set_text(f"{means[i]:.1f}" if counts[i] else "—")
            guide.set_xdata([date, date])
            marker.set_data([date], [means[i]])
            movie.canvas.draw()
            rgb = Image.fromarray(np.asarray(movie.canvas.buffer_rgba())[:, :, :3])
            frames.append(rgb.quantize(palette=palette, dither=Image.Dither.NONE))
            if mp4:
                writer.grab_frame()
    frames[0].save(
        stem.with_suffix(".gif"),
        save_all=True,
        append_images=frames[1:],
        optimize=False,
        loop=0,
        duration=1000,
    )
    print(f"Wrote {stem}.png and .gif" + (" and .mp4" if mp4 else ""))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--grid", required=True)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True, help="New output directory")
    parser.add_argument("--mp4", action="store_true", help="Also write H.264 with imageio-ffmpeg")
    render(**vars(parser.parse_args()))
