from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import zarr

from s5p_grits import cli, resources
from s5p_grits.catalog import resolve_store_path
from s5p_grits.gee import GeeObservation
from s5p_grits.grid import parse_grid_id
from s5p_grits.products import product_spec
from s5p_grits.store import OrbitStore, preflight_store_path, validate_observations


def test_windows_zarr_temp_boundary(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(resources, "WINDOWS_MAX_PATH", 260)
    # Zarr replaces .json with a UUID and .partial. A non-BMP character takes two units.
    tail = Path("observation_time_ms") / ("zarr." + "0" * 32 + ".partial")
    room = 259 - len(str(tmp_path / tail).encode("utf-16-le")) // 2 - 1
    preflight_store_path(Path("x" * room))
    long = Path("x" * (room - 1) + "\U00020000")
    with pytest.raises(ValueError, match="260"):
        OrbitStore(long, product_spec("no2"), parse_grid_id("N39_E116"))
    assert not long.exists()
    monkeypatch.setattr(resources, "WINDOWS_MAX_PATH", None)
    preflight_store_path(long)


def test_sparse_window_round_trip(tmp_path: Path):
    cell = parse_grid_id("N30_E114")
    spec = product_spec("aer_ai")
    path = tmp_path / "aer_ai.zarr"
    store = OrbitStore(path, spec, cell)
    values = np.arange(len(spec.bands) * 100 * 100, dtype=np.float32).reshape(len(spec.bands), 100, 100)
    valid = np.ones(values.shape, dtype=bool)
    valid[:, :5] = False
    values[~valid] = np.nan
    index = store.write("observation-1", cell, values, valid, 1000, 2)
    store.validate_window(index, cell, values, valid)

    group = zarr.open_group(path, mode="r")
    assert group.attrs["processing_mode"] == "nrti"
    assert group["data"].shape == (1, len(spec.bands), 500, 500)
    assert group["valid_mask"].shape == (1, len(spec.bands), 500, 500)
    assert group["observation_time_ms"].shape == (1,)
    assert group["orbit"].shape == (1,)
    assert int(group["valid_mask"][0].sum()) == int(valid.sum())
    assert group["observation_time_ms"][index] == 1000
    assert group["orbit"][index] == 2
    assert group["observation_time_ms"].attrs["units"].startswith("milliseconds since 1970")
    assert group["valid_mask"].attrs["flag_values"] == [0, 1]
    assert group.attrs["band_units"] == list(spec.units)
    assert group.attrs["schema_version"] == "s5p-grits-orbit-v1"
    assert group["longitude"][cell.x_slice][0] == pytest.approx(114.005)
    assert group["latitude"][cell.y_slice][0] == pytest.approx(30.995)
    with pytest.raises(ValueError, match="conflicts"):
        store.write("observation-1", cell, values, valid, 1000, 3)
    with pytest.raises(ValueError, match="outside"):
        store.write("observation-1", parse_grid_id("N30_E115"), values, valid, 1000, 2)
    assert group["orbit"][index] == 2


def test_pilot_modes_and_batch_catalog_validation(tmp_path, monkeypatch):
    # Substitute the network boundary only. The CLI, Parquet and Zarr I/O are real.
    observation = GeeObservation("synthetic", 1735689600000, 123, "example", "1", "2", 39, 40, 116, 117)
    values = np.zeros((3, 100, 100), dtype=np.float32)
    values[:, 0] = np.nan
    monkeypatch.setattr(cli, "initialize_ee", lambda _: (None, None))
    monkeypatch.setattr(cli, "list_observations", lambda *args: ([observation], None))
    monkeypatch.setattr(cli, "read_observation", lambda *args: (values, np.isfinite(values)))
    archive = tmp_path / "archive"
    for mode in ("offl", "nrti", "offl"):
        assert (
            cli.main(
                [
                    "gee-download",
                    "--product",
                    "no2",
                    "--processing",
                    mode,
                    "--grid",
                    "N39_E116",
                    "--start",
                    "2025-01-01",
                    "--end",
                    "2025-01-02",
                    "--output-root",
                    str(archive),
                    "--state-root",
                    str(tmp_path),
                ]
            )
            == 0
        )
    path = tmp_path / "catalog.parquet"
    frame = pd.read_parquet(path)
    assert len(frame) == 2 and frame.zarr_path.nunique() == 2
    assert cli.main(["validate", "--catalog", str(path)]) == 0
    for row in frame.itertuples():
        group = zarr.open_group(row.zarr_path, mode="r")
        assert group["orbit"][row.observation_index] == observation.orbit
        assert group["observation_time_ms"][row.observation_index] == observation.time_start_ms
        assert group.attrs["band_valid_ranges"][0] == [None, None]

    batch = archive / "catalog" / "example.parquet"
    batch.parent.mkdir()
    frame["zarr_path"] = [Path(value).relative_to(archive).as_posix() for value in frame.zarr_path]
    frame.to_parquet(batch, index=False)
    assert cli.main(["validate", "--catalog", str(batch)]) == 0
    for key, wrong in (
        ("observation_index", -1),
        ("observation_index", 0.5),
        ("system_index", "other"),
        ("time_start_ms", 1),
        ("orbit", 9),
        ("grid_id", "N39_E122"),
        ("valid_pixels", 0),
        ("collection_id", "other"),
        ("product_key", "so2"),
        ("processing_mode", "bad"),
    ):
        frame.assign(**{key: wrong}).to_parquet(batch, index=False)
        assert cli.main(["validate", "--catalog", str(batch)]) == 1


def test_relative_paths_stay_below_archive_root(tmp_path):
    catalog = tmp_path / "catalog" / "demo.parquet"
    with pytest.raises(ValueError, match="zarr_path"):
        resolve_store_path(pd.Series({"zarr_path": None}), catalog)
    row = pd.Series({"zarr_path": "zarr/test.zarr"})
    assert resolve_store_path(row, catalog) == tmp_path / "zarr/test.zarr"
    row["zarr_path"] = "../outside.zarr"
    with pytest.raises(ValueError, match="escapes"):
        resolve_store_path(row, catalog)
    row["zarr_path"] = str(tmp_path / "outside.zarr")
    with pytest.raises(ValueError, match="escapes"):
        resolve_store_path(row, catalog, tmp_path / "archive")


def test_legacy_pilot_uses_catalog_time_without_mutating_store(tmp_path):
    cell = parse_grid_id("S01_W001")
    spec = product_spec("aer_ai")
    path = tmp_path / "legacy.zarr"
    group = zarr.open_group(path, mode="w", zarr_format=3)
    for key, dtype in (("data", "float32"), ("valid_mask", "uint8")):
        group.create_array(key, shape=(1, len(spec.bands), 500, 500), dtype=dtype)
    group.attrs.update(
        {
            "product_key": spec.key,
            "collection_id": spec.collection_id,
            "bands": list(spec.bands),
            "observation_ids": ["legacy"],
            "parent_grid_id": cell.parent_grid_id,
            "parent_west": -5,
            "parent_south": -5,
            "grid_version": "s5p-latlon-1deg-v1",
            "pixel_size_degree": 0.01,
            "crs": "EPSG:4326",
        }
    )
    rows = pd.DataFrame(
        [
            {
                "product_key": spec.key,
                "collection_id": spec.collection_id,
                "parent_grid_id": cell.parent_grid_id,
                "grid_id": cell.grid_id,
                "system_index": "legacy",
                "observation_index": 0,
                "time_start_ms": 1000,
                "orbit": 2,
            }
        ]
    )
    readonly = zarr.open_group(path, mode="r")
    with pytest.warns(UserWarning, match="catalog only"):
        validate_observations(readonly, rows)
    with pytest.raises(ValueError, match="processing_mode"):
        validate_observations(readonly, rows, allow_legacy_pilot=False)
    assert set(readonly.array_keys()) == {"data", "valid_mask"}
    assert "processing_mode" not in readonly.attrs
    group.create_array("valid_mask", shape=(1, 500, 500), dtype="uint8", overwrite=True)
    with pytest.raises(ValueError, match="per-band mask"):
        validate_observations(readonly, rows)
    with pytest.warns(UserWarning, match="primary band"):
        validate_observations(readonly, rows, primary_only=True)
