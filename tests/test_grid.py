import numpy as np
import pytest

from s5p_grits.grid import build_grid_catalog, parent_coordinates, parse_grid_id


def test_positive_grid_maps_into_parent():
    cell = parse_grid_id("N30_E114")
    assert cell.parent_grid_id == "N30_E110_5D"
    assert cell.x_slice == slice(400, 500)
    assert cell.y_slice == slice(400, 500)


def test_negative_grid_uses_floor_parent():
    cell = parse_grid_id("S01_W001")
    assert cell.parent_grid_id == "S05_W005_5D"
    assert cell.x_slice == slice(400, 500)
    assert cell.y_slice == slice(0, 100)


def test_parent_coordinates_are_pixel_centers():
    x, y = parent_coordinates(-180, 85)
    np.testing.assert_allclose(x[[0, -1]], [-179.995, -175.005])
    np.testing.assert_allclose(y[[0, -1]], [89.995, 85.005])


def test_grid_build_protects_existing_output(tmp_path):
    existing = tmp_path / "grid.parquet"
    existing.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        build_grid_catalog(existing)
    assert existing.read_bytes() == b"existing"
