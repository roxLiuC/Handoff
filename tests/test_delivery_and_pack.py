"""Tests for atomic ZIP packaging, reports, locking, and failure recovery (Phase 3)."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest

from handoff import HandoffError
from handoff.cli import main
from handoff.delivery import LOCK_FILENAME, pack_delivery
from handoff.snapshot import TEMP_PREFIX, get_deliveries_dir, load_latest_snapshot


def _setup_demo_project(root: Path) -> None:
    (root / "handoff.toml").write_text(
        'name = "实验三"\n'
        "\n"
        "[required]\n"
        'files = ["报告.pdf"]\n'
        'directories = ["src", "screenshots"]\n'
        "\n"
        "[exclude]\n"
        'directories = [".git", ".venv", "__pycache__"]\n'
        'patterns = ["*.pyc", "*.tmp", "~$*"]\n',
        encoding="utf-8",
    )
    (root / "报告.pdf").write_bytes(b"%PDF-1.4\nfirst-version\n")
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("print('v1')\n", encoding="utf-8")
    (root / "src" / "helper.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    (root / "screenshots").mkdir()
    (root / "screenshots" / "result 1.png").write_bytes(b"\x89PNG\r\n\x1a\nv1")
    # Excluded noise that must never enter ZIP, snapshot, manifest, or changes.md
    (root / ".venv").mkdir()
    (root / ".venv" / "secret.txt").write_text("excluded venv", encoding="utf-8")
    (root / "draft.tmp").write_text("excluded temp", encoding="utf-8")


def test_first_and_second_pack_end_to_end_and_byte_integrity(tmp_path: Path) -> None:
    _setup_demo_project(tmp_path)

    # First delivery
    res1 = pack_delivery(tmp_path)
    assert res1.diff.is_first_delivery
    assert res1.archive_path.is_file()
    assert res1.snapshot_path.is_file()
    assert res1.changes_path.is_file()
    assert not (tmp_path / ".handoff" / LOCK_FILENAME).exists()
    assert not list((tmp_path / ".handoff").glob(f"{TEMP_PREFIX}*"))

    with zipfile.ZipFile(res1.archive_path, "r") as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        assert names == {
            "screenshots/result 1.png",
            "src/helper.py",
            "src/main.py",
            "报告.pdf",
            "_handoff_metadata/manifest.json",
            "_handoff_metadata/changes.md",
        }
        # Byte-for-byte match with source files
        assert zf.read("报告.pdf") == (tmp_path / "报告.pdf").read_bytes()
        assert zf.read("src/main.py") == (tmp_path / "src" / "main.py").read_bytes()
        assert (
            zf.read("screenshots/result 1.png")
            == (tmp_path / "screenshots" / "result 1.png").read_bytes()
        )
        manifest = json.loads(zf.read("_handoff_metadata/manifest.json").decode("utf-8"))
        assert manifest["delivery_id"] == res1.delivery_id
        assert manifest["file_count"] == 4
        assert all(".tmp" not in item["path"] for item in manifest["files"])
        assert all(".venv" not in item["path"] for item in manifest["files"])

    # Modify report, add new file, delete helper.py
    (tmp_path / "报告.pdf").write_bytes(b"%PDF-1.4\nsecond-version-updated\n")
    (tmp_path / "src" / "extra.py").write_text("VALUE = 42\n", encoding="utf-8")
    (tmp_path / "src" / "helper.py").unlink()
    # Update mtime only on src/main.py -> must remain unchanged
    os.utime(tmp_path / "src" / "main.py", (1700000000, 1700000000))

    res2 = pack_delivery(tmp_path)
    assert not res2.diff.is_first_delivery
    assert res2.diff.baseline_delivery_id == res1.delivery_id
    assert [e.path for e in res2.diff.added] == ["src/extra.py"]
    assert [m.path for m in res2.diff.modified] == ["报告.pdf"]
    assert [e.path for e in res2.diff.deleted] == ["src/helper.py"]
    assert [e.path for e in res2.diff.unchanged] == ["screenshots/result 1.png", "src/main.py"]

    changes_text = res2.changes_path.read_text(encoding="utf-8")
    assert res1.delivery_id in changes_text
    assert "`src/extra.py`" in changes_text
    assert "`报告.pdf`" in changes_text
    assert "`src/helper.py`" in changes_text
    assert "draft.tmp" not in changes_text

    # Previous delivery directory remains untouched
    assert res1.archive_path.is_file()
    assert res1.snapshot_path.is_file()
    latest = load_latest_snapshot(tmp_path)
    assert latest is not None
    assert latest.delivery_id == res2.delivery_id


def test_pack_with_no_changes_creates_new_delivery_and_notes_unchanged(tmp_path: Path) -> None:
    _setup_demo_project(tmp_path)
    res1 = pack_delivery(tmp_path)
    res2 = pack_delivery(tmp_path)

    assert res2.delivery_id != res1.delivery_id
    assert res2.diff.baseline_delivery_id == res1.delivery_id
    assert not res2.diff.has_changes
    assert "无文件内容变更" in res2.changes_path.read_text(encoding="utf-8")


def test_pack_clamps_pre_1980_mtime_without_error(tmp_path: Path) -> None:
    _setup_demo_project(tmp_path)
    old_file = tmp_path / "src" / "ancient.txt"
    old_file.write_bytes(b"from 1975\n")
    # 1975-01-01 UTC
    os.utime(old_file, (157766400, 157766400))

    res = pack_delivery(tmp_path)
    with zipfile.ZipFile(res.archive_path, "r") as zf:
        info = zf.getinfo("src/ancient.txt")
        assert info.date_time[0] >= 1980
        assert zf.read("src/ancient.txt") == b"from 1975\n"


def test_pack_aborts_when_file_modified_during_packaging_and_keeps_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_demo_project(tmp_path)
    res1 = pack_delivery(tmp_path)

    import handoff.delivery as delivery_mod

    original_stream = delivery_mod._stream_file_into_zip

    def _mutate_before_stream(zf: zipfile.ZipFile, root: Path, entry) -> None:
        if entry.path == "src/main.py":
            (root / "src" / "main.py").write_text("print('mutated mid-pack!')\n", encoding="utf-8")
        original_stream(zf, root, entry)

    monkeypatch.setattr(delivery_mod, "_stream_file_into_zip", _mutate_before_stream)

    with pytest.raises(HandoffError, match="内容发生变化"):
        pack_delivery(tmp_path)

    # Temp files and lock cleaned up; baseline unchanged!
    assert not list((tmp_path / ".handoff").glob(f"{TEMP_PREFIX}*"))
    assert not (tmp_path / ".handoff" / LOCK_FILENAME).exists()
    deliveries = list(get_deliveries_dir(tmp_path).iterdir())
    assert len(deliveries) == 1
    latest = load_latest_snapshot(tmp_path)
    assert latest is not None
    assert latest.delivery_id == res1.delivery_id


def test_pack_aborts_when_file_deleted_mid_pack_and_keeps_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_demo_project(tmp_path)
    res1 = pack_delivery(tmp_path)

    import handoff.delivery as delivery_mod

    original_stream = delivery_mod._stream_file_into_zip

    def _delete_before_stream(zf: zipfile.ZipFile, root: Path, entry) -> None:
        if entry.path == "src/helper.py":
            (root / "src" / "helper.py").unlink()
        original_stream(zf, root, entry)

    monkeypatch.setattr(delivery_mod, "_stream_file_into_zip", _delete_before_stream)

    with pytest.raises(HandoffError, match="已被删除或移动"):
        pack_delivery(tmp_path)

    assert not list((tmp_path / ".handoff").glob(f"{TEMP_PREFIX}*"))
    latest = load_latest_snapshot(tmp_path)
    assert latest is not None
    assert latest.delivery_id == res1.delivery_id


def test_pack_cleans_up_on_write_failure_and_keeps_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_demo_project(tmp_path)
    res1 = pack_delivery(tmp_path)

    import handoff.delivery as delivery_mod

    def _fail_verify(archive_path: Path, expected_entries: set[str]) -> None:
        raise HandoffError("模拟写入/校验失败")

    monkeypatch.setattr(delivery_mod, "_verify_archive", _fail_verify)

    with pytest.raises(HandoffError, match="模拟写入/校验失败"):
        pack_delivery(tmp_path)

    assert not list((tmp_path / ".handoff").glob(f"{TEMP_PREFIX}*"))
    assert not (tmp_path / ".handoff" / LOCK_FILENAME).exists()
    latest = load_latest_snapshot(tmp_path)
    assert latest is not None
    assert latest.delivery_id == res1.delivery_id


def test_pack_rejects_concurrent_lock_without_removing_it(tmp_path: Path) -> None:
    _setup_demo_project(tmp_path)
    res1 = pack_delivery(tmp_path)

    lock_path = tmp_path / ".handoff" / LOCK_FILENAME
    lock_path.write_text('{"pid": 99999}\n', encoding="utf-8")

    with pytest.raises(HandoffError, match="手动删除该锁文件"):
        pack_delivery(tmp_path)

    # Lock created by another process must NOT be deleted by the blocked invocation
    assert lock_path.is_file()
    latest = load_latest_snapshot(tmp_path)
    assert latest is not None
    assert latest.delivery_id == res1.delivery_id


def test_pack_does_not_create_handoff_dir_when_config_missing(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("no config here\n", encoding="utf-8")
    assert main(["pack", str(tmp_path)]) == 1
    assert not (tmp_path / ".handoff").exists()


def test_cli_pack_exit_codes_and_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _setup_demo_project(tmp_path)
    assert main(["pack", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "[OK] 交付打包完成: 实验三" in out
    assert "首次交付" in out

    # Remove required file -> pack fails cleanly with code 1 and no traceback
    (tmp_path / "报告.pdf").unlink()
    assert main(["pack", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "[FAIL]" in err
    assert "Traceback" not in err
