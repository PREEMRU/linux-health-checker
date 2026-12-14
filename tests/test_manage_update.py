import subprocess
import tarfile
from pathlib import Path

import pytest

from deploy import manage_update

INSTALLED = "a" * 40
LATEST = "b" * 40


@pytest.fixture
def installed_app(tmp_path):
    root = tmp_path / "installed"
    release = root / "releases/first"
    release.mkdir(parents=True)
    (release / "REVISION").write_text(INSTALLED + "\n")
    (root / "current").symlink_to(release)
    return root, release


def test_fetch_branch_revision(monkeypatch):
    def request(command):
        assert command[-1].endswith("/PREEMRU/linux-health-checker/git/ref/heads/main")
        return f'{{"object": {{"sha": "{LATEST}"}}}}'.encode()

    monkeypatch.setattr(subprocess, "check_output", request)
    assert manage_update.latest_revision() == LATEST


def test_update_notice_once_per_revision(installed_app, tmp_path, monkeypatch, capsys):
    root, _ = installed_app
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(manage_update, "latest_revision", lambda: INSTALLED)
    manage_update.notify_update(root, state)
    assert capsys.readouterr().out == ""

    monkeypatch.setattr(manage_update, "latest_revision", lambda: LATEST)
    manage_update.notify_update(root, state)
    assert "aaaaaaa -> bbbbbbb" in capsys.readouterr().out
    assert (state / "last-notified").read_text().strip() == LATEST
    manage_update.notify_update(root, state)
    assert capsys.readouterr().out == ""

    monkeypatch.setattr(manage_update, "latest_revision", lambda: "c" * 40)
    manage_update.notify_update(root, state)
    assert "Run lhc update." in capsys.readouterr().out


def test_unknown_revision_skips_github(installed_app, tmp_path, monkeypatch, capsys):
    root, release = installed_app
    (release / "REVISION").unlink()
    monkeypatch.setattr(manage_update, "latest_revision", lambda: pytest.fail("unexpected GitHub request"))
    manage_update.notify_update(root, tmp_path)
    assert "Run lhc update" in capsys.readouterr().out


def test_update_installed_revision_is_noop(installed_app, monkeypatch, capsys):
    root, _ = installed_app
    monkeypatch.setattr(manage_update, "latest_revision", lambda: INSTALLED)
    monkeypatch.setattr(manage_update, "github_request", lambda *args, **kwargs: pytest.fail("unexpected download"))
    manage_update.apply_update(root)
    assert "up to date (aaaaaaa)" in capsys.readouterr().out


@pytest.mark.parametrize("archive_sha", [LATEST, INSTALLED])
def test_update_downloads_exact_commit(installed_app, tmp_path, monkeypatch, archive_sha):
    root, release = installed_app
    source = tmp_path / f"linux-health-checker-{LATEST}"
    (source / "src").mkdir(parents=True)
    (source / "deploy").mkdir()
    (source / "deploy/install.sh").write_text("#!/bin/sh\n")
    (source / "deploy/manage_update.py").touch()
    monkeypatch.setattr(manage_update, "latest_revision", lambda: LATEST)

    def download(url, *, timeout, output):
        assert url.endswith(f"/archive/{LATEST}.tar.gz")
        assert timeout == 60
        with tarfile.open(output, "w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": archive_sha}) as archive:
            archive.add(source, arcname=source.name)

    run = subprocess.run
    installed = []

    def update(command, *, check):
        if command[0] == "/usr/bin/tar":
            return run(command, check=check)
        assert command[0] == "/usr/bin/bash"
        assert command[2:] == ["--expected-current", str(release)]
        install_script = Path(command[1])
        assert install_script.is_file()
        assert (install_script.parents[1] / "REVISION").read_text().strip() == LATEST
        updated_release = release.with_name("second")
        updated_release.mkdir()
        (updated_release / "REVISION").write_text(LATEST + "\n")
        (root / "current").unlink()
        (root / "current").symlink_to(updated_release)
        installed.append(install_script)

    monkeypatch.setattr(manage_update, "github_request", download)
    monkeypatch.setattr(subprocess, "run", update)
    if archive_sha == LATEST:
        manage_update.apply_update(root)
        assert len(installed) == 1
        assert not installed[0].exists()
    else:
        with pytest.raises(ValueError, match="does not match"):
            manage_update.apply_update(root)
        assert not installed
        assert (root / "current").resolve() == release
