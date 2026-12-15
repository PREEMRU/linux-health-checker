import json
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from linux_health_checker import cli, history
from linux_health_checker.history import DAY_US, MIB, History, HistoryLimits

LIMIT_COMBINATIONS = [
    {"retention_days": 1},
    {"max_runs": 2},
    {"max_size_mib": 1},
    {"retention_days": 1, "max_runs": 2},
    {"retention_days": 1, "max_size_mib": 1},
    {"max_runs": 2, "max_size_mib": 1},
    {"retention_days": 1, "max_runs": 2, "max_size_mib": 1},
]
NOW = 2 * DAY_US


def read_runs(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(
            "SELECT id, finished_at_us, overall, report_json FROM runs ORDER BY finished_at_us, id"
        ).fetchall()


def report(name, size=0, status="OK"):
    return {"overall": status, "name": name, "payload": "x" * size}


@pytest.mark.parametrize("limits", LIMIT_COMBINATIONS)
def test_explicit_config_uses_only_requested_limits(tmp_path, limits):
    config = tmp_path / "test.toml"
    options = "\n".join(f"{key} = {value}" for key, value in limits.items())
    config.write_text(f"[history]\nenabled = true\n{options}\n")
    assert cli.load_config(config)["history"] == HistoryLimits(**limits)


@pytest.mark.parametrize(("config_text", "expected"), [
    ("", None), ("[history]", None),
    ("[history]\nenabled = false\nmax_runs = 12", None),
    ("[history]\nenabled = true", HistoryLimits(retention_days=30)),
    (
        ("[history]\nenabled = true\nretention_days = 36500\nmax_runs = 9223372036854775807\n"
         "max_size_mib = 8796093022207"),
        HistoryLimits(36500, 9223372036854775807, 8796093022207),
    ),
])
def test_config_defaults_and_bounds(tmp_path, config_text, expected):
    config = tmp_path / "test.toml"
    config.write_text(config_text)
    assert cli.load_config(config)["history"] == expected


@pytest.mark.parametrize("contents", [
    "history = []", "[history]\nenabled = 1", "[history]\nenabled = \"true\"",
    "[history]\nenabled = false\nmax_runs = 0", "[history]\nretention_days = -1",
    "[history]\nmax_runs = 1.5", "[history]\nmax_size_mib = true", "[history]\nmax_size_mib = 0",
    "[history]\nretention_days = 36501", "[history]\nmax_runs = 9223372036854775808",
    "[history]\nmax_size_mib = 8796093022208", "[history]\nunknown = 1",
])
def test_invalid_config_exits_before_opening_database(tmp_path, monkeypatch, contents):
    config = tmp_path / "test.toml"
    config.write_text(contents)
    monkeypatch.setenv("LINUX_HEALTH_CHECKER_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["lhc", "watch", "--config", str(config)])
    with pytest.raises(SystemExit) as exc:
        cli.cli()
    assert exc.value.code == 4
    assert not (tmp_path / "history.db").exists()


@pytest.mark.parametrize("limits", LIMIT_COMBINATIONS)
def test_retention_uses_each_limit(tmp_path, monkeypatch, limits):
    monkeypatch.setattr(history.time, "time_ns", lambda: NOW * 1_000)
    store = History(tmp_path / "history.db", HistoryLimits(**limits))
    fixtures = [
        (NOW - DAY_US - 1, "expired", 110_000),
        (NOW - DAY_US, "boundary", 110_000),
        (NOW - DAY_US + 1, "one", 110_000),
        (NOW - DAY_US + 1, "two", 550_000),
        (NOW, "latest", 550_000),
    ]
    for timestamp, name, size in fixtures:
        assert store.record(report(name, size), timestamp) is None
    names = [json.loads(row[3])["name"] for row in read_runs(store.path)]
    if "max_size_mib" in limits:
        assert store.path.stat().st_size <= MIB
        assert names == ["latest"]
    elif "max_runs" in limits:
        assert names == ["two", "latest"]
    else:
        assert names == ["boundary", "one", "two", "latest"]


def test_reducing_age_limit_and_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(history.time, "time_ns", lambda: NOW * 1_000)
    path = tmp_path / "history.db"
    previous = History(path, HistoryLimits(retention_days=7))
    previous.record(report("older"), NOW - 2 * DAY_US)
    previous.record(report("boundary"), NOW - DAY_US)
    restarted = History(path, HistoryLimits(retention_days=1))
    restarted.record(report("new"), NOW)
    assert [json.loads(row[3])["name"] for row in read_runs(path)] == ["boundary", "new"]


def test_max_runs_one_retains_newest_id_when_timestamps_match(tmp_path):
    store = History(tmp_path / "history.db", HistoryLimits(max_runs=1))
    for name in ("first", "second", "third"):
        store.record(report(name), NOW)
    [(run_id, timestamp, status, payload)] = read_runs(store.path)
    assert (run_id, timestamp, status, json.loads(payload)["name"]) == (3, NOW, "OK", "third")


@pytest.mark.parametrize("limits", [HistoryLimits(retention_days=1), HistoryLimits(max_runs=1)])
def test_pruning_budget_applies_across_transactions_and_catches_up(tmp_path, monkeypatch, limits):
    monkeypatch.setattr(history.time, "time_ns", lambda: NOW * 1_000)
    path = tmp_path / "history.db"
    unlimited = History(path, HistoryLimits())
    unlimited.record(report("seed"), 1)
    count = history.BATCH_BUDGET * history.BATCH_SIZE + 12
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany("INSERT INTO runs (finished_at_us, overall, report_json) VALUES (1, 'OK', '{}')",
                       [()] * count)
    limited = History(path, limits)
    limited.record(report("after gap"), NOW)
    assert len(read_runs(path)) == 14
    limited.record(report("next run"), NOW)
    remaining = [json.loads(row[3])["name"] for row in read_runs(path)]
    assert remaining == (["next run"] if limits.max_runs else ["after gap", "next run"])


def test_file_shrinks_and_keeps_oversized_newest_run(tmp_path, monkeypatch):
    monkeypatch.setattr(history.time, "time_ns", lambda: NOW * 1_000)
    path = tmp_path / "history.db"
    initial = History(path, HistoryLimits())
    for i in range(4):
        initial.record(report(str(i), 400_000), NOW - DAY_US)
    before = path.stat().st_size
    assert before > MIB

    limited = History(path, HistoryLimits(max_size_mib=1))
    assert limited.record(report("small", 300_000), NOW) is None
    assert path.stat().st_size <= MIB < before
    assert len(read_runs(path)) == 2

    assert limited.record(report("huge", 2 * MIB), NOW) is not None
    assert path.stat().st_size > MIB
    assert [json.loads(row[3])["name"] for row in read_runs(path)] == ["huge"]
    expired = History(path, HistoryLimits(retention_days=1, max_size_mib=1))
    monkeypatch.setattr(history.time, "time_ns", lambda: (NOW + DAY_US + 1) * 1_000)
    assert expired.record(report("after expiry"), NOW + DAY_US + 1) is None
    assert path.stat().st_size <= MIB
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("PRAGMA auto_vacuum").fetchone() == (1,)
        assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        page_count = db.execute("PRAGMA page_count").fetchone()[0]
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        assert page_count * page_size == path.stat().st_size


def test_two_writers_share_cold_database_and_retain_latest(tmp_path):
    path = tmp_path / "history.db"

    def write_range(start):
        store = History(path, HistoryLimits(max_runs=5))
        for index in range(start, start + 20):
            store.record(report(str(index)), index)

    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(write_range, (1, 21)))
    assert [row[1] for row in read_runs(path)] == [36, 37, 38, 39, 40]


def test_busy_database_retries_on_next_run(tmp_path, monkeypatch):
    store = History(tmp_path / "history.db", HistoryLimits(max_runs=5))
    store.record(report("before"), NOW)
    monkeypatch.setattr(history, "LOCK_TIMEOUT", 0.05)
    with closing(sqlite3.connect(store.path)) as writer, writer:
        writer.execute("BEGIN IMMEDIATE")
        start = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            store.record(report("busy"), NOW)
        assert time.monotonic() - start < 1
    store.record(report("after"), NOW)
    assert [json.loads(row[3])["name"] for row in read_runs(store.path)] == ["before", "after"]


def test_failed_prune_rolls_back_but_keeps_committed_insert(tmp_path):
    store = History(tmp_path / "history.db", HistoryLimits(max_runs=1))
    store.record(report("before"), NOW)
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute(
            """CREATE TRIGGER stop_delete BEFORE DELETE ON runs
            BEGIN SELECT RAISE(FAIL, 'test prune failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="test prune failure"):
        store.record(report("after"), NOW)
    assert [json.loads(row[3])["name"] for row in read_runs(store.path)] == ["before", "after"]


def test_sqlite_full_leaves_existing_runs_and_skips_prune(tmp_path, monkeypatch):
    store = History(tmp_path / "history.db", HistoryLimits(max_runs=1))
    store.record(report("before"), NOW)
    connect = sqlite3.connect

    def full_connection(*args, **kwargs):
        db = connect(*args, **kwargs)
        page_count = db.execute("PRAGMA page_count").fetchone()[0]
        db.execute(f"PRAGMA max_page_count = {page_count}")
        return db

    with monkeypatch.context() as patched:
        patched.setattr(sqlite3, "connect", full_connection)
        with pytest.raises(sqlite3.OperationalError) as exc:
            store.record(report("full", MIB), NOW)
        assert exc.value.sqlite_errorcode == sqlite3.SQLITE_FULL
    assert [json.loads(row[3])["name"] for row in read_runs(store.path)] == ["before"]


def test_unknown_version_is_preserved(tmp_path):
    path = tmp_path / "history.db"
    store = History(path, HistoryLimits(max_runs=1))
    store.record(report("before"), NOW)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA user_version = 99")
    contents_before = path.read_bytes()
    with pytest.raises(sqlite3.DatabaseError, match="unsupported history schema version 99"):
        store.record(report("after"), NOW)
    assert path.read_bytes() == contents_before


def test_run_once_attempts_both_stores_and_keeps_exit_codes(tmp_path, monkeypatch, capsys):
    path = tmp_path / "history.db"
    store = History(path, HistoryLimits(max_runs=5))
    state = tmp_path / "status.json"
    statuses = {"cpu": "CRITICAL", "ram": "OK", "disk": "OK"}
    data = {"overall": "CRITICAL", "details": "проверка"}
    monkeypatch.setattr(cli, "collect_report", lambda *args, **kwargs: (data, statuses, 2))

    state.write_text("invalid json")
    assert cli.run_once(output_format="json", state_file=state, history=store) == 4
    capture = capsys.readouterr()
    assert json.loads(capture.out) == data
    assert "Could not update state" in capture.err
    assert json.loads(read_runs(path)[0][3]) == data

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA user_version = 99")
    state.write_text(json.dumps({**statuses, "cpu": "OK"}))
    assert cli.run_once(output_format="json", state_file=state, history=store) == 2
    capture = capsys.readouterr()
    assert capture.err.splitlines()[0] == (
        '{"event": "status_change", "check": "cpu", "previous": "OK", "current": "CRITICAL"}'
    )
    assert "unsupported history schema version 99" in capture.err
    assert json.loads(state.read_text()) == statuses


def test_disabled_and_diagnostic_modes_leave_database_alone(tmp_path, monkeypatch, capsys):
    config = tmp_path / "test.toml"
    path = tmp_path / "history.db"
    monkeypatch.setenv("LINUX_HEALTH_CHECKER_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "collect_report", lambda *args, **kwargs: (report("test"), {}, 0))
    monkeypatch.setattr(cli, "diagnose_resource", lambda args: 0)
    config.write_text("[history]\nenabled = true\nmax_runs = 1")
    monkeypatch.setattr(sys, "argv", ["lhc", "--config", str(config), "--diagnose-disk"])
    assert cli.cli() == 0
    assert not path.exists()
    monkeypatch.setattr(sys, "argv", ["lhc", "--config", str(config), "--format", "json"])
    with pytest.raises(SystemExit) as exc:
        cli.cli()
    assert exc.value.code == 0
    assert json.loads(capsys.readouterr().out)["overall"] == "OK"
    contents = path.read_bytes()
    config.write_text("[history]\nenabled = false\nmax_runs = 1")
    with pytest.raises(SystemExit):
        cli.cli()
    assert path.read_bytes() == contents
