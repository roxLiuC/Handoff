"""Command-line interface for Handoff."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from handoff import HandoffError, __version__
from handoff.config import init_config, load_config
from handoff.delivery import pack_delivery
from handoff.scanner import check_delivery_directory, scan_delivery_files
from handoff.snapshot import compute_diff, load_latest_snapshot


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

    p_diff = subparsers.add_parser(
        "diff",
        help="与最近一次成功交付的快照比较，不修改基准",
    )
    p_diff.add_argument(
        "directory",
        nargs="?",
        default=Path("."),
        type=Path,
        help="目标交付根目录（默认当前目录）",
    )

    p_pack = subparsers.add_parser(
        "pack",
        help="检查、扫描、比较、打包并保存正式交付记录",
    )
    p_pack.add_argument(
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


def _cmd_diff(directory: Path) -> int:
    config = load_config(directory)
    current_files = scan_delivery_files(directory, config)
    previous = load_latest_snapshot(directory)
    diff = compute_diff(previous, current_files, config)

    if diff.is_first_delivery:
        print(f"[INFO] 首次交付（尚无历史成功交付基准）: {config.name}")
    else:
        print(f"[INFO] 对比基准: {diff.baseline_delivery_id} ({diff.baseline_created_at})")
        if diff.config_changed:
            print("[WARN] 提示: 当前 handoff.toml 配置与上次交付相比已发生变化。")

    print(
        f"       变更统计: 新增 {len(diff.added)}, 修改 {len(diff.modified)}, "
        f"删除 {len(diff.deleted)}, 未变更 {len(diff.unchanged)}"
    )

    if not diff.has_changes:
        print("       无文件内容变更。")
        return 0

    for entry in diff.added:
        print(f"  + {entry.path} ({entry.size} 字节)")
    for mod in diff.modified:
        print(f"  ~ {mod.path} ({mod.previous_size} -> {mod.current_size} 字节)")
    for entry in diff.deleted:
        print(f"  - {entry.path} ({entry.size} 字节)")
    return 0


def _cmd_pack(directory: Path) -> int:
    result = pack_delivery(directory)
    total_bytes = sum(entry.size for entry in result.snapshot.files)
    diff = result.diff
    print(f"[OK] 交付打包完成: {result.snapshot.config['name']}")
    print(f"     交付 ID: {result.delivery_id}")
    print(f"     归档文件: {result.archive_path}")
    print(f"     快照文件: {result.snapshot_path}")
    print(f"     变更报告: {result.changes_path}")
    print(f"     文件总数: {len(result.snapshot.files)} (总计 {total_bytes} 字节)")
    if diff.is_first_delivery:
        print("     对比基准: 首次交付")
    else:
        print(f"     对比基准: {diff.baseline_delivery_id}")
        if diff.config_changed:
            print("[WARN] 提示: 当前 handoff.toml 配置与上次交付相比已发生变化。")
    print(
        f"     变更统计: 新增 {len(diff.added)}, 修改 {len(diff.modified)}, "
        f"删除 {len(diff.deleted)}, 未变更 {len(diff.unchanged)}"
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
        if args.command == "diff":
            return _cmd_diff(args.directory)
        if args.command == "pack":
            return _cmd_pack(args.directory)
        parser.error(f"未知命令: {args.command}")
    except HandoffError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"[FAIL] 系统文件操作失败: {exc.strerror or exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
