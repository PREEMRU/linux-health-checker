import errno
import json
import os
import subprocess
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import linux_health_checker.cli as health
from linux_health_checker.checks import disk
from linux_health_checker.reporting import render_disk_diagnostic


def scan(path, **options):
    info = path.stat()
    return disk.scan_disk(str(path), info.st_dev, info.st_ino, **options)


def test_disk_diagnostic_and_summary_agree_with_reserved_blocks(tmp_path, monkeypatch):
    stats = SimpleNamespace(
        f_blocks=100, f_bfree=13, f_bavail=8, f_frsize=4096,
        f_files=100, f_ffree=20, f_favail=20,
    )
    monkeypatch.setattr(os, "statvfs", lambda _: stats)
    space = disk.diagnose_disk(tmp_path)["space"]
    assert space["total_bytes"] == 100 * 4096
    assert space["available_bytes"] == 8 * 4096
    assert space["usage_percent"] == health.get_disk_usage(tmp_path) == 91.58
    assert health.get_status(space["usage_percent"]) == "CRITICAL"


def test_scan_ranks_allocated_space_and_skips_links(tmp_path):
    large = tmp_path / "large"
    large.mkdir()
    file = large / "one"
    file.write_bytes(b"x" * 32768)
    os.link(file, large / "alias")
    small = tmp_path / "small"
    small.mkdir()
    (small / "two").write_bytes(b"x" * 4096)
    (tmp_path / "loop").symlink_to(tmp_path, target_is_directory=True)
    (small / "external").symlink_to(file)
    sparse = tmp_path / "sparse"
    with sparse.open("wb") as stream:
        stream.truncate(128 * 1024**2)

    result = scan(tmp_path, top=2)

    assert result["complete"]
    assert result["entries"] == 8
    first, second = result["largest_directories"]
    assert first == {"path": str(large), "bytes": file.stat().st_blocks * 512}
    assert second["path"] == str(small)
    assert len(result["largest_files"]) == 2
    assert result["largest_files"][0]["bytes"] == first["bytes"]


def test_scan_reports_permission_errors_and_entry_limit(tmp_path, monkeypatch):
    folder = tmp_path / "restricted"
    folder.mkdir()
    (tmp_path / "visible").touch()
    scandir = os.scandir

    def restrict(path):
        if path == str(folder):
            raise PermissionError(errno.EACCES, "Permission denied")
        return scandir(path)

    monkeypatch.setattr(disk.os, "scandir", restrict)
    result = scan(tmp_path)
    assert not result["complete"]
    assert result["error_count"] == 1
    assert result["errors"] == [{"path": str(folder), "reason": "Permission denied"}]
    assert scan(tmp_path, entry_limit=1)["limit_reached"] == "entries"


def test_scan_time_limit(tmp_path):
    (tmp_path / "ignored").touch()
    result = scan(tmp_path, timeout=0)
    assert result["limit_reached"] == "time"
    assert result["entries"] == 0


def test_partial_scan_visits_shallow_folders_before_descending(tmp_path):
    shallow = tmp_path / "shallow"
    shallow.mkdir()
    (shallow / "log").write_bytes(b"visible")
    nested = tmp_path / "nested" / "depth_2" / "depth_3"
    nested.mkdir(parents=True)
    (nested / "deep.log").write_bytes(b"deeper")

    result = scan(tmp_path, entry_limit=4)

    assert result["limit_reached"] == "entries"
    assert [entry["path"] for entry in result["largest_files"]] == [str(shallow / "log")]


def test_scan_skips_other_filesystems(tmp_path, monkeypatch):
    info = tmp_path.stat()
    foreign = SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev + 1)
    mount = SimpleNamespace(path="foreign mount", stat=lambda **_: foreign)
    monkeypatch.setattr(disk.os, "scandir", lambda _: nullcontext([mount]))
    result = scan(tmp_path)
    assert result["skipped_filesystems"] == 1


@pytest.mark.parametrize("flag, output_format", [("--diagnose", "json"), ("--diagnose-disk", "pretty")])
def test_disk_cli(tmp_path, flag, output_format):
    data = tmp_path / "data"
    data.mkdir()
    (data / "file").write_bytes(b"x" * 4096)
    config = tmp_path / "config.toml"
    config.write_text(f'[disk]\npath = "{data}"\n')
    args = [flag, "disk"] if flag == "--diagnose" else [flag]
    state = tmp_path / "status.json"
    result = subprocess.run(
        [sys.executable, "-m", "linux_health_checker", "--config", str(config), *args,
         "--format", output_format, "--state-file", str(state)],
        capture_output=True, text=True, timeout=8, check=False,
    )
    assert result.returncode in (0, 1, 2, 3)
    assert not result.stderr
    assert not state.exists()
    if output_format == "json":
        report = json.loads(result.stdout)
        assert report["path"] == str(data)
        assert report["scan"]["largest_files"][0]["path"] == str(data / "file")
    else:
        assert result.stdout.startswith("Disk diagnostics\n  Path")
        assert result.stdout.index("Scan complete") < result.stdout.index("Filesystem\n")
        assert "Resource" in result.stdout and "Available" in result.stdout
        assert "Largest files" in result.stdout
        assert "Allocated" in result.stdout
        assert "\x1b" not in result.stdout


def test_partial_disk_report_escapes_paths(tmp_path):
    diagnostic = disk.diagnose_disk(tmp_path)
    for field in ("space", "inodes"):
        diagnostic[field]["status"] = "OK"
    diagnostic["scan"].update({
        "complete": False,
        "error_count": 1,
        "errors": [{"path": "bad\nname", "reason": "Permission denied"}],
        "limit_reached": "time",
        "skipped_filesystems": 2,
    })
    rendered = render_disk_diagnostic(diagnostic, "text")
    assert "Scan partial" in rendered
    assert "bad\\nname" in rendered
    assert "time limit" in rendered
    assert "other filesystems: 2" in rendered
    assert "Scan notes" in rendered
    assert "\x1b[32mOK\x1b[0m" in render_disk_diagnostic(diagnostic, "pretty", color=True)


@pytest.mark.parametrize("exists", [True, False])
def test_disk_cli_exit_status(tmp_path, monkeypatch, capsys, exists):
    data = tmp_path / "data"
    if exists:
        data.mkdir()
    config = tmp_path / "config.toml"
    config.write_text(f'[disk]\npath = "{data}"\nwarning = 0\ncritical = 0.01\n')
    args = ["linux-health-checker", "--config", str(config), "--diagnose-disk", "--format", "json"]
    monkeypatch.setattr(sys, "argv", args)

    with pytest.raises(SystemExit) as exc:
        raise SystemExit(health.cli())

    captured = capsys.readouterr()
    if exists:
        result = json.loads(captured.out)
        expected = 2 if result["space"]["usage_percent"] >= 0.01 else 1
        assert exc.value.code == expected
    else:
        assert exc.value.code == 3
        assert "Could not diagnose disk" in captured.err
