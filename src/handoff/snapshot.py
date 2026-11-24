"""Snapshot schema, baseline loading, strict validation, and diff calculation."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from handoff import HandoffError
from handoff.config import INTERNAL_DIR_NAME, HandoffConfig, is_symlink_or_junction
from handoff.scanner import FileEntry

SCHEMA_VERSION = 1
DELIVERIES_DIR_NAME = "deliveries"
SNAPSHOT_FILENAME = "snapshot.json"
TEMP_PREFIX = ".tmp-"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Snapshot:
    """Immutable metadata snapshot of a completed delivery."""

    schema_version: int
    delivery_id: str
    created_at: str
    config: dict[str, Any]
    files: tuple[FileEntry, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a canonical JSON-serializable snapshot dictionary."""
        return {
            "schema_version": self.schema_version,
            "delivery_id": self.delivery_id,
            "created_at": self.created_at,
            "config": self.config,
            "files": [entry.to_dict() for entry in self.files],
        }

    def to_json(self) -> str:
        """Serialize snapshot to formatted UTF-8 JSON with trailing newline."""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n"


@dataclass(frozen=True)
class ModifiedFile:
    """Represents a file whose content hash changed between two deliveries."""

    path: str
    previous_size: int
    current_size: int
    previous_sha256: str
    current_sha256: str


@dataclass(frozen=True)
class DiffResult:
    """Structured comparison between the latest baseline delivery and current files."""

    is_first_delivery: bool
    baseline_delivery_id: str | None
    baseline_created_at: str | None
    config_changed: bool
    added: tuple[FileEntry, ...]
    modified: tuple[ModifiedFile, ...]
    deleted: tuple[FileEntry, ...]
    unchanged: tuple[FileEntry, ...]

    @property
    def has_changes(self) -> bool:
        """Return True if any file was added, modified, or deleted."""
        return bool(self.added or self.modified or self.deleted)


def generate_delivery_id(now: datetime | None = None) -> tuple[str, str]:
    """Generate a chronologically sortable UTC delivery ID and ISO-8601 timestamp."""
    dt = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    created_at = dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    delivery_id = f"{dt.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid.uuid4().hex[:8]}"
    return delivery_id, created_at


def create_snapshot(
    *,
    delivery_id: str,
    created_at: str,
    config: HandoffConfig,
    files: Sequence[FileEntry],
) -> Snapshot:
    """Construct a Snapshot with files deterministically sorted by relative path."""
    sorted_files = tuple(sorted(files, key=lambda entry: entry.path))
    return Snapshot(
        schema_version=SCHEMA_VERSION,
        delivery_id=delivery_id,
        created_at=created_at,
        config=config.to_dict(),
        files=sorted_files,
    )


def _is_valid_snapshot_relpath(path: str) -> bool:
    if not path or "\\" in path or path.startswith("/") or path.endswith("/"):
        return False
    parts = path.split("/")
    return not any(part in {"", ".", ".."} for part in parts)


def parse_snapshot(raw_text: str, source_desc: str) -> Snapshot:
    """Parse and strictly validate a snapshot.json document."""
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise HandoffError(f"快照文件损坏，无法解析 JSON ({source_desc}): {exc}") from exc

    if not isinstance(data, dict):
        raise HandoffError(f"快照文件损坏，根节点必须为 JSON 对象 ({source_desc})。")

    schema_version = data.get("schema_version")
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version != SCHEMA_VERSION
    ):
        raise HandoffError(
            f"快照文件损坏或 schema_version 不受支持 ({source_desc}): {schema_version!r}"
        )

    delivery_id = data.get("delivery_id")
    if not isinstance(delivery_id, str) or not delivery_id.strip():
        raise HandoffError(f"快照文件损坏，缺少有效的 'delivery_id' ({source_desc})。")

    created_at = data.get("created_at")
    if not isinstance(created_at, str) or not created_at.strip():
        raise HandoffError(f"快照文件损坏，缺少有效的 'created_at' ({source_desc})。")

    config_obj = data.get("config")
    if not isinstance(config_obj, dict):
        raise HandoffError(f"快照文件损坏，缺少有效的 'config' 对象 ({source_desc})。")
    config_name = config_obj.get("name")
    if not isinstance(config_name, str) or not config_name.strip():
        raise HandoffError(f"快照文件损坏，'config.name' 无效 ({source_desc})。")

    raw_files = data.get("files")
    if not isinstance(raw_files, list):
        raise HandoffError(f"快照文件损坏，'files' 必须为列表 ({source_desc})。")

    entries: list[FileEntry] = []
    seen_paths: set[str] = set()
    for idx, item in enumerate(raw_files):
        if not isinstance(item, dict):
            raise HandoffError(f"快照文件损坏，files[{idx}] 必须为对象 ({source_desc})。")
        rel_path = item.get("path")
        size = item.get("size")
        sha256 = item.get("sha256")

        if not isinstance(rel_path, str) or not _is_valid_snapshot_relpath(rel_path):
            raise HandoffError(
                f"快照文件损坏，files[{idx}].path 非法 ({source_desc}): {rel_path!r}"
            )
        if rel_path in seen_paths:
            raise HandoffError(f"快照文件损坏，存在重复文件路径 '{rel_path}' ({source_desc})。")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise HandoffError(f"快照文件损坏，files[{idx}].size 非法 ({source_desc}): {size!r}")
        if not isinstance(sha256, str) or not _SHA256_RE.match(sha256):
            raise HandoffError(
                f"快照文件损坏，files[{idx}].sha256 非法 ({source_desc}): {sha256!r}"
            )

        seen_paths.add(rel_path)
        entries.append(FileEntry(path=rel_path, size=size, sha256=sha256))

    entries.sort(key=lambda entry: entry.path)
    return Snapshot(
        schema_version=schema_version,
        delivery_id=delivery_id,
        created_at=created_at,
        config=config_obj,
        files=tuple(entries),
    )


def get_deliveries_dir(root: Path) -> Path:
    """Return the official deliveries directory path for *root*."""
    return root / INTERNAL_DIR_NAME / DELIVERIES_DIR_NAME


def load_latest_snapshot(root: Path) -> Snapshot | None:
    """Load and validate the latest completed delivery snapshot, or None if none exist."""
    internal_dir = root / INTERNAL_DIR_NAME
    if not os.path.lexists(internal_dir):
        return None
    if is_symlink_or_junction(internal_dir) or not internal_dir.is_dir():
        raise HandoffError(f"内部状态目录 '{internal_dir}' 异常，不能是文件或符号链接。")

    deliveries_dir = get_deliveries_dir(root)
    if not os.path.lexists(deliveries_dir):
        return None
    if is_symlink_or_junction(deliveries_dir) or not deliveries_dir.is_dir():
        raise HandoffError(f"交付记录目录 '{deliveries_dir}' 异常，不能是文件或符号链接。")

    candidate_dirs: list[Path] = []
    try:
        with os.scandir(deliveries_dir) as entries:
            for entry in entries:
                if entry.name.startswith(TEMP_PREFIX):
                    continue
                entry_path = Path(entry.path)
                if is_symlink_or_junction(entry_path):
                    raise HandoffError(
                        f"交付记录目录包含不支持的符号链接或目录联接: '{entry_path}'"
                    )
                if entry.is_dir(follow_symlinks=False):
                    candidate_dirs.append(entry_path)
    except OSError as exc:
        raise HandoffError(
            f"无法读取交付记录目录 '{deliveries_dir}': {exc.strerror or exc}"
        ) from exc

    if not candidate_dirs:
        return None

    latest_dir = max(candidate_dirs, key=lambda path: path.name)
    snapshot_path = latest_dir / SNAPSHOT_FILENAME
    if not os.path.lexists(snapshot_path):
        raise HandoffError(
            f"最近一次交付记录不完整，缺少快照文件: '{snapshot_path}'（不会静默当作首次交付）。"
        )
    if is_symlink_or_junction(snapshot_path) or not snapshot_path.is_file():
        raise HandoffError(f"最近一次交付的快照路径异常: '{snapshot_path}'")

    try:
        raw_text = snapshot_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise HandoffError(f"快照文件不是有效的 UTF-8 编码: '{snapshot_path}'") from exc
    except OSError as exc:
        raise HandoffError(f"无法读取快照文件 '{snapshot_path}': {exc.strerror or exc}") from exc

    snapshot = parse_snapshot(raw_text, str(snapshot_path))

    # Ensure the corresponding archive file is present so broken deliveries are not used as base.
    archive_name = f"{snapshot.config['name']}.zip"
    archive_path = latest_dir / archive_name
    if (
        not os.path.lexists(archive_path)
        or is_symlink_or_junction(archive_path)
        or not archive_path.is_file()
    ):
        raise HandoffError(f"最近一次交付记录不完整，缺少归档文件 '{archive_name}': '{latest_dir}'")

    return snapshot


def compute_diff(
    previous: Snapshot | None,
    current_files: Sequence[FileEntry],
    current_config: HandoffConfig,
) -> DiffResult:
    """Compare *current_files* against *previous* snapshot (or mark all added if None)."""
    sorted_current = tuple(sorted(current_files, key=lambda entry: entry.path))
    if previous is None:
        return DiffResult(
            is_first_delivery=True,
            baseline_delivery_id=None,
            baseline_created_at=None,
            config_changed=False,
            added=sorted_current,
            modified=(),
            deleted=(),
            unchanged=(),
        )

    prev_map = {entry.path: entry for entry in previous.files}
    curr_map = {entry.path: entry for entry in sorted_current}

    added: list[FileEntry] = []
    modified: list[ModifiedFile] = []
    deleted: list[FileEntry] = []
    unchanged: list[FileEntry] = []

    for path in sorted(curr_map.keys() | prev_map.keys()):
        prev_entry = prev_map.get(path)
        curr_entry = curr_map.get(path)
        if prev_entry is None and curr_entry is not None:
            added.append(curr_entry)
        elif prev_entry is not None and curr_entry is None:
            deleted.append(prev_entry)
        elif prev_entry is not None and curr_entry is not None:
            if curr_entry.sha256 != prev_entry.sha256:
                modified.append(
                    ModifiedFile(
                        path=path,
                        previous_size=prev_entry.size,
                        current_size=curr_entry.size,
                        previous_sha256=prev_entry.sha256,
                        current_sha256=curr_entry.sha256,
                    )
                )
            else:
                unchanged.append(curr_entry)

    config_changed = previous.config != current_config.to_dict()
    return DiffResult(
        is_first_delivery=False,
        baseline_delivery_id=previous.delivery_id,
        baseline_created_at=previous.created_at,
        config_changed=config_changed,
        added=tuple(added),
        modified=tuple(modified),
        deleted=tuple(deleted),
        unchanged=tuple(unchanged),
    )
