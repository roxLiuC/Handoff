"""Atomic ZIP packaging, manifest/report generation, locking, and failure cleanup."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from handoff import HandoffError
from handoff.config import (
    INTERNAL_DIR_NAME,
    METADATA_DIR_NAME,
    HandoffConfig,
    is_symlink_or_junction,
    load_config,
)
from handoff.scanner import HASH_CHUNK_SIZE, FileEntry, scan_delivery_files
from handoff.snapshot import (
    SNAPSHOT_FILENAME,
    TEMP_PREFIX,
    DiffResult,
    Snapshot,
    compute_diff,
    create_snapshot,
    generate_delivery_id,
    get_deliveries_dir,
    load_latest_snapshot,
)

LOCK_FILENAME = ".pack.lock"
CHANGES_FILENAME = "changes.md"
MANIFEST_FILENAME = "manifest.json"
ZIP_MIN_DATE_TIME = (1980, 1, 1, 0, 0, 0)
_WINDOWS_RENAME_RETRIES = 3
_WINDOWS_RENAME_DELAY_SEC = 0.1


@dataclass(frozen=True)
class DeliveryResult:
    """Result metadata for a completed delivery."""

    delivery_id: str
    created_at: str
    delivery_dir: Path
    archive_path: Path
    snapshot_path: Path
    changes_path: Path
    snapshot: Snapshot
    diff: DiffResult


@contextmanager
def _acquire_pack_lock(root: Path) -> Iterator[Path]:
    """Acquire a minimal per-root exclusive lock file under .handoff/.pack.lock."""
    internal_dir = root / INTERNAL_DIR_NAME
    if os.path.lexists(internal_dir):
        if is_symlink_or_junction(internal_dir) or not internal_dir.is_dir():
            raise HandoffError(f"内部状态目录 '{internal_dir}' 异常，不能是文件或符号链接。")
    else:
        try:
            internal_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HandoffError(f"无法创建内部目录 '{internal_dir}': {exc.strerror or exc}") from exc

    lock_path = internal_dir / LOCK_FILENAME
    lock_payload = json.dumps(
        {
            "pid": os.getpid(),
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        ensure_ascii=False,
    )

    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        existing_info = ""
        try:
            raw = lock_path.read_text(encoding="utf-8").strip()
            if raw:
                existing_info = f"（锁信息: {raw}）"
        except OSError:
            pass
        raise HandoffError(
            f"检测到锁文件 '{lock_path}'{existing_info}，可能已有另一个 handoff pack 任务正在运行。"
            "若确认没有运行中的打包任务（例如此前异常中断遗留），请手动删除该锁文件后重试。"
        ) from exc
    except OSError as exc:
        raise HandoffError(f"无法创建锁文件 '{lock_path}': {exc.strerror or exc}") from exc

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(lock_payload + "\n")
    except OSError as exc:
        with suppress(OSError):
            lock_path.unlink(missing_ok=True)
        raise HandoffError(f"无法写入锁文件 '{lock_path}': {exc.strerror or exc}") from exc

    try:
        yield lock_path
    finally:
        with suppress(OSError):
            lock_path.unlink(missing_ok=True)


def _clamp_zip_date_time(timestamp: float) -> tuple[int, int, int, int, int, int]:
    """Convert POSIX timestamp to a ZIP-compatible (Y, M, D, H, M, S) tuple (>= 1980)."""
    try:
        tm = time.localtime(timestamp)
        dt_tuple = (tm.tm_year, tm.tm_mon, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec)
    except (OSError, OverflowError, ValueError):
        return ZIP_MIN_DATE_TIME
    if dt_tuple[0] < 1980:
        return ZIP_MIN_DATE_TIME
    return dt_tuple


def _utc_iso_to_zip_date_time(created_at: str) -> tuple[int, int, int, int, int, int]:
    try:
        dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        dt_tuple = (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)
        return dt_tuple if dt_tuple[0] >= 1980 else ZIP_MIN_DATE_TIME
    except ValueError:
        return ZIP_MIN_DATE_TIME


def render_manifest_json(snapshot: Snapshot) -> str:
    """Render the structured file manifest placed inside _handoff_metadata/manifest.json."""
    total_bytes = sum(entry.size for entry in snapshot.files)
    payload = {
        "schema_version": snapshot.schema_version,
        "delivery_id": snapshot.delivery_id,
        "created_at": snapshot.created_at,
        "name": snapshot.config["name"],
        "file_count": len(snapshot.files),
        "total_bytes": total_bytes,
        "files": [entry.to_dict() for entry in snapshot.files],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def render_changes_markdown(snapshot: Snapshot, diff: DiffResult) -> str:
    """Render a human-readable Markdown change report for this delivery."""
    total_bytes = sum(entry.size for entry in snapshot.files)
    lines: list[str] = [
        f"# 交付变更报告：{snapshot.config['name']}",
        "",
        "## 基本信息",
        "",
        f"- **交付 ID**：`{snapshot.delivery_id}`",
        f"- **生成时间（UTC）**：`{snapshot.created_at}`",
        f"- **文件总数**：{len(snapshot.files)}（总计 {total_bytes} 字节）",
    ]

    if diff.is_first_delivery:
        lines.append("- **对比基准**：首次交付（无历史成功交付记录，当前文件全部计为新增）")
    else:
        lines.append(
            f"- **对比基准**：`{diff.baseline_delivery_id}` (`{diff.baseline_created_at}`)"
        )

    lines.append("")
    if diff.config_changed:
        lines.extend(
            [
                "> **提示**：本次交付使用的 `handoff.toml` 配置与上一次交付相比已发生变化。",
                "",
            ]
        )

    lines.extend(
        [
            "## 变更统计",
            "",
            "| 类别 | 数量 |",
            "| :--- | ---: |",
            f"| 新增 (added) | {len(diff.added)} |",
            f"| 修改 (modified) | {len(diff.modified)} |",
            f"| 删除 (deleted) | {len(diff.deleted)} |",
            f"| 未变更 (unchanged) | {len(diff.unchanged)} |",
            "",
        ]
    )

    if not diff.has_changes:
        lines.extend(["本次交付相对上次基准无文件内容变更。", ""])
    else:
        if diff.added:
            lines.extend(["## 新增文件 (added)", ""])
            for entry in diff.added:
                lines.append(f"- `{entry.path}` ({entry.size} 字节)")
            lines.append("")

        if diff.modified:
            lines.extend(["## 修改文件 (modified)", ""])
            for mod in diff.modified:
                lines.append(
                    f"- `{mod.path}` ({mod.previous_size} -> {mod.current_size} 字节, "
                    f"SHA-256: `{mod.previous_sha256[:12]}` -> `{mod.current_sha256[:12]}`)"
                )
            lines.append("")

        if diff.deleted:
            lines.extend(["## 删除文件 (deleted)", ""])
            for entry in diff.deleted:
                lines.append(f"- `{entry.path}` ({entry.size} 字节)")
            lines.append("")

    lines.extend(
        [
            "---",
            "",
            (
                "*说明：本报告与 `snapshot.json` 仅记录交付文件元数据与校验哈希，"
                "不保存本机绝对路径，也不具备从快照恢复历史源文件的功能。*"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def _stream_file_into_zip(
    zf: zipfile.ZipFile,
    root: Path,
    entry: FileEntry,
) -> None:
    """Stream one file into *zf* while re-verifying link status, size, and SHA-256."""
    src_path = root / Path(*entry.path.split("/"))
    if is_symlink_or_junction(src_path):
        raise HandoffError(
            f"打包期间检测到 '{entry.path}' 变为符号链接或目录联接，已中止本次交付。"
        )

    try:
        st = os.lstat(src_path)
    except FileNotFoundError as exc:
        raise HandoffError(
            f"打包期间文件 '{entry.path}' 已被删除或移动，已中止本次交付，"
            "请确认没有程序正在修改源目录后重试。"
        ) from exc
    except OSError as exc:
        raise HandoffError(
            f"打包期间无法读取文件属性 '{entry.path}': {exc.strerror or exc}"
        ) from exc

    if not stat.S_ISREG(st.st_mode):
        raise HandoffError(f"打包期间 '{entry.path}' 不再是普通文件，已中止本次交付。")

    info = zipfile.ZipInfo(
        filename=entry.path,
        date_time=_clamp_zip_date_time(st.st_mtime),
    )
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (st.st_mode & 0xFFFF) << 16

    hasher = hashlib.sha256()
    actual_size = 0
    try:
        with open(src_path, "rb") as src_fh, zf.open(info, mode="w") as dst_fh:
            while True:
                chunk = src_fh.read(HASH_CHUNK_SIZE)
                if not chunk:
                    break
                dst_fh.write(chunk)
                hasher.update(chunk)
                actual_size += len(chunk)
    except OSError as exc:
        raise HandoffError(f"打包写入文件 '{entry.path}' 失败: {exc.strerror or exc}") from exc

    actual_sha256 = hasher.hexdigest()
    if actual_size != entry.size or actual_sha256 != entry.sha256:
        raise HandoffError(
            f"打包期间文件 '{entry.path}' 内容发生变化（与扫描快照不一致），已中止本次交付。"
            "请确认没有程序正在修改源目录后重试。"
        )


def _write_metadata_entry(
    zf: zipfile.ZipFile,
    arcname: str,
    content: str,
    date_time: tuple[int, int, int, int, int, int],
) -> None:
    info = zipfile.ZipInfo(filename=arcname, date_time=date_time)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    zf.writestr(info, content.encode("utf-8"))


def _verify_archive(archive_path: Path, expected_entries: set[str]) -> None:
    try:
        with zipfile.ZipFile(archive_path, mode="r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise HandoffError(f"归档完整性校验失败，损坏条目: '{bad_member}'")
            actual_entries = set(zf.namelist())
    except zipfile.BadZipFile as exc:
        raise HandoffError(f"生成的归档文件损坏: {exc}") from exc
    except OSError as exc:
        raise HandoffError(f"校验归档文件 '{archive_path}' 失败: {exc.strerror or exc}") from exc

    if actual_entries != expected_entries:
        raise HandoffError("归档校验失败：ZIP 条目集合与扫描清单不一致。")


def _atomic_rename_dir(src: Path, dst: Path) -> None:
    """Rename temporary delivery directory to its final location on the same filesystem."""
    attempts = _WINDOWS_RENAME_RETRIES if sys.platform == "win32" else 1
    last_exc: OSError | None = None
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(_WINDOWS_RENAME_DELAY_SEC)
        except OSError as exc:
            raise HandoffError(f"提交正式交付目录失败 '{dst}': {exc.strerror or exc}") from exc

    raise HandoffError(
        f"无法将临时目录重命名为正式交付目录 '{dst}'（可能被资源管理器或安全软件占用）: "
        f"{last_exc.strerror if last_exc else '权限被拒绝'}"
    ) from last_exc


def pack_delivery(root: Path) -> DeliveryResult:
    """Execute the full check, scan, diff, stream-pack, verify, and atomic-commit flow."""
    # Step 1: Read and validate configuration before touching .handoff/ or creating a lock.
    config: HandoffConfig = load_config(root)

    with _acquire_pack_lock(root):
        # Step 2: Scan, check required items, and compute SHA-256 hashes.
        scanned_files = scan_delivery_files(root, config)

        # Step 3: Load latest successful delivery baseline and compute diff.
        previous = load_latest_snapshot(root)
        diff = compute_diff(previous, scanned_files, config)

        # Step 4: Prepare delivery ID and temporary directory inside .handoff/.
        delivery_id, created_at = generate_delivery_id()
        internal_dir = root / INTERNAL_DIR_NAME
        deliveries_dir = get_deliveries_dir(root)
        if os.path.lexists(deliveries_dir) and (
            is_symlink_or_junction(deliveries_dir) or not deliveries_dir.is_dir()
        ):
            raise HandoffError(f"交付记录目录 '{deliveries_dir}' 异常，不能是文件或符号链接。")

        try:
            deliveries_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HandoffError(
                f"无法创建交付记录目录 '{deliveries_dir}': {exc.strerror or exc}"
            ) from exc

        tmp_dir = internal_dir / f"{TEMP_PREFIX}{delivery_id}"
        final_dir = deliveries_dir / delivery_id

        try:
            tmp_dir.mkdir(exist_ok=False)
        except OSError as exc:
            raise HandoffError(f"无法创建临时交付目录 '{tmp_dir}': {exc.strerror or exc}") from exc

        committed = False
        try:
            snapshot = create_snapshot(
                delivery_id=delivery_id,
                created_at=created_at,
                config=config,
                files=scanned_files,
            )
            manifest_json = render_manifest_json(snapshot)
            changes_md = render_changes_markdown(snapshot, diff)

            archive_name = f"{config.name}.zip"
            tmp_archive = tmp_dir / archive_name
            if tmp_archive.resolve().parent != tmp_dir.resolve():
                raise HandoffError(f"配置错误: 归档文件名 '{archive_name}' 越出交付目录。")

            meta_dt = _utc_iso_to_zip_date_time(created_at)
            manifest_arcname = f"{METADATA_DIR_NAME}/{MANIFEST_FILENAME}"
            changes_arcname = f"{METADATA_DIR_NAME}/{CHANGES_FILENAME}"

            # Step 5 & 6: Stream files into ZIP with live SHA-256 verification.
            try:
                with zipfile.ZipFile(
                    tmp_archive,
                    mode="w",
                    compression=zipfile.ZIP_DEFLATED,
                ) as zf:
                    for entry in snapshot.files:
                        _stream_file_into_zip(zf, root, entry)
                    _write_metadata_entry(zf, manifest_arcname, manifest_json, meta_dt)
                    _write_metadata_entry(zf, changes_arcname, changes_md, meta_dt)
            except HandoffError:
                raise
            except OSError as exc:
                raise HandoffError(
                    f"写入 ZIP 归档失败 '{tmp_archive}': {exc.strerror or exc}"
                ) from exc

            # Step 7: Verify archive integrity and write snapshot.json + changes.md.
            expected_entries = {entry.path for entry in snapshot.files} | {
                manifest_arcname,
                changes_arcname,
            }
            _verify_archive(tmp_archive, expected_entries)

            tmp_snapshot = tmp_dir / SNAPSHOT_FILENAME
            tmp_changes = tmp_dir / CHANGES_FILENAME
            try:
                tmp_snapshot.write_text(snapshot.to_json(), encoding="utf-8", newline="\n")
                tmp_changes.write_text(changes_md, encoding="utf-8", newline="\n")
            except OSError as exc:
                raise HandoffError(f"写入快照或变更报告失败: {exc.strerror or exc}") from exc

            # Step 8: Atomically commit temporary directory as official delivery.
            _atomic_rename_dir(tmp_dir, final_dir)
            committed = True
        finally:
            if not committed:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        return DeliveryResult(
            delivery_id=delivery_id,
            created_at=created_at,
            delivery_dir=final_dir,
            archive_path=final_dir / f"{config.name}.zip",
            snapshot_path=final_dir / SNAPSHOT_FILENAME,
            changes_path=final_dir / CHANGES_FILENAME,
            snapshot=snapshot,
            diff=diff,
        )
