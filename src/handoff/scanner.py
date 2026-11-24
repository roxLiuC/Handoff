"""Directory scanning, exclusion filtering, readability, and required-item checks."""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from handoff import HandoffError
from handoff.config import (
    CONFIG_FILENAME,
    INTERNAL_DIR_NAME,
    METADATA_DIR_NAME,
    HandoffConfig,
    is_symlink_or_junction,
    validate_root_directory,
)

HASH_CHUNK_SIZE = 65536


@dataclass(frozen=True)
class ScannedFile:
    """Metadata for a regular file selected for delivery (without content hash)."""

    path: str
    size: int


@dataclass(frozen=True)
class FileEntry:
    """Complete immutable metadata for a scanned file including SHA-256 digest."""

    path: str
    size: int
    sha256: str

    def to_dict(self) -> dict[str, str | int]:
        """Return a JSON-serializable representation."""
        return {
            "path": self.path,
            "size": self.size,
            "sha256": self.sha256,
        }


def _is_pattern_excluded(filename: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatchcase(filename, pattern) for pattern in patterns)


def _walk_included_files(root: Path, config: HandoffConfig) -> tuple[list[ScannedFile], set[str]]:
    """Walk *root*, enforcing symlink/junction/permission/collision rules.

    Returns a sorted list of included files and a set of visited non-excluded
    relative directory paths (POSIX format).
    """
    validate_root_directory(root)
    exclude_dirs = set(config.exclude_directories)
    included: list[ScannedFile] = []
    seen_dirs: set[str] = set()

    def _on_walk_error(exc: OSError) -> None:
        target = exc.filename or str(root)
        msg = exc.strerror or str(exc)
        raise HandoffError(f"扫描目录时遇到读取/权限错误 '{target}': {msg}") from exc

    for current_dir, dirnames, filenames in os.walk(
        root,
        topdown=True,
        onerror=_on_walk_error,
        followlinks=False,
    ):
        current_path = Path(current_dir)
        rel_dir = current_path.relative_to(root)
        is_root = rel_dir == Path(".")
        rel_dir_posix = "" if is_root else rel_dir.as_posix()

        # Check reserved _handoff_metadata collision at delivery root before filtering.
        if is_root and (METADATA_DIR_NAME in dirnames or METADATA_DIR_NAME in filenames):
            raise HandoffError(
                f"源根目录存在保留名称 '{METADATA_DIR_NAME}'，"
                "与工具生成的元数据目录冲突，请重命名后重试。"
            )

        kept_dirnames: list[str] = []
        for dirname in sorted(dirnames):
            # Auto-exclude .handoff/ at root and configured excluded directory names at any depth.
            if (is_root and dirname == INTERNAL_DIR_NAME) or dirname in exclude_dirs:
                continue

            child_path = current_path / dirname
            rel_child = dirname if is_root else f"{rel_dir_posix}/{dirname}"

            if is_symlink_or_junction(child_path):
                raise HandoffError(
                    f"检测到不支持的符号链接或目录联接: '{rel_child}'（第一版不跟随链接）。"
                )

            try:
                st = os.lstat(child_path)
            except OSError as exc:
                raise HandoffError(
                    f"无法读取目录属性 '{rel_child}': {exc.strerror or exc}"
                ) from exc

            if not stat.S_ISDIR(st.st_mode):
                raise HandoffError(f"检测到不支持的特殊条目类型: '{rel_child}'")

            seen_dirs.add(rel_child)
            kept_dirnames.append(dirname)

        dirnames[:] = kept_dirnames

        for filename in sorted(filenames):
            if is_root and filename == CONFIG_FILENAME:
                continue
            if _is_pattern_excluded(filename, config.exclude_patterns):
                continue

            file_path = current_path / filename
            rel_file = filename if is_root else f"{rel_dir_posix}/{filename}"

            if is_symlink_or_junction(file_path):
                raise HandoffError(
                    f"检测到不支持的符号链接或目录联接: '{rel_file}'（第一版不跟随链接）。"
                )

            try:
                st = os.lstat(file_path)
            except OSError as exc:
                raise HandoffError(f"无法读取文件属性 '{rel_file}': {exc.strerror or exc}") from exc

            if not stat.S_ISREG(st.st_mode):
                raise HandoffError(f"检测到不支持的非常规文件: '{rel_file}'")

            # Verify file readability even during check.
            try:
                with open(file_path, "rb"):
                    pass
            except OSError as exc:
                raise HandoffError(f"无法读取文件 '{rel_file}': {exc.strerror or exc}") from exc

            included.append(ScannedFile(path=rel_file, size=st.st_size))

    included.sort(key=lambda item: item.path)
    return included, seen_dirs


def _validate_required_items(
    root: Path,
    config: HandoffConfig,
    included_files: list[ScannedFile],
    seen_dirs: set[str],
) -> None:
    included_paths = {item.path for item in included_files}
    missing_messages: list[str] = []

    for req_file in config.required_files:
        if req_file in included_paths:
            continue
        if req_file in seen_dirs:
            missing_messages.append(f"必需文件 '{req_file}' 实际是目录")
        else:
            abs_target = root / Path(*req_file.split("/"))
            if os.path.lexists(abs_target) and is_symlink_or_junction(abs_target):
                missing_messages.append(f"必需文件 '{req_file}' 是不支持的符号链接或目录联接")
            else:
                missing_messages.append(f"缺少必需文件: '{req_file}'")

    for req_dir in config.required_directories:
        prefix = f"{req_dir}/"
        has_included_file = any(path.startswith(prefix) for path in included_paths)
        if has_included_file:
            continue
        if req_dir in included_paths:
            missing_messages.append(f"必需目录 '{req_dir}' 实际是文件")
        elif req_dir in seen_dirs:
            missing_messages.append(
                f"必需目录 '{req_dir}' 为空，或其中所有文件均被排除规则过滤"
                "（至少需要包含一个将被打包的文件）"
            )
        else:
            missing_messages.append(f"缺少必需目录: '{req_dir}'")

    if missing_messages:
        details = "\n".join(f"  - {msg}" for msg in missing_messages)
        raise HandoffError(f"交付检查未通过:\n{details}")


def check_delivery_directory(root: Path, config: HandoffConfig) -> list[ScannedFile]:
    """Scan *root* and verify readability, exclusions, and required items."""
    included_files, seen_dirs = _walk_included_files(root, config)
    _validate_required_items(root, config, included_files, seen_dirs)
    if not included_files:
        raise HandoffError(
            "交付检查未通过: 未找到任何可打包的文件（目录可能为空，或所有文件均被排除规则过滤）。"
        )
    return included_files


def hash_file(file_path: Path, rel_path: str) -> tuple[int, str]:
    """Compute byte size and SHA-256 hex digest of *file_path* in chunks."""
    if is_symlink_or_junction(file_path):
        raise HandoffError(f"检测到不支持的符号链接或目录联接: '{rel_path}'（第一版不跟随链接）。")

    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with open(file_path, "rb") as fh:
            while True:
                chunk = fh.read(HASH_CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
                total_bytes += len(chunk)
    except OSError as exc:
        raise HandoffError(f"无法读取文件 '{rel_path}': {exc.strerror or exc}") from exc
    return total_bytes, hasher.hexdigest()


def scan_delivery_files(root: Path, config: HandoffConfig) -> list[FileEntry]:
    """Validate *root* and return sorted FileEntry objects with SHA-256 hashes."""
    scanned = check_delivery_directory(root, config)
    entries: list[FileEntry] = []
    for item in scanned:
        abs_path = root / Path(*item.path.split("/"))
        size, digest = hash_file(abs_path, item.path)
        entries.append(FileEntry(path=item.path, size=size, sha256=digest))
    entries.sort(key=lambda entry: entry.path)
    return entries
