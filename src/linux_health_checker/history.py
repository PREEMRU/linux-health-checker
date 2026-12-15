"""Store complete report runs and apply the configured retention limits."""

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

MIB = 1024 * 1024
DAY_US = 86_400 * 1_000_000
SQLITE_MAX_INTEGER = 2**63 - 1
SCHEMA_VERSION = 1
BATCH_SIZE = 500
BATCH_BUDGET = 8
LOCK_TIMEOUT = 1.0
LIMITS = {
    "retention_days": 36_500,
    "max_runs": SQLITE_MAX_INTEGER,
    "max_size_mib": SQLITE_MAX_INTEGER // MIB,
}


@dataclass(frozen=True)
class HistoryLimits:
    retention_days: int | None = None
    max_runs: int | None = None
    max_size_mib: int | None = None


def parse_history(settings: object) -> HistoryLimits | None:
    if not isinstance(settings, dict):
        raise TypeError("history must be a table")
    enabled = settings.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("history.enabled must be a boolean")
    limits = {}
    for key, value in settings.items():
        if key == "enabled":
            continue
        if key not in LIMITS:
            raise ValueError(f"unknown setting history.{key}")
        maximum = LIMITS[key]
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f"history.{key} must be an integer between 1 and {maximum}")
        limits[key] = value
    if enabled:
        return HistoryLimits(**(limits or {"retention_days": 30}))
    return None


@dataclass(frozen=True)
class History:
    path: Path
    limits: HistoryLimits

    def record(self, report: dict, finished_at_us: int) -> str | None:
        """Commit a complete run, then trim history. Return any retention warning."""
        report_json = json.dumps(report, ensure_ascii=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=LOCK_TIMEOUT, isolation_level=None)) as db:
            version = check_version(db)
            mode = db.execute("PRAGMA journal_mode").fetchone()[0]
            if mode != "delete" and db.execute("PRAGMA journal_mode = DELETE").fetchone()[0] != "delete":
                raise sqlite3.OperationalError("could not select DELETE journal mode")
            if version == 0:
                # SQLite needs this setting before the first schema transaction.
                db.execute("PRAGMA auto_vacuum = FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                if check_version(db) == 0:
                    initialize_schema(db)
                db.execute(
                    "INSERT INTO runs (finished_at_us, overall, report_json) VALUES (?, ?, ?)",
                    (finished_at_us, report["overall"], report_json),
                )
            return trim_history(db, self.limits)


def check_version(db: sqlite3.Connection) -> int:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, SCHEMA_VERSION):
        raise sqlite3.DatabaseError(f"unsupported history schema version {version}")
    return version


def initialize_schema(db: sqlite3.Connection) -> None:
    if db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
        raise sqlite3.DatabaseError("unrecognized history schema with user_version 0")
    if db.execute("PRAGMA auto_vacuum").fetchone()[0] != 1:
        raise sqlite3.DatabaseError("could not enable FULL auto-vacuum for a new history database")
    db.execute(
        """CREATE TABLE runs (
            id INTEGER PRIMARY KEY,
            finished_at_us INTEGER NOT NULL,
            overall TEXT NOT NULL,
            report_json TEXT NOT NULL
        )"""
    )
    db.execute("CREATE INDEX runs_finished_at ON runs (finished_at_us, id)")
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def delete_expired(db: sqlite3.Connection, cutoff: int) -> int:
    return db.execute(
        """DELETE FROM runs WHERE id IN (
            SELECT id FROM runs WHERE finished_at_us < ?
            ORDER BY finished_at_us, id LIMIT ?
        )""",
        (cutoff, BATCH_SIZE),
    ).rowcount


def delete_excess_runs(db: sqlite3.Connection, max_runs: int) -> int:
    boundary = db.execute(
        "SELECT finished_at_us, id FROM runs ORDER BY finished_at_us DESC, id DESC LIMIT 1 OFFSET ?",
        (max_runs,),
    ).fetchone()
    if boundary is None:
        return 0
    return db.execute(
        """DELETE FROM runs WHERE id IN (
            SELECT id FROM runs WHERE (finished_at_us, id) <= (?, ?)
            ORDER BY finished_at_us, id LIMIT ?
        )""",
        (*boundary, BATCH_SIZE),
    ).rowcount


def database_size(db: sqlite3.Connection) -> int:
    page_count = db.execute("PRAGMA page_count").fetchone()[0]
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    return page_count * page_size


def trim_history(db: sqlite3.Connection, limits: HistoryLimits) -> str | None:
    cutoff = None
    if limits.retention_days is not None:
        cutoff = time.time_ns() // 1_000 - limits.retention_days * DAY_US
    target_size = limits.max_size_mib * MIB if limits.max_size_mib is not None else None
    size_batch = 1
    warning = "history.db exceeds its size limit with at most one run left"
    for _ in range(BATCH_BUDGET):
        with db:
            db.execute("BEGIN IMMEDIATE")
            check_version(db)
            if cutoff is not None and delete_expired(db, cutoff):
                continue
            if limits.max_runs is not None and delete_excess_runs(db, limits.max_runs):
                continue
            if target_size is None:
                return None
            before = database_size(db)
            if before <= target_size:
                return None
            count = db.execute("SELECT count(*) FROM runs").fetchone()[0]
            if count <= 1:
                return warning
            removed = db.execute(
                "DELETE FROM runs WHERE id IN (SELECT id FROM runs ORDER BY finished_at_us, id LIMIT ?)",
                (min(size_batch, count - 1),),
            ).rowcount

        after = database_size(db)
        if after <= target_size:
            return None
        # The first deletion measures the actual reclaim. Small rows may share a page.
        reclaimed_per_run = (before - after) // removed
        bytes_per_run = reclaimed_per_run if reclaimed_per_run > 0 else max(1, before // count)
        remaining = after - target_size
        size_batch = min(BATCH_SIZE, (remaining + bytes_per_run - 1) // bytes_per_run)

    if (
        target_size is not None
        and database_size(db) > target_size
        and db.execute("SELECT count(*) FROM runs").fetchone()[0] <= 1
    ):
        return warning
    return None
