import os
import subprocess
import sys

import pytest

from deploy.update import stage_release, switch_link, update


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "installed"
    root.mkdir()
    source = tmp_path / "artifact"
    package = source / "src/linux_health_checker"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "metrics.py").write_text("LABEL = 'new'\n")
    (package / "config.toml").write_text("warning = 80\n")
    (package / "__main__.py").write_text("from linux_health_checker.cli import cli\nraise SystemExit(cli())\n")
    (package / "cli.py").write_text(
        "from pathlib import Path\n"
        "from linux_health_checker.metrics import LABEL\n"
        "def cli():\n"
        "    print(LABEL, Path(__file__).resolve().with_name('config.toml').read_text().strip())\n"
    )
    return source, root


def launch(root):
    return subprocess.check_output(
        [sys.executable, "-B", str(root / "health.py")], cwd=root.parent, text=True,
    ).strip()


def test_install_and_upgrade(release, monkeypatch):
    source, root = release
    cache = source / "src/linux_health_checker/__pycache__"
    cache.mkdir()
    (cache / "stale.pyc").write_bytes(b"cache")
    update(source, root, install=True)
    previous = (root / "current").resolve()
    assert launch(root) == "new warning = 80"
    assert os.readlink(root / "health.py") == "run-release.py"
    assert not (previous / "linux_health_checker/__pycache__").exists()

    (root / "config.toml").write_text("warning = 55\n")
    (source / "src/linux_health_checker/metrics.py").write_text("LABEL = 'latest'\n")
    monkeypatch.setattr("deploy.update.run_smoke_check", lambda _: True)
    update(source, root)
    assert launch(root) == "latest warning = 55"
    assert (previous / "linux_health_checker/metrics.py").read_text() == "LABEL = 'new'\n"


@pytest.mark.parametrize("outcomes, restored_message", [
    ([1, 0], "restored and verified"),
    ([1, 1], "its smoke check failed"),
    ([subprocess.TimeoutExpired("bash", 45), 0], "restored and verified"),
    ([OSError("cannot start"), 0], "restored and verified"),
])
def test_legacy_migration_and_rollback(release, monkeypatch, outcomes, restored_message):
    source, root = release
    (root / "health.py").write_text("print('old')\n")
    versions = []

    def smoke(command, *, cwd, timeout, check):
        assert command == ["bash", "deploy/smoke_check.sh"]
        assert cwd == source
        assert timeout == 45
        versions.append((root / "current").resolve())
        outcome = outcomes[len(versions) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return subprocess.CompletedProcess(command, outcome)

    monkeypatch.setattr(subprocess, "run", smoke)
    with pytest.raises(SystemExit, match=restored_message):
        update(source, root)

    monkeypatch.undo()
    candidate, previous = versions
    assert (candidate / "linux_health_checker/metrics.py").is_file()
    assert (root / "current").resolve() == previous
    assert launch(root) == "old"
    assert (root / "config.toml").read_text() == "warning = 80\n"


def test_failed_modular_upgrade_restores_previous_package(release, monkeypatch):
    source, root = release
    (source / "REVISION").write_text("a" * 40 + "\n")
    update(source, root, install=True)
    previous = (root / "current").resolve()
    (source / "REVISION").write_text("b" * 40 + "\n")
    (source / "src/linux_health_checker/metrics.py").write_text("LABEL = 'broken'\n")
    (root / "config.toml").write_text("warning = 42\n")

    outcomes = iter([("broken warning = 42", False), ("new warning = 42", True)])

    def smoke(_):
        expected, passed = next(outcomes)
        assert launch(root) == expected
        return passed

    monkeypatch.setattr("deploy.update.run_smoke_check", smoke)
    with pytest.raises(SystemExit, match="restored and verified"):
        update(source, root)
    assert (root / "current").resolve() == previous
    assert (root / "current/REVISION").read_text().strip() == "a" * 40


def test_revision_guard_keeps_current_release(release, monkeypatch):
    source, root = release
    revision = source / "REVISION"
    revision.write_text("a" * 40 + "\n")
    update(source, root, install=True)
    current = (root / "current").resolve()
    monkeypatch.setattr("deploy.update.run_smoke_check", lambda _: pytest.fail("unexpected smoke check"))

    update(source, root)
    assert list((root / "releases").iterdir()) == [current]

    revision.write_text("b" * 40 + "\n")
    with pytest.raises(SystemExit, match="active release changed"):
        update(source, root, expected_current=root / "releases/other")
    assert (root / "current").resolve() == current


def test_failed_restore_keeps_previous_release(release, monkeypatch):
    source, root = release
    update(source, root, install=True)
    previous = (root / "current").resolve()

    def fail_smoke(_):
        link = root / "current"
        link.unlink()
        link.mkdir()
        return False

    monkeypatch.setattr("deploy.update.run_smoke_check", fail_smoke)
    with pytest.raises(SystemExit, match="Rollback failed"):
        update(source, root)
    assert (previous / "linux_health_checker/metrics.py").is_file()


def test_reject_incomplete_artifact_before_migration(release):
    source, root = release
    entry = root / "health.py"
    entry.write_text("original")
    (source / "src/linux_health_checker/__init__.py").unlink()
    with pytest.raises(SystemExit, match="Incomplete release"):
        update(source, root)
    assert entry.read_text() == "original"
    assert not entry.is_symlink()
    assert not (root / "current").exists()


def test_partial_staging_cleans_up(release):
    source, root = release
    (source / "src/linux_health_checker/__main__.py").unlink()
    with pytest.raises(FileNotFoundError):
        stage_release(source, root)
    assert not list((root / "releases").iterdir())


def test_link_switch_leaves_old_target_on_error(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    current = tmp_path / "current"
    switch_link(current, old)
    assert current.resolve() == old
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    with pytest.raises(OSError):
        switch_link(blocked, old)
    assert blocked.is_dir() and not blocked.is_symlink()
    assert current.resolve() == old


def test_launcher_pins_release_before_exec(release, monkeypatch):
    import runpy
    from pathlib import Path

    source, root = release
    update(source, root, install=True)
    previous = (root / "current").resolve()
    candidate = stage_release(source, root)

    def exec_after_switch(program, arguments):
        switch_link(root / "current", candidate)
        assert program == sys.executable
        assert Path(arguments[2]) == previous / "health.py"
        assert arguments[3:] == ["--format", "json"]

    monkeypatch.setattr(os, "execv", exec_after_switch)
    monkeypatch.setattr(sys, "argv", [str(root / "health.py"), "--format", "json"])
    runpy.run_path(str(root / "health.py"), run_name="__main__")
