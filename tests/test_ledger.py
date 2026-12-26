from pathlib import Path

import pytest

from s5p_grits.ledger import TaskLedger


def test_ledger_resume_and_result(tmp_path: Path):
    path = tmp_path / "ledger.sqlite"
    with TaskLedger(path, "plan-a") as ledger:
        ledger.register(["a", "b"])
        ledger.start("a")
        ledger.mark_writing("a")
        ledger.commit_result("a", "zarr/a", 0, [10, 9], 1.5)
        assert ledger.pending_ids() == {"b"}
        assert ledger.summary() == {"committed": 1, "planned": 1}
    with TaskLedger(path, "plan-a") as ledger:
        ledger.register(["a", "b"])
        assert ledger.pending_ids() == {"b"}


def test_ledger_rejects_different_plan(tmp_path: Path):
    path = tmp_path / "ledger.sqlite"
    with TaskLedger(path, "plan-a"):
        pass
    try:
        TaskLedger(path, "plan-b")
    except ValueError as error:
        assert "differs" in str(error)
    else:
        raise AssertionError("Expected plan mismatch")


def test_ledger_recovers_interrupted_and_permission_write(tmp_path: Path):
    path = tmp_path / "ledger.sqlite"
    with TaskLedger(path, "plan") as ledger:
        ledger.register(["fetch", "permission", "terminal"])
        ledger.start("fetch")
        ledger.fail("permission", PermissionError("locked"), retryable=False)
        ledger.fail("terminal", ValueError("bad data"), retryable=False)
        assert ledger.recover_interrupted_and_transient_writes() == 2
        assert ledger.pending_ids() == {"fetch", "permission"}
        assert ledger.summary()["failed_terminal"] == 1


def test_unbound_historical_ledger_cannot_be_reassigned(tmp_path):
    with TaskLedger(tmp_path / "legacy.sqlite", "historical") as ledger:
        ledger.register(["a"])
        ledger.commit_result("a", "zarr/a", 0, [1], 0.1)
        with pytest.raises(ValueError, match="Legacy ledger"):
            ledger.bind_archive(tmp_path / "archive", "first")
        assert ledger.summary() == {"committed": 1}
        assert dict(ledger.connection.execute("SELECT * FROM metadata")) == {"plan_id": "historical"}
