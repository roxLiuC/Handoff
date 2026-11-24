"""Configuration loading, validation, and initialization for Handoff."""

from __future__ import annotations

import os
import stat
import tomllib
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from handoff import HandoffError

CONFIG_FILENAME = "handoff.toml"
INTERNAL_DIR_NAME = ".handoff"
METADATA_DIR_NAME = "_handoff_metadata"

_ALLOWED_TOP_KEYS = frozenset({"name", "required", "exclude"})
_ALLOWED_REQUIRED_KEYS = frozenset({"files", "directories"})
_ALLOWED_EXCLUDE_KEYS = frozenset({"directories", "patterns"})
_INVALID_NAME_CHARS = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

DEFAULT_CONFIG_TEMPLATE = """\
name = "delivery"

[required]
files = ["README.md"]
directories = ["src"]

[exclude]
directories = [".git", ".venv", "__pycache__"]
patterns = ["*.pyc", "*.tmp", "~$*"]
"""


@dataclass(frozen=True)
class HandoffConfig:
    """Validated Handoff configuration."""

    name: str
    required_files: tuple[str, ...]
    required_directories: tuple[str, ...]
    exclude_directories: tuple[str, ...]
    exclude_patterns: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation of the configuration."""
        return {
            "name": self.name,
            "required": {
                "files": list(self.required_files),
                "directories": list(self.required_directories),
            },
            "exclude": {
                "directories": list(self.exclude_directories),
                "patterns": list(self.exclude_patterns),
            },
        }


def is_symlink_or_junction(path: Path) -> bool:
    """Return True if *path* is a symbolic link or a Windows directory junction."""
    try:
        if path.is_symlink():
            return True
        if hasattr(os.path, "isjunction") and os.path.isjunction(path):
            return True
        st = os.lstat(path)
    except OSError:
        return False

    if stat.S_ISLNK(st.st_mode):
        return True

    reparse_tag = getattr(st, "st_reparse_tag", 0)
    symlink_tag = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)
    mount_point_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
    return reparse_tag in (symlink_tag, mount_point_tag)


def validate_root_directory(root: Path) -> Path:
    """Validate that *root* exists, is a readable directory, and is not a link."""
    if not os.path.lexists(root):
        raise HandoffError(f"目标目录不存在: {root}")
    if is_symlink_or_junction(root):
        raise HandoffError(f"不支持符号链接或目录联接作为交付根目录: {root}")
    if not root.is_dir():
        raise HandoffError(f"目标路径不是目录: {root}")
    try:
        with os.scandir(root) as it:
            next(it, None)
    except OSError as exc:
        raise HandoffError(f"无法读取目标目录 '{root}': {exc.strerror or exc}") from exc
    return root


def init_config(root: Path) -> Path:
    """Create a starter handoff.toml in *root*, refusing to overwrite an existing one."""
    validate_root_directory(root)
    config_path = root / CONFIG_FILENAME
    if os.path.lexists(config_path):
        raise HandoffError(f"配置文件已存在，拒绝覆盖: {config_path}")
    try:
        with open(config_path, "x", encoding="utf-8", newline="\n") as fh:
            fh.write(DEFAULT_CONFIG_TEMPLATE)
    except FileExistsError as exc:
        raise HandoffError(f"配置文件已存在，拒绝覆盖: {config_path}") from exc
    except OSError as exc:
        raise HandoffError(f"无法写入配置文件 '{config_path}': {exc.strerror or exc}") from exc
    return config_path


def _dedupe_preserve_order(items: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return tuple(result)


def _validate_name(raw_name: Any) -> str:
    if not isinstance(raw_name, str):
        raise HandoffError("配置错误: 'name' 必须是非空字符串。")
    if not raw_name or raw_name != raw_name.strip():
        raise HandoffError("配置错误: 'name' 不能为空，且不能包含首尾空白字符。")
    if raw_name in {".", ".."} or raw_name.endswith("."):
        raise HandoffError(f"配置错误: 'name' 不合法: {raw_name!r}")
    if any(ch in _INVALID_NAME_CHARS or ord(ch) < 32 for ch in raw_name):
        raise HandoffError(f"配置错误: 'name' 包含非法路径或文件名字符: {raw_name!r}")
    stem = raw_name.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise HandoffError(f"配置错误: 'name' 不能使用系统保留名称: {raw_name!r}")
    return raw_name


def _validate_str_list(value: Any, field_name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise HandoffError(f"配置错误: '{field_name}' 必须是字符串列表。")
    return value


def _normalize_required_path(raw: str, *, is_dir: bool, field_name: str) -> str:
    if not raw or raw != raw.strip():
        raise HandoffError(f"配置错误: '{field_name}' 包含空路径或首尾空白: {raw!r}")
    if any(ord(ch) < 32 for ch in raw):
        raise HandoffError(f"配置错误: '{field_name}' 包含控制字符: {raw!r}")
    if (
        raw.startswith(("/", "\\"))
        or PurePosixPath(raw).is_absolute()
        or PureWindowsPath(raw).is_absolute()
        or PureWindowsPath(raw).drive != ""
    ):
        raise HandoffError(f"配置错误: '{field_name}' 禁止使用绝对路径或盘符路径: {raw!r}")

    normalized = raw.replace("\\", "/")
    if is_dir:
        normalized = normalized.rstrip("/")
        if not normalized:
            raise HandoffError(f"配置错误: '{field_name}' 包含非法路径: {raw!r}")
    elif normalized.endswith("/"):
        raise HandoffError(f"配置错误: '{field_name}' 中的文件路径不能以斜杠结尾: {raw!r}")

    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise HandoffError(f"配置错误: '{field_name}' 包含非法或越界路径片段: {raw!r}")

    posix_path = "/".join(parts)
    if posix_path == CONFIG_FILENAME:
        raise HandoffError(
            f"配置错误: '{field_name}' 中的 '{posix_path}' 会被自动排除，不能列为必需项。"
        )
    if parts[0] == INTERNAL_DIR_NAME:
        raise HandoffError(
            f"配置错误: '{field_name}' 中的 '{posix_path}' "
            f"位于自动排除目录 '{INTERNAL_DIR_NAME}/' 下。"
        )
    if parts[0] == METADATA_DIR_NAME:
        raise HandoffError(
            f"配置错误: '{field_name}' 中的 '{posix_path}' "
            f"使用了保留元数据目录名 '{METADATA_DIR_NAME}'。"
        )
    return posix_path


def _validate_single_name_item(raw: str, field_name: str) -> str:
    if not raw or raw != raw.strip():
        raise HandoffError(f"配置错误: '{field_name}' 包含空项或首尾空白: {raw!r}")
    if "/" in raw or "\\" in raw or any(ord(ch) < 32 for ch in raw):
        raise HandoffError(
            f"配置错误: '{field_name}' 仅接受单个名称/文件名模式，不能包含路径分隔符: {raw!r}"
        )
    if raw in {".", ".."}:
        raise HandoffError(f"配置错误: '{field_name}' 不能为 '.' 或 '..': {raw!r}")
    return raw


def _check_required_conflicts(
    required_files: tuple[str, ...],
    required_directories: tuple[str, ...],
    exclude_directories: tuple[str, ...],
    exclude_patterns: tuple[str, ...],
) -> None:
    exclude_dir_set = set(exclude_directories)
    req_file_set = set(required_files)
    req_dir_set = set(required_directories)

    overlap = req_file_set & req_dir_set
    if overlap:
        first = sorted(overlap)[0]
        raise HandoffError(
            f"配置错误: 路径 '{first}' 同时出现在 required.files 和 required.directories 中。"
        )

    for req_file in required_files:
        parts = req_file.split("/")
        parent_dirs = parts[:-1]
        filename = parts[-1]

        for idx in range(1, len(parts)):
            ancestor = "/".join(parts[:idx])
            if ancestor in req_file_set:
                raise HandoffError(
                    f"配置错误: 必需文件 '{req_file}' 的上级路径 '{ancestor}' "
                    "同时被配置为必需文件。"
                )

        for d in parent_dirs:
            if d in exclude_dir_set:
                raise HandoffError(f"配置错误: 必需文件 '{req_file}' 位于排除目录 '{d}' 下。")

        for pattern in exclude_patterns:
            if fnmatchcase(filename, pattern):
                raise HandoffError(f"配置错误: 必需文件 '{req_file}' 匹配排除规则 '{pattern}'。")

    for req_dir in required_directories:
        parts = req_dir.split("/")
        for idx in range(1, len(parts)):
            ancestor = "/".join(parts[:idx])
            if ancestor in req_file_set:
                raise HandoffError(
                    f"配置错误: 必需目录 '{req_dir}' 的上级路径 '{ancestor}' 被配置为必需文件。"
                )
        for d in parts:
            if d in exclude_dir_set:
                raise HandoffError(f"配置错误: 必需目录 '{req_dir}' 被排除目录规则 '{d}' 排除。")


def load_config(root: Path) -> HandoffConfig:
    """Load and strictly validate handoff.toml from *root*."""
    validate_root_directory(root)
    config_path = root / CONFIG_FILENAME
    if not os.path.lexists(config_path):
        raise HandoffError(
            f"未找到配置文件 '{config_path}'。可先运行 'handoff init <目录>' 生成示例配置。"
        )
    if is_symlink_or_junction(config_path):
        raise HandoffError(f"配置文件不能是符号链接或目录联接: {config_path}")
    if not config_path.is_file():
        raise HandoffError(f"配置文件路径不是普通文件: {config_path}")

    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise HandoffError(f"配置文件 '{config_path}' 不是有效的 UTF-8 编码。") from exc
    except OSError as exc:
        raise HandoffError(f"无法读取配置文件 '{config_path}': {exc.strerror or exc}") from exc

    try:
        data = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        raise HandoffError(f"配置文件 TOML 语法错误: {exc}") from exc

    unknown_top = sorted(set(data.keys()) - _ALLOWED_TOP_KEYS)
    if unknown_top:
        raise HandoffError(f"配置错误: 存在不支持的顶级字段: {', '.join(unknown_top)}")

    if "name" not in data:
        raise HandoffError("配置错误: 缺少必需字段 'name'。")
    name = _validate_name(data["name"])

    raw_required = data.get("required", {})
    if not isinstance(raw_required, dict):
        raise HandoffError("配置错误: '[required]' 必须是表结构。")
    unknown_req = sorted(set(raw_required.keys()) - _ALLOWED_REQUIRED_KEYS)
    if unknown_req:
        raise HandoffError(f"配置错误: '[required]' 存在不支持的字段: {', '.join(unknown_req)}")

    raw_exclude = data.get("exclude", {})
    if not isinstance(raw_exclude, dict):
        raise HandoffError("配置错误: '[exclude]' 必须是表结构。")
    unknown_exc = sorted(set(raw_exclude.keys()) - _ALLOWED_EXCLUDE_KEYS)
    if unknown_exc:
        raise HandoffError(f"配置错误: '[exclude]' 存在不支持的字段: {', '.join(unknown_exc)}")

    req_files_raw = _validate_str_list(raw_required.get("files", []), "required.files")
    req_dirs_raw = _validate_str_list(raw_required.get("directories", []), "required.directories")
    exc_dirs_raw = _validate_str_list(raw_exclude.get("directories", []), "exclude.directories")
    exc_patterns_raw = _validate_str_list(raw_exclude.get("patterns", []), "exclude.patterns")

    required_files = _dedupe_preserve_order(
        [
            _normalize_required_path(p, is_dir=False, field_name="required.files")
            for p in req_files_raw
        ]
    )
    required_directories = _dedupe_preserve_order(
        [
            _normalize_required_path(p, is_dir=True, field_name="required.directories")
            for p in req_dirs_raw
        ]
    )
    exclude_directories = _dedupe_preserve_order(
        [_validate_single_name_item(d, "exclude.directories") for d in exc_dirs_raw]
    )
    exclude_patterns = _dedupe_preserve_order(
        [_validate_single_name_item(p, "exclude.patterns") for p in exc_patterns_raw]
    )

    _check_required_conflicts(
        required_files=required_files,
        required_directories=required_directories,
        exclude_directories=exclude_directories,
        exclude_patterns=exclude_patterns,
    )

    return HandoffConfig(
        name=name,
        required_files=required_files,
        required_directories=required_directories,
        exclude_directories=exclude_directories,
        exclude_patterns=exclude_patterns,
    )
