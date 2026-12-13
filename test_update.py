import stat
import subprocess
from pathlib import Path

import pytest

from deploy.update import replace_file, update


def test_replace_file(tmp_path):
    source_file = tmp_path / "new-health.py"
    target_file = tmp_path / "health.py"

    source_file.write_text("new")
    target_file.write_text("old")
    replace_file(source_file, target_file)

    assert target_file.read_text() == "new"

    file_mode = target_file.stat().st_mode
    permissions = stat.S_IMODE(file_mode)

    assert permissions == 0o644

    tmp_list = list(tmp_path.glob(".health.py.*"))

    assert tmp_list == []


def test_copy_error(tmp_path, monkeypatch):
    def fail_copy(source, target):
        target_file = Path(target)
        target_file.write_text("partial")
        raise OSError("simulated copy error")

    monkeypatch.setattr("deploy.update.shutil.copyfile", fail_copy)

    source_file = tmp_path / "new-health.py"
    target_file = tmp_path / "health.py"

    source_file.write_text("new")
    target_file.write_text("old")

    with pytest.raises(OSError, match="simulated copy error"):
        replace_file(source_file, target_file)

    assert target_file.read_text() == "old"

    tmp_list = list(tmp_path.glob(".health.py.*"))

    assert tmp_list == []


@pytest.fixture
def release(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    target = tmp_path / "health.py"
    target.write_text("old")
    source = tmp_path / "release"
    source.mkdir()
    (source / "health.py").write_text("new")
    (source / "config.toml").write_text("[cpu]\nwarning = 80\n")
    return source, target


@pytest.mark.parametrize(
    "outcomes, expected_versions, keep_backup",
    [
        ([0], ["new"], False),
        ([1, 0], ["new", "old"], False),
        ([1, 1], ["new", "old"], True),
        ([subprocess.TimeoutExpired("bash", 45), 0], ["new", "old"], False),
        ([OSError("cannot start"), 0], ["new", "old"], False),
    ],
)
def test_update(release, monkeypatch, outcomes, expected_versions, keep_backup):
    source, target = release
    versions = []

    def smoke(command, *, cwd, timeout, check):
        assert command == ["bash", "deploy/smoke_check.sh"]
        assert cwd == source
        assert timeout == 45
        versions.append(target.read_text())
        assert target.with_name("config.toml").read_text() == "[cpu]\nwarning = 80\n"
        outcome = outcomes[len(versions) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return subprocess.CompletedProcess(command, outcome)

    monkeypatch.setattr(subprocess, "run", smoke)
    if len(expected_versions) == 1:
        update(source, target)
    else:
        with pytest.raises(SystemExit, match="Deployment failed"):
            update(source, target)

    assert versions == expected_versions
    assert target.read_text() == expected_versions[-1]
    backups = list(target.parent.glob("health-checker-backup-*"))
    assert len(backups) == int(keep_backup)
    if keep_backup:
        assert (backups[0] / "health.py").read_text() == "old"


def test_failed_restore_keeps_backup(release, monkeypatch):
    source, target = release

    def fail_smoke(release_dir):
        target.unlink()
        target.mkdir()
        return False

    monkeypatch.setattr("deploy.update.run_smoke_check", fail_smoke)
    with pytest.raises(SystemExit, match="Rollback failed"):
        update(source, target)
    (backup,) = target.parent.glob("health-checker-backup-*/health.py")
    assert backup.read_text() == "old"


def test_missing_release(release):
    source, target = release
    (source / "health.py").unlink()
    with pytest.raises(SystemExit, match="File not found"):
        update(source, target)
    assert target.read_text() == "old"


def test_update_preserves_installed_config(release, monkeypatch):
    source, target = release
    config = target.with_name("config.toml")
    config.write_text("[cpu]\nwarning = 50\n")
    monkeypatch.setattr("deploy.update.run_smoke_check", lambda _: True)
    update(source, target)
    assert config.read_text() == "[cpu]\nwarning = 50\n"
