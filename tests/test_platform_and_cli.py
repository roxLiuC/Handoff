"""Cross-platform, permission, TOCTOU, and subprocess CLI end-to-end tests (Phase 4)."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from handoff import HandoffError
from handoff.config import load_config
from handoff.delivery import pack_delivery
from handoff.scanner import check_delivery_directory

REPO_ROOT = Path(__file__).resolve().parent.parent


def _resolve_handoff_executable() -> list[str]:
    scripts_dir = Path(sys.executable).parent
    for candidate in ("handoff.exe", "handoff"):
        exe = scripts_dir / candidate
        if exe.is_file():
            return [str(exe)]
    return [sys.executable, "-m", "handoff.cli"]


def _run_cli(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    cmd = [*_resolve_handoff_executable(), *args]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )


def test_subprocess_cli_help_version_and_exit_codes(tmp_path: Path) -> None:
    res_help = _run_cli(["--help"])
    assert res_help.returncode == 0
    assert "Handoff" in res_help.stdout

    res_ver = _run_cli(["--version"])
    assert res_ver.returncode == 0
    assert "handoff 0.1.0" in res_ver.stdout

    res_bad = _run_cli(["invalid-subcommand"])
    assert res_bad.returncode == 2

    res_missing = _run_cli(["check", str(tmp_path)])
    assert res_missing.returncode == 1
    assert "[FAIL]" in res_missing.stderr
    assert "Traceback" not in res_missing.stderr


def test_subprocess_full_acceptance_workflow_from_example(tmp_path: Path) -> None:
    work_dir = tmp_path / "lab3 copy"
    shutil.copytree(REPO_ROOT / "examples" / "lab3-demo", work_dir)

    # 1. Remove screenshot -> check must fail with code 1
    shot = work_dir / "screenshots" / "result.png"
    original_shot_bytes = shot.read_bytes()
    shot.unlink()
    res_fail = _run_cli(["check", str(work_dir)])
    assert res_fail.returncode == 1
    assert "screenshots" in res_fail.stderr
    assert not (work_dir / ".handoff").exists()

    # 2. Restore screenshot -> first pack succeeds
    shot.write_bytes(original_shot_bytes)
    res_pack1 = _run_cli(["pack", str(work_dir)])
    assert res_pack1.returncode == 0
    assert "首次交付" in res_pack1.stdout

    # 3. Modify report, add file (Chinese + spaces + empty file), delete src/main.py?
    # Keep src non-empty by adding src/helper.py before removing src/main.py
    report = work_dir / "报告.pdf"
    report.write_bytes(report.read_bytes() + b"\n% second draft\n")
    nested_dir = work_dir / "src" / "子 目录"
    nested_dir.mkdir()
    (nested_dir / "新增 文件.txt").write_text("中文内容\n", encoding="utf-8")
    (work_dir / "src" / "empty.dat").write_bytes(b"")
    (work_dir / "src" / "main.py").unlink()

    # diff returns 0 even with changes
    res_diff = _run_cli(["diff", str(work_dir)])
    assert res_diff.returncode == 0
    assert "+ src/子 目录/新增 文件.txt" in res_diff.stdout
    assert "~ 报告.pdf" in res_diff.stdout
    assert "- src/main.py" in res_diff.stdout

    # 4. Second pack succeeds and ZIP matches source bytes identically
    res_pack2 = _run_cli(["pack", str(work_dir)])
    assert res_pack2.returncode == 0

    deliveries = sorted((work_dir / ".handoff" / "deliveries").iterdir())
    assert len(deliveries) == 2
    latest_dir = deliveries[-1]
    zip_path = latest_dir / "实验三.zip"
    changes_md = (latest_dir / "changes.md").read_text(encoding="utf-8")
    assert "`src/子 目录/新增 文件.txt`" in changes_md
    assert "`src/empty.dat`" in changes_md
    assert "`报告.pdf`" in changes_md
    assert "`src/main.py`" in changes_md

    with zipfile.ZipFile(zip_path, "r") as zf:
        assert zf.testzip() is None
        assert zf.read("报告.pdf") == report.read_bytes()
        assert zf.read("src/子 目录/新增 文件.txt") == (nested_dir / "新增 文件.txt").read_bytes()
        assert zf.read("src/empty.dat") == b""
        assert zf.read("screenshots/result.png") == original_shot_bytes
        assert "src/main.py" not in zf.namelist()
        assert zf.read("_handoff_metadata/changes.md").decode("utf-8") == changes_md


def test_scanner_reports_permission_error_instead_of_silently_skipping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "handoff.toml").write_text('name = "perm"\n', encoding="utf-8")
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    config = load_config(tmp_path)

    original_open = open

    def _deny_open(file, *args, **kwargs):
        if Path(file) == tmp_path / "a.txt":
            raise PermissionError(13, "Permission denied", str(file))
        return original_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _deny_open)
    with pytest.raises(HandoffError, match="无法读取文件 'a.txt'"):
        check_delivery_directory(tmp_path, config)


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="Real chmod 000 permission test requires non-root POSIX environment",
)
def test_posix_unreadable_directory_raises_error(tmp_path: Path) -> None:
    (tmp_path / "handoff.toml").write_text('name = "posix-perm"\n', encoding="utf-8")
    (tmp_path / "ok.txt").write_text("ok", encoding="utf-8")
    secret_dir = tmp_path / "locked"
    secret_dir.mkdir()
    (secret_dir / "hidden.txt").write_text("secret", encoding="utf-8")

    config = load_config(tmp_path)
    secret_dir.chmod(0)
    try:
        with pytest.raises(HandoffError, match="读取/权限错误"):
            check_delivery_directory(tmp_path, config)
    finally:
        secret_dir.chmod(stat.S_IRWXU)


def test_pack_aborts_if_file_swapped_for_symlink_mid_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "handoff.toml").write_text('name = "swap"\n', encoding="utf-8")
    target = tmp_path / "outside.txt"
    target.write_text("outside", encoding="utf-8")
    project = tmp_path / "proj"
    project.mkdir()
    (project / "handoff.toml").write_text('name = "swap"\n', encoding="utf-8")
    (project / "data.txt").write_text("original", encoding="utf-8")

    probe = tmp_path / "probe_link"
    try:
        os.symlink(target, probe)
    except OSError:
        pytest.skip("Current environment does not permit creating symlinks")
    finally:
        if os.path.lexists(probe):
            probe.unlink()

    import handoff.delivery as delivery_mod

    original_stream = delivery_mod._stream_file_into_zip

    def _swap_to_symlink(zf: zipfile.ZipFile, root: Path, entry) -> None:
        if entry.path == "data.txt":
            data_path = root / "data.txt"
            data_path.unlink()
            os.symlink(target, data_path)
        original_stream(zf, root, entry)

    monkeypatch.setattr(delivery_mod, "_stream_file_into_zip", _swap_to_symlink)

    with pytest.raises(HandoffError, match="符号链接或目录联接"):
        pack_delivery(project)
    assert not list((project / ".handoff").glob(".tmp-*"))


def test_pack_atomic_rename_failure_cleans_up_temp_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "handoff.toml").write_text('name = "rename-fail"\n', encoding="utf-8")
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    first = pack_delivery(tmp_path)

    import handoff.delivery as delivery_mod

    def _always_denied(src: Path, dst: Path) -> None:
        raise PermissionError(5, "Access is denied", str(dst))

    monkeypatch.setattr(delivery_mod.os, "replace", _always_denied)
    monkeypatch.setattr(delivery_mod, "_WINDOWS_RENAME_DELAY_SEC", 0.0)

    with pytest.raises(HandoffError, match="无法将临时目录重命名为正式交付目录"):
        pack_delivery(tmp_path)

    assert not list((tmp_path / ".handoff").glob(".tmp-*"))
    deliveries = list((tmp_path / ".handoff" / "deliveries").iterdir())
    assert [d.name for d in deliveries] == [first.delivery_id]
