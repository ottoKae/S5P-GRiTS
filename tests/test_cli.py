"""Exercise the public workflow with synthetic inputs and isolated local paths."""

import runpy
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import zarr

from s5p_grits import cli, resources


def test_windows_pilot_and_demo_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(resources, "WINDOWS_MAX_PATH", 260)
    deep = tmp_path / ("a" * 90) / ("b" * 96)
    state = tmp_path / "state"
    args = [
        "gee-download", "--product", "no2", "--grid", "N39_E116",
        "--start", "2024-01-01", "--end", "2024-01-02",
        "--output-root", str(deep), "--state-root", str(state),
    ]
    monkeypatch.setattr(cli, "initialize_ee", lambda _: pytest.fail("unexpected login"))
    with pytest.raises(ValueError, match="--output-root"):
        cli.main(args)
    assert not state.exists()
    demo = Path(__file__).resolve().parents[1] / "examples" / "offline.py"
    with pytest.raises(ValueError, match="--out"):
        runpy.run_path(str(demo))["build_demo"](deep)
    monkeypatch.setattr(cli, "initialize_ee", lambda _: (None, None))
    monkeypatch.setattr(cli, "list_observations", lambda *a: ([], None))
    assert cli.main([*args, "--dry-run"]) == 0
    assert (state / "last_plan.json").is_file() and not deep.parent.exists()


def test_offline_workflow(tmp_path, monkeypatch):
    def offline(*args):
        pytest.fail("The offline workflow requested credentials")

    monkeypatch.setattr(cli, "initialize_ee", offline)
    demo = Path(__file__).resolve().parents[1] / "examples" / "offline.py"
    catalog = runpy.run_path(str(demo))["build_demo"](tmp_path)
    validate = ["validate", "--catalog", str(catalog), "--all-bands"]
    assert cli.main(validate) == 0
    out = tmp_path / "series.csv"
    query = [
        "query",
        "--catalog",
        str(catalog),
        "--products",
        "co",
        "no2",
        "--point",
        "116.4",
        "39.9",
        "--size",
        "5",
        "--period",
        "month",
        "--out",
        str(out),
    ]
    assert cli.main(query) == 0
    result = pd.read_csv(out)
    assert result.groupby("product_key").size().to_dict() == {"no2": 12, "co": 12}
    assert result["synthetic"].all() and result["mean"].notna().all()
    with pytest.raises(FileExistsError):
        cli.main(query)
    # A damaged auxiliary channel must not pass a full validation.
    group = zarr.open_group(catalog.parent / "no2.zarr", mode="r+")
    group["valid_mask"][0, 1, 0, 100] = 2
    assert cli.main(validate) == 1


def test_empty_catalog_fails_validation(tmp_path):
    path = tmp_path / "empty.parquet"
    pd.DataFrame(columns=["grid_id"]).to_parquet(path, index=False)
    assert cli.main(["validate", "--catalog", str(path)]) == 1


def test_inventory_accepts_explicit_grids(tmp_path, monkeypatch):
    args = [
        "inventory",
        "--products",
        "no2",
        "--start",
        "2024-01-01",
        "--end",
        "2024-01-02",
        "--out",
        str(tmp_path),
        "--grid",
        "n39_e116",
    ]
    ee = SimpleNamespace(data=SimpleNamespace(setDeadline=lambda ms: None))
    monkeypatch.setattr(cli, "initialize_ee", lambda project: (ee, None))
    monkeypatch.setattr(cli, "create_gee_plan", lambda **kwargs: {"status": "ok"})
    with pytest.raises(ValueError, match="deadline"):
        cli.main([*args, "--deadline-seconds", "1"])
    assert cli.main(args) == 0
    assert pd.read_parquet(tmp_path / "selected_grids.parquet").grid_id.tolist() == ["N39_E116"]
    with pytest.raises(ValueError, match="grids changed"):
        cli.main([*args, "--grid", "N40_E116"])
    with pytest.raises(SystemExit):
        cli.main([*args, "--aoi", "unused.parquet"])
