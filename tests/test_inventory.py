import pandas as pd

from s5p_grits.inventory import (
    CoverageCheckpoint,
    _coverage_signature,
    _month_windows,
    build_manifest,
    pair_manifest,
)


def test_month_windows_preserve_requested_boundaries():
    windows = _month_windows("2025-01-15", "2025-03-02")
    assert [(str(a.date()), str(b.date())) for a, b in windows] == [
        ("2025-01-15", "2025-02-01"),
        ("2025-02-01", "2025-03-01"),
        ("2025-03-01", "2025-03-02"),
    ]


def test_manifest_is_deterministic_and_spatially_filtered():
    inventory = pd.DataFrame(
        [
            {
                "product_key": "aer_ai",
                "processing_mode": "offl",
                "collection_id": "COPERNICUS/S5P/OFFL/L3_AER_AI",
                "system_index": "orbit-1",
                "time_start_ms": 1_735_689_600_000,
                "orbit": 1,
                "lat_min": 28.0,
                "lat_max": 29.0,
                "lon_min": -81.0,
                "lon_max": -80.0,
            }
        ]
    )
    aoi = pd.DataFrame({"grid_id": ["N28_W081", "N30_E114"]})
    coverage = pd.DataFrame(
        [{"product_key": "aer_ai", "system_index": "orbit-1", "grid_id": "N28_W081"}]
    )
    first, plan_a = build_manifest(
        inventory, aoi, "offl", "2025-01-01", "2025-01-02", "abc", coverage=coverage
    )
    second, plan_b = build_manifest(
        inventory, aoi, "offl", "2025-01-01", "2025-01-02", "abc", coverage=coverage
    )
    assert first["grid_id"].tolist() == ["N28_W081"]
    assert first["task_id"].tolist() == second["task_id"].tolist()
    assert plan_a["plan_id"] == plan_b["plan_id"]


def test_pair_manifest_preserves_unpaired_tasks():
    frame = pd.DataFrame(
        [
            {
                "grid_id": "N28_W081",
                "parent_grid_id": "N25_W085_5D",
                "year": 2025,
                "orbit": 1,
                "product_key": "aer_ai",
                "task_id": "a",
                "system_index": "a1",
                "time_start_ms": 1000,
            },
            {
                "grid_id": "N28_W081",
                "parent_grid_id": "N25_W085_5D",
                "year": 2025,
                "orbit": 1,
                "product_key": "cloud",
                "task_id": "c",
                "system_index": "c1",
                "time_start_ms": 1001,
            },
            {
                "grid_id": "N30_E114",
                "parent_grid_id": "N30_E110_5D",
                "year": 2025,
                "orbit": 2,
                "product_key": "aer_ai",
                "task_id": "b",
                "system_index": "a2",
                "time_start_ms": 2000,
            },
        ]
    )
    pairs = pair_manifest(frame)
    assert pairs["pair_status"].astype(str).tolist() == ["paired", "aer_ai_only"]
    assert pairs.loc[0, "time_delta_ms"] == 1


def test_coverage_checkpoint_commits_empty_and_nonempty_batches(tmp_path):
    path = tmp_path / "coverage.sqlite"
    with CoverageCheckpoint(path, "request-a") as checkpoint:
        checkpoint.commit("empty", "aer_ai", 0, 64, [])
        checkpoint.commit(
            "hit",
            "cloud",
            64,
            1,
            [
                {
                    "product_key": "cloud",
                    "system_index": "asset-1",
                    "grid_id": "N28_W081",
                }
            ],
        )
        assert checkpoint.completed("empty")
        assert checkpoint.completed("hit")
        assert checkpoint.frame().to_dict("records") == [
            {
                "product_key": "cloud",
                "system_index": "asset-1",
                "grid_id": "N28_W081",
            }
        ]
    with CoverageCheckpoint(path, "request-a") as checkpoint:
        assert checkpoint.completed("empty")


def test_coverage_checkpoint_rejects_stale_request(tmp_path):
    path = tmp_path / "coverage.sqlite"
    CoverageCheckpoint(path, "request-a").close()
    try:
        CoverageCheckpoint(path, "request-b")
    except ValueError as exc:
        assert "different inventory/AOI" in str(exc)
    else:
        raise AssertionError("stale checkpoint was accepted")


def test_coverage_signature_changes_with_assets_or_grids():
    frame = pd.DataFrame(
        {
            "product_key": ["aer_ai"],
            "collection_id": ["collection"],
            "system_index": ["asset-1"],
        }
    )
    first = _coverage_signature(frame, ["N28_W081"])
    assert first != _coverage_signature(frame, ["N29_W081"])
    changed = frame.copy()
    changed.loc[0, "system_index"] = "asset-2"
    assert first != _coverage_signature(changed, ["N28_W081"])
