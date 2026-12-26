"""Offline replay of plan confirmation, durable task state and catalog recovery."""

import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from s5p_grits import cli, production, resources
from s5p_grits.inventory import build_manifest
from s5p_grits.ledger import TaskLedger
from s5p_grits.products import product_spec


def _plan(tmp_path, products=("no2",)):
    inventory = pd.DataFrame(
        [
            {
                "product_key": key,
                "system_index": "synthetic",
                "collection_id": product_spec(key, "offl").collection_id,
                "time_start_ms": 1735689600000,
                "orbit": 123,
            }
            for key in products
        ]
    )
    coverage = inventory[["product_key", "system_index"]].assign(grid_id="N39_E116")
    manifest, plan = build_manifest(
        inventory,
        coverage[["grid_id"]],
        "offl",
        "2025-01-01",
        "2025-01-02",
        "synthetic",
        coverage=coverage,
    )
    path = tmp_path / "manifest.parquet"
    manifest.to_parquet(path, index=False)
    plan["manifest_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    return {
        "ee": SimpleNamespace(data=SimpleNamespace(setDeadline=lambda _: None)),
        "plan_dir": tmp_path,
        "confirm_plan_id": plan["plan_id"],
        "output_root": tmp_path / "archive",
        "state_root": tmp_path / "state",
        "readers": 1,
        "minimum_free_gib": 0,
    }


@pytest.mark.parametrize("empty", [False, True])
def test_resume_after_telemetry_failure(tmp_path, monkeypatch, empty):
    args = _plan(tmp_path)
    values = np.full((3, 100, 100), np.nan if empty else 0, dtype=np.float32)
    with monkeypatch.context() as patch:
        patch.setattr(production, "read_asset", lambda *args: (values, np.isfinite(values)))

        def interrupt_log(path, payload):
            if payload["event"] in {"task_committed", "task_skipped_empty"}:
                raise OSError("interrupted log")

        patch.setattr(production, "_append_telemetry", interrupt_log)
        with pytest.raises(OSError, match="interrupted log"):
            production.run_plan(**args)

    plan_id = args["confirm_plan_id"]
    with TaskLedger(args["state_root"] / plan_id / "ledger.sqlite", plan_id) as ledger:
        assert ledger.summary() == {("skipped_empty" if empty else "committed"): 1}
        with pytest.raises(ValueError, match="checksum"):
            ledger.bind_archive(args["output_root"], "different-checksum")
    with pytest.raises(ValueError, match="output root"):
        production.run_plan(**{**args, "output_root": tmp_path / "different-root"})

    # No network substitute on resume. Already durable tasks must never be fetched.
    result = production.run_plan(**args)
    assert result["status"] == "ok" and result["completed_this_run"] == 0
    catalog = pd.read_parquet(result["catalog"])
    assert {"task_id", "product_key", "valid_pixels", "zarr_path"} <= set(catalog)
    assert catalog.empty == empty
    if not empty:
        assert catalog.valid_pixels.tolist() == [10000]
        store = args["output_root"] / catalog.zarr_path.iloc[0]
        store.rename(store.with_name("relocated.zarr"))
        with pytest.raises(ValueError, match="Missing or misplaced"):
            production.run_plan(**args)


def test_plan_rejects_replaced_manifest_before_creating_ledger(tmp_path):
    args = _plan(tmp_path)
    (tmp_path / "manifest.parquet").write_bytes(b"replaced")
    with pytest.raises(ValueError, match="checksum"):
        production.run_plan(**args)
    assert not args["state_root"].exists()


@pytest.mark.parametrize("option", ["--output-root", "--state-root"])
def test_windows_path_before_download(tmp_path, monkeypatch, option):
    args = _plan(tmp_path)
    monkeypatch.setattr(production, "initialize_ee", lambda _: pytest.fail("unexpected login"))
    # Fit the store directory or ledger itself, but not its temporary files.
    root = args["output_root"] if option == "--output-root" else args["state_root"]
    available = 130 if option == "--output-root" else 40
    monkeypatch.setattr(resources, "WINDOWS_MAX_PATH", len(str(root).encode("utf-16-le")) // 2 + available)
    with pytest.raises(ValueError, match=option):
        cli.main([
            "download", "--plan-dir", str(tmp_path), "--confirm-plan-id", args["confirm_plan_id"],
            "--output-root", str(args["output_root"]), "--state-root", str(args["state_root"]),
        ])
    assert not args["output_root"].exists() and not args["state_root"].exists()


def test_download_preflight_respects_task_selection(tmp_path, monkeypatch):
    args = _plan(tmp_path, ("no2", "aer_ai"))
    manifest = pd.read_parquet(tmp_path / "manifest.parquet")
    no2 = manifest[manifest.product_key == "no2"].iloc[0]
    # Only the shorter product fits this output root.
    store = production._store_path(args["output_root"], no2)
    temp = store / "observation_time_ms" / ("zarr." + "0" * 32 + ".partial")
    monkeypatch.setattr(resources, "WINDOWS_MAX_PATH", len(str(temp).encode("utf-16-le")) // 2 + 1)
    with pytest.raises(ValueError, match="--output-root"):
        production.run_plan(**args)
    assert not args["state_root"].exists()
    client = args.pop("ee")
    projects = []

    def connect(project):
        projects.append(project)
        return client, project

    monkeypatch.setattr(production, "initialize_ee", connect)
    values = np.ones((3, 100, 100), dtype=np.float32)
    monkeypatch.setattr(production, "read_asset", lambda *args: (values, np.isfinite(values)))
    result = production.run_plan(ee=None, project="synthetic", only_task_ids=[no2.task_id], **args)
    assert projects == ["synthetic"] and result["completed_this_run"] == 1
