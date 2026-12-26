"""Deterministic 1-degree logical grids packed into 5-degree containers."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
from pyproj import Geod
from shapely.geometry import box

PIXEL_SIZE_DEGREES = 0.01
LOGICAL_DEGREES = 1
PARENT_DEGREES = 5
LOGICAL_PIXELS = 100
PARENT_PIXELS = 500
GRID_VERSION = "s5p-latlon-1deg-v1"
_GRID_RE = re.compile(r"^(?P<ns>[NS])(?P<lat>\d{2})_(?P<ew>[EW])(?P<lon>\d{3})$")


def _lat_token(south: int) -> str:
    return f"{'N' if south >= 0 else 'S'}{abs(south):02d}"


def _lon_token(west: int) -> str:
    return f"{'E' if west >= 0 else 'W'}{abs(west):03d}"


def grid_id(south: int, west: int) -> str:
    if not (-90 <= south < 90 and -180 <= west < 180):
        raise ValueError("Grid southwest corner is outside the global domain")
    return f"{_lat_token(south)}_{_lon_token(west)}"


def parent_id(south: int, west: int) -> str:
    parent_south = math.floor(south / PARENT_DEGREES) * PARENT_DEGREES
    parent_west = math.floor(west / PARENT_DEGREES) * PARENT_DEGREES
    return f"{_lat_token(parent_south)}_{_lon_token(parent_west)}_5D"


@dataclass(frozen=True)
class GridCell:
    grid_id: str
    parent_grid_id: str
    west: int
    south: int
    east: int
    north: int
    parent_west: int
    parent_south: int

    @property
    def parent_north(self) -> int:
        return self.parent_south + PARENT_DEGREES

    @property
    def width(self) -> int:
        """Number of 0.01-degree columns in one logical grid cell."""
        return LOGICAL_PIXELS

    @property
    def height(self) -> int:
        """Number of 0.01-degree rows in one logical grid cell."""
        return LOGICAL_PIXELS

    @property
    def x_slice(self) -> slice:
        start = (self.west - self.parent_west) * LOGICAL_PIXELS
        return slice(start, start + LOGICAL_PIXELS)

    @property
    def y_slice(self) -> slice:
        start = (self.parent_north - self.north) * LOGICAL_PIXELS
        return slice(start, start + LOGICAL_PIXELS)


def parse_grid_id(value: str) -> GridCell:
    match = _GRID_RE.fullmatch(value.strip().upper())
    if not match:
        raise ValueError(f"Invalid 1-degree grid ID: {value!r}")
    south = int(match.group("lat")) * (1 if match.group("ns") == "N" else -1)
    west = int(match.group("lon")) * (1 if match.group("ew") == "E" else -1)
    canonical = grid_id(south, west)
    if canonical != value.strip().upper():
        raise ValueError(f"Non-canonical grid ID {value!r}; expected {canonical}")
    parent_south = math.floor(south / PARENT_DEGREES) * PARENT_DEGREES
    parent_west = math.floor(west / PARENT_DEGREES) * PARENT_DEGREES
    return GridCell(
        grid_id=canonical,
        parent_grid_id=parent_id(south, west),
        west=west,
        south=south,
        east=west + 1,
        north=south + 1,
        parent_west=parent_west,
        parent_south=parent_south,
    )


def parent_coordinates(parent_west: int, parent_south: int) -> tuple[np.ndarray, np.ndarray]:
    """Return longitude (x) and latitude (y) at pixel centers in storage order."""
    offsets = (np.arange(PARENT_PIXELS) + 0.5) * PIXEL_SIZE_DEGREES
    return parent_west + offsets, parent_south + PARENT_DEGREES - offsets


def build_grid_catalog(output: Path) -> Path:
    if output.exists():
        raise FileExistsError(f"Choose a new grid catalog path: {output}")
    geod = Geod(ellps="WGS84")
    records: list[dict[str, object]] = []
    geometries = []
    for south in range(-90, 90):
        for west in range(-180, 180):
            geom = box(west, south, west + 1, south + 1)
            area_m2, _ = geod.geometry_area_perimeter(geom)
            records.append(
                {
                    "grid_id": grid_id(south, west),
                    "parent_grid_id": parent_id(south, west),
                    "west": west,
                    "south": south,
                    "east": west + 1,
                    "north": south + 1,
                    "crs": "EPSG:4326",
                    "pixel_size_degree": PIXEL_SIZE_DEGREES,
                    "width": LOGICAL_PIXELS,
                    "height": LOGICAL_PIXELS,
                    "approx_area_km2": abs(area_m2) / 1_000_000,
                    "grid_version": GRID_VERSION,
                }
            )
            geometries.append(geom)
    frame = gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as stream:
        frame.to_parquet(stream, index=False)
    return output
