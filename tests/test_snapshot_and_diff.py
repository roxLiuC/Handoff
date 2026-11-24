"""Tests for SHA-256 hashing, snapshot validation, baseline loading, and diff (Phase 2)."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from handoff import HandoffError
from handoff.cli import main
from handoff.config import load_config
from handoff.scanner import HASH_CHUNK_SIZE, scan_delivery_files
from handoff.snapshot import (
    SCHEMA_VERSION,
    compute_diff,
    create_snapshot,
    generate_delivery_id,
    get_deliveries_dir,
    load_latest_snapshot,
    parse_snapshot,
)


def _setup_project(root: Path) -> None:
    (root / "handoff.toml").write_text(
        'name = "实验三"\n'
        "\n"
        "[required]\n"
        'files = ["报告.pdf"]\n'
        'directories = ["src"]\n'
        "\n"
        "[exclude]\n"
        'directories = [".git", ".venv", "__pycache__"]\n'
        'patterns = ["*.pyc", "*.tmp", "~$*"]\n',
        encoding="utf-8",
    )
    (root / "报告.pdf").write_bytes(b"%PDF-1.4\nv1\n")
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("print('v1')\n", encoding="utf-8")
    (root / "src" / "empty.txt").write_bytes(b"")


def _write_fake_delivery(
    root: Path,
    *,
    delivery_id: str,
    created_at: str,
    include_zip: bool = True,
) -> Path:
    config = load_config(root)
    files = scan_delivery_files(root, config)
    snap = create_snapshot(
        delivery_id=delivery_id,
        created_at=created_at,
        config=config,
        files=files,
    )
    delivery_dir = get_deliveries_dir(root) / delivery_id
    delivery_dir.mkdir(parents=True, exist_ok=True)
    (delivery_dir / "snapshot.json").write_text(snap.to_json(), encoding="utf-8")
    if include_zip:
        (delivery_dir / f"{config.name}.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    return delivery_dir


def test_chunked_sha256_empty_large_and_unicode_space_paths(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    large_data = b"handoff-chunk-" * ((HASH_CHUNK_SIZE * 2) // 14 + 17)
    unicode_file = tmp_path / "src" / "实验 数据.bin"
    unicode_file.write_bytes(large_data)

    config = load_config(tmp_path)
    entries = scan_delivery_files(tmp_path, config)
    by_path = {e.path: e for e in entries}

    assert by_path["src/empty.txt"].size == 0
    assert by_path["src/empty.txt"].sha256 == hashlib.sha256(b"").hexdigest()

    assert by_path["src/实验 数据.bin"].size == len(large_data)
    assert by_path["src/实验 数据.bin"].sha256 == hashlib.sha256(large_data).hexdigest()

    snap = create_snapshot(
        delivery_id="20261124T100000000000Z-a1b2c3d4",
        created_at="2026-11-24T10:00:00.000000Z",
        config=config,
        files=entries,
    )
    serialized = snap.to_json()
    assert str(tmp_path) not in serialized
    assert "\\" not in serialized
    parsed = json.loads(serialized)
    assert parsed["schema_version"] == SCHEMA_VERSION
    assert [f["path"] for f in parsed["files"]] == sorted(by_path.keys())


def test_generate_delivery_id_orders_chronologically() -> None:
    t1 = datetime(2026, 11, 24, 10, 0, 0, 100, tzinfo=UTC)
    t2 = t1 + timedelta(microseconds=5)
    id1, ts1 = generate_delivery_id(t1)
    id2, ts2 = generate_delivery_id(t2)
    assert id1 < id2
    assert ts1 < ts2


def test_load_latest_snapshot_ignores_empty_and_abandoned_tmp_dirs(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    assert load_latest_snapshot(tmp_path) is None

    # Empty .handoff and abandoned temp directories must not be treated as corrupted deliveries.
    (tmp_path / ".handoff" / ".tmp-abandoned").mkdir(parents=True)
    (tmp_path / ".handoff" / "deliveries" / ".tmp-partial").mkdir(parents=True)
    assert load_latest_snapshot(tmp_path) is None

    d1_id, d1_ts = generate_delivery_id(datetime(2026, 11, 24, 10, 0, 0, 1, tzinfo=UTC))
    _write_fake_delivery(tmp_path, delivery_id=d1_id, created_at=d1_ts)

    (tmp_path / "src" / "extra.py").write_text("x = 2\n", encoding="utf-8")
    d2_id, d2_ts = generate_delivery_id(datetime(2026, 11, 24, 10, 0, 0, 2, tzinfo=UTC))
    _write_fake_delivery(tmp_path, delivery_id=d2_id, created_at=d2_ts)

    latest = load_latest_snapshot(tmp_path)
    assert latest is not None
    assert latest.delivery_id == d2_id
    assert any(f.path == "src/extra.py" for f in latest.files)


@pytest.mark.parametrize(
    "bad_json,match",
    [
        ("{not valid json", "无法解析 JSON"),
        ("[]", "根节点必须为 JSON 对象"),
        (
            json.dumps(
                {
                    "schema_version": 99,
                    "delivery_id": "id1",
                    "created_at": "2026-11-24T00:00:00Z",
                    "config": {"name": "x"},
                    "files": [],
                }
            ),
            "schema_version",
        ),
        (
            json.dumps(
                {
                    "schema_version": 1,
                    "delivery_id": "id1",
                    "created_at": "2026-11-24T00:00:00Z",
                    "config": {"name": "x"},
                    "files": [{"path": "../escape", "size": 1, "sha256": "a" * 64}],
                }
            ),
            "path 非法",
        ),
        (
            json.dumps(
                {
                    "schema_version": 1,
                    "delivery_id": "id1",
                    "created_at": "2026-11-24T00:00:00Z",
                    "config": {"name": "x"},
                    "files": [{"path": "a.txt", "size": 1, "sha256": "not-a-hash"}],
                }
            ),
            "sha256 非法",
        ),
        (
            json.dumps(
                {
                    "schema_version": 1,
                    "delivery_id": "id1",
                    "created_at": "2026-11-24T00:00:00Z",
                    "config": {"name": "x"},
                    "files": [
                        {"path": "a.txt", "size": 1, "sha256": "a" * 64},
                        {"path": "a.txt", "size": 2, "sha256": "b" * 64},
                    ],
                }
            ),
            "重复文件路径",
        ),
    ],
)
def test_parse_snapshot_rejects_corrupted_data(bad_json: str, match: str) -> None:
    with pytest.raises(HandoffError, match=match):
        parse_snapshot(bad_json, "test-snapshot.json")


def test_corrupted_or_incomplete_latest_delivery_raises_error(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    d1_id, d1_ts = generate_delivery_id(datetime(2026, 11, 24, 10, 0, 0, 1, tzinfo=UTC))
    delivery_dir = _write_fake_delivery(
        tmp_path, delivery_id=d1_id, created_at=d1_ts, include_zip=False
    )

    with pytest.raises(HandoffError, match="缺少归档文件"):
        load_latest_snapshot(tmp_path)

    # Corrupt snapshot.json directly
    (delivery_dir / "snapshot.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(HandoffError, match="快照文件损坏"):
        load_latest_snapshot(tmp_path)

    # Missing snapshot.json
    (delivery_dir / "snapshot.json").unlink()
    with pytest.raises(HandoffError, match="缺少快照文件"):
        load_latest_snapshot(tmp_path)


def test_diff_detects_added_modified_deleted_rename_and_ignores_mtime(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _setup_project(tmp_path)

    # First delivery: diff returns 0 and does not create .handoff/
    assert main(["diff", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "首次交付" in out
    assert not (tmp_path / ".handoff").exists()

    # Record baseline delivery
    d1_id, d1_ts = generate_delivery_id(datetime(2026, 11, 24, 10, 0, 0, 1, tzinfo=UTC))
    _write_fake_delivery(tmp_path, delivery_id=d1_id, created_at=d1_ts)

    # Change ONLY mtime on 报告.pdf -> must remain unchanged
    report = tmp_path / "报告.pdf"
    os.utime(report, (1700000000, 1700000000))
    config = load_config(tmp_path)
    diff_mtime = compute_diff(
        load_latest_snapshot(tmp_path),
        scan_delivery_files(tmp_path, config),
        config,
    )
    assert not diff_mtime.has_changes
    assert len(diff_mtime.unchanged) == 3

    # Modify 报告.pdf, add src/new.py, delete src/empty.txt, rename src/main.py -> src/app.py
    report.write_bytes(b"%PDF-1.4\nv2-updated\n")
    (tmp_path / "src" / "new.py").write_text("print('new')\n", encoding="utf-8")
    (tmp_path / "src" / "empty.txt").unlink()
    (tmp_path / "src" / "main.py").rename(tmp_path / "src" / "app.py")
    # Excluded files must NOT appear in diff
    (tmp_path / "scratch.tmp").write_text("ignored", encoding="utf-8")

    diff = compute_diff(
        load_latest_snapshot(tmp_path),
        scan_delivery_files(tmp_path, config),
        config,
    )
    assert [e.path for e in diff.added] == ["src/app.py", "src/new.py"]
    assert [m.path for m in diff.modified] == ["报告.pdf"]
    assert [e.path for e in diff.deleted] == ["src/empty.txt", "src/main.py"]
    assert diff.unchanged == ()
    assert not diff.config_changed

    # Update config (add exclude pattern) -> config_changed should be flagged in CLI diff
    (tmp_path / "handoff.toml").write_text(
        'name = "实验三"\n'
        "\n"
        "[required]\n"
        'files = ["报告.pdf"]\n'
        'directories = ["src"]\n'
        "\n"
        "[exclude]\n"
        'directories = [".git", ".venv", "__pycache__"]\n'
        'patterns = ["*.pyc", "*.tmp", "~$*", "*.log"]\n',
        encoding="utf-8",
    )
    assert main(["diff", str(tmp_path)]) == 0
    diff_out = capsys.readouterr().out
    assert "配置与上次交付相比已发生变化" in diff_out
    assert "+ src/new.py" in diff_out
    assert "~ 报告.pdf" in diff_out
    assert "- src/empty.txt" in diff_out
