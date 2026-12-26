"""SQLite task ledger used as the transactional source of download state."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

FINAL_STATES = {"committed", "skipped_empty", "failed_terminal"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


class TaskLedger:
    def __init__(self, path: Path, plan_id: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=30)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self._create_schema()
        stored = self.connection.execute(
            "SELECT value FROM metadata WHERE key='plan_id'"
        ).fetchone()
        if stored is None:
            self.connection.execute(
                "INSERT INTO metadata(key,value) VALUES('plan_id',?)", (plan_id,)
            )
            self.connection.commit()
        elif stored[0] != plan_id:
            raise ValueError(f"Ledger plan_id {stored[0]} differs from requested {plan_id}")

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS metadata(
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tasks(
                task_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                error_class TEXT,
                error_message TEXT
            );
            CREATE TABLE IF NOT EXISTS results(
                task_id TEXT PRIMARY KEY,
                zarr_path TEXT NOT NULL,
                observation_index INTEGER NOT NULL,
                valid_pixels INTEGER NOT NULL,
                valid_pixels_by_band TEXT NOT NULL,
                elapsed_seconds REAL NOT NULL,
                committed_at TEXT NOT NULL,
                FOREIGN KEY(task_id) REFERENCES tasks(task_id)
            );
            """
        )
        self.connection.commit()

    def bind_archive(self, output_root: Path, manifest_sha256: str) -> None:
        """Resume only the manifest and archive that produced this ledger."""
        root = Path(output_root).resolve()
        stored = dict(self.connection.execute("SELECT key,value FROM metadata"))
        if "output_root" not in stored and "manifest_sha256" not in stored:
            if self.connection.execute("SELECT 1 FROM tasks LIMIT 1").fetchone():
                raise ValueError(
                    "Legacy ledger has no archive binding. Preserve it and use new "
                    "--state-root and --output-root directories for a new run."
                )
            with self.connection:
                self.connection.executemany(
                    "INSERT INTO metadata(key,value) VALUES(?,?)",
                    [("output_root", str(root)), ("manifest_sha256", manifest_sha256)],
                )
            return
        if stored.get("manifest_sha256") != manifest_sha256:
            raise ValueError("Ledger manifest checksum differs from the requested manifest")
        if stored.get("output_root") != str(root):
            raise ValueError("Ledger output root differs from --output-root")
        for (relative,) in self.connection.execute("SELECT DISTINCT zarr_path FROM results"):
            path = (root / relative).resolve()
            if not path.is_relative_to(root) or not (path / "zarr.json").is_file():
                raise ValueError(f"Missing or misplaced committed Zarr store: {relative}")

    def register(self, task_ids: list[str]) -> None:
        stamp = _now()
        self.connection.executemany(
            "INSERT OR IGNORE INTO tasks(task_id,status,updated_at) VALUES(?,?,?)",
            [(task_id, "planned", stamp) for task_id in task_ids],
        )
        count = self.connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        if count != len(set(task_ids)):
            raise ValueError("Ledger task set differs from the current manifest")
        self.connection.commit()

    def recover_interrupted_and_transient_writes(self) -> int:
        """Requeue tasks interrupted during fetch/write and transient Windows file locks."""
        stamp = _now()
        cursor = self.connection.execute(
            """
            UPDATE tasks
            SET status='planned',updated_at=?,error_class=NULL,error_message=NULL
            WHERE status IN ('fetching','writing')
               OR (status='failed_terminal' AND error_class='PermissionError')
            """,
            (stamp,),
        )
        self.connection.commit()
        return int(cursor.rowcount)

    def pending_ids(self) -> set[str]:
        rows = self.connection.execute(
            "SELECT task_id FROM tasks WHERE status NOT IN ('committed','skipped_empty','failed_terminal')"
        )
        return {row[0] for row in rows}

    def start(self, task_id: str) -> None:
        self.connection.execute(
            "UPDATE tasks SET status='fetching',attempts=attempts+1,updated_at=?,"
            "error_class=NULL,error_message=NULL WHERE task_id=?",
            (_now(), task_id),
        )
        self.connection.commit()

    def mark_writing(self, task_id: str) -> None:
        self.connection.execute(
            "UPDATE tasks SET status='writing',updated_at=? WHERE task_id=?", (_now(), task_id)
        )
        self.connection.commit()

    def commit_result(
        self,
        task_id: str,
        zarr_path: str,
        observation_index: int,
        valid_pixels_by_band: list[int],
        elapsed_seconds: float,
    ) -> None:
        stamp = _now()
        with self.connection:
            self.connection.execute(
                "INSERT OR REPLACE INTO results VALUES(?,?,?,?,?,?,?)",
                (
                    task_id,
                    zarr_path,
                    observation_index,
                    int(valid_pixels_by_band[0]),
                    json.dumps(valid_pixels_by_band),
                    elapsed_seconds,
                    stamp,
                ),
            )
            self.connection.execute(
                "UPDATE tasks SET status='committed',updated_at=? WHERE task_id=?",
                (stamp, task_id),
            )

    def fail(self, task_id: str, error: Exception, retryable: bool) -> None:
        status = "failed_retryable" if retryable else "failed_terminal"
        self.connection.execute(
            "UPDATE tasks SET status=?,updated_at=?,error_class=?,error_message=? WHERE task_id=?",
            (status, _now(), type(error).__name__, str(error)[:2000], task_id),
        )
        self.connection.commit()

    def skip_empty(self, task_id: str) -> None:
        self.connection.execute(
            "UPDATE tasks SET status='skipped_empty',updated_at=?,error_class=NULL,error_message=NULL "
            "WHERE task_id=?",
            (_now(), task_id),
        )
        self.connection.commit()

    def summary(self) -> dict[str, int]:
        rows = self.connection.execute(
            "SELECT status,COUNT(*) FROM tasks GROUP BY status ORDER BY status"
        )
        return {status: count for status, count in rows}

    def results(self) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM results ORDER BY task_id", self.connection)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
