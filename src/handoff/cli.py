"""Command-line interface for Handoff."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from handoff import HandoffError, __version__
from handoff.config import init_config, load_config
from handoff.scanner import check_delivery_directory


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="handoff",
        description="Handoff（交付前）：交付文件检查、文件快照对比与可复现 ZIP 打包工具。",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True, metavar="<命令>")

    p_init = subparsers.add_parser(
        "init",
        help="在指定目录创建示例 handoff.toml（已有配置时拒绝覆盖）",
    )
    p_init.add_argument(
        "directory",
        nargs="?",
        default=Path("."),
        type=Path,
        help="目标交付根目录（默认当前目录）",
    )

    p_check = subparsers.add_parser(
        "check",
        help="检查配置、必需项及目录可读性（不生成交付）",
    )
    p_check.add_argument(
        "directory",
        nargs="?",
        default=Path("."),
        type=Path,
        help="目标交付根目录（默认当前目录）",
    )

    return parser


def _cmd_init(directory: Path) -> int:
    config_path = init_config(directory)
    print(f"[OK] 已创建示例配置文件: {config_path}")
    return 0


def _cmd_check(directory: Path) -> int:
    config = load_config(directory)
    files = check_delivery_directory(directory, config)
    total_bytes = sum(f.size for f in files)
    print(f"[OK] 交付检查通过: {config.name}")
    print(f"     待打包文件数: {len(files)} (总计 {total_bytes} 字节)")
    print(
        f"     必需项: {len(config.required_files)} 个文件, "
        f"{len(config.required_directories)} 个目录"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning process exit code."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2

    try:
        if args.command == "init":
            return _cmd_init(args.directory)
        if args.command == "check":
            return _cmd_check(args.directory)
        parser.error(f"未知命令: {args.command}")
    except HandoffError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"[FAIL] 系统文件操作失败: {exc.strerror or exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
