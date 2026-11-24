"""Tests for configuration validation, init, and check commands (Phase 1)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from handoff import HandoffError
from handoff.cli import main
from handoff.config import init_config, is_symlink_or_junction, load_config
from handoff.scanner import check_delivery_directory

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_basic_project(root: Path) -> None:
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
    (root / "报告.pdf").write_bytes(b"%PDF-1.4\n% synthetic\n")
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (root / "screenshots").mkdir()
    (root / "screenshots" / "result.png").write_bytes(b"\x89PNG\r\n\x1a\n")


def test_init_creates_config_and_refuses_overwrite(tmp_path: Path) -> None:
    config_path = init_config(tmp_path)
    assert config_path == tmp_path / "handoff.toml"
    assert config_path.is_file()

    with pytest.raises(HandoffError, match="拒绝覆盖"):
        init_config(tmp_path)


def test_check_passes_on_valid_project_and_ignores_exclusions(tmp_path: Path) -> None:
    _write_basic_project(tmp_path)
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "ignored.txt").write_text("skip", encoding="utf-8")
    (tmp_path / "src" / "__pycache__").mkdir()
    (tmp_path / "src" / "__pycache__" / "main.cpython-312.pyc").write_bytes(b"\x00")
    (tmp_path / "notes.tmp").write_text("temp", encoding="utf-8")
    (tmp_path / "~$report.docx").write_text("lock", encoding="utf-8")
    (tmp_path / "KEEP.TMP").write_text("case-sensitive keep", encoding="utf-8")

    config = load_config(tmp_path)
    files = check_delivery_directory(tmp_path, config)
    paths = [f.path for f in files]

    assert paths == ["KEEP.TMP", "screenshots/result.png", "src/main.py", "报告.pdf"]


def test_check_fails_when_required_file_or_dir_missing(tmp_path: Path) -> None:
    _write_basic_project(tmp_path)
    (tmp_path / "报告.pdf").unlink()

    config = load_config(tmp_path)
    with pytest.raises(HandoffError, match="缺少必需文件: '报告.pdf'"):
        check_delivery_directory(tmp_path, config)


def test_check_fails_when_required_directory_is_empty_or_only_excluded(tmp_path: Path) -> None:
    _write_basic_project(tmp_path)
    (tmp_path / "screenshots" / "result.png").unlink()
    (tmp_path / "screenshots" / "cache.tmp").write_text("excluded", encoding="utf-8")

    config = load_config(tmp_path)
    with pytest.raises(HandoffError, match="必需目录 'screenshots' 为空"):
        check_delivery_directory(tmp_path, config)


def test_check_fails_when_no_packable_files_exist(tmp_path: Path) -> None:
    (tmp_path / "handoff.toml").write_text(
        'name = "empty"\n[exclude]\npatterns = ["*.tmp"]\n',
        encoding="utf-8",
    )
    (tmp_path / "only.tmp").write_text("ignored", encoding="utf-8")

    config = load_config(tmp_path)
    with pytest.raises(HandoffError, match="未找到任何可打包的文件"):
        check_delivery_directory(tmp_path, config)


def test_check_matches_required_path_case_sensitively(tmp_path: Path) -> None:
    (tmp_path / "handoff.toml").write_text(
        'name = "case-check"\n[required]\nfiles = ["Report.pdf"]\n',
        encoding="utf-8",
    )
    (tmp_path / "report.pdf").write_bytes(b"%PDF-1.4\n")

    config = load_config(tmp_path)
    with pytest.raises(HandoffError, match="缺少必需文件: 'Report.pdf'"):
        check_delivery_directory(tmp_path, config)


@pytest.mark.parametrize(
    "bad_toml,match",
    [
        ('name = "../escape"\n', "非法路径"),
        ('name = "a/b"\n', "非法路径"),
        ('name = "CON"\n', "系统保留名称"),
        ('name = "ok"\n[required]\nfiles = ["/etc/passwd"]\n', "绝对路径"),
        ('name = "ok"\n[required]\nfiles = ["C:/Windows/win.ini"]\n', "绝对路径"),
        ('name = "ok"\n[required]\nfiles = ["../secret.txt"]\n', "越界路径"),
        ('name = "ok"\n[required]\nfiles = ["handoff.toml"]\n', "自动排除"),
        ('name = "ok"\n[required]\ndirectories = [".handoff"]\n', "自动排除"),
        ('name = "ok"\n[required]\nfiles = ["_handoff_metadata/x.txt"]\n', "保留元数据目录"),
        (
            'name = "ok"\n[required]\nfiles = ["a.tmp"]\n[exclude]\npatterns = ["*.tmp"]\n',
            "匹配排除规则",
        ),
        (
            'name = "ok"\n'
            "[required]\n"
            'directories = ["src/.venv"]\n'
            "[exclude]\n"
            'directories = [".venv"]\n',
            "被排除目录规则",
        ),
        ('name = "ok"\nextra_key = 1\n', "不支持的顶级字段"),
    ],
)
def test_invalid_configs_rejected(tmp_path: Path, bad_toml: str, match: str) -> None:
    (tmp_path / "handoff.toml").write_text(bad_toml, encoding="utf-8")
    with pytest.raises(HandoffError, match=match):
        load_config(tmp_path)


def test_check_rejects_reserved_metadata_root_dir(tmp_path: Path) -> None:
    _write_basic_project(tmp_path)
    (tmp_path / "_handoff_metadata").mkdir()

    config = load_config(tmp_path)
    with pytest.raises(HandoffError, match="_handoff_metadata"):
        check_delivery_directory(tmp_path, config)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows directory junction test")
def test_check_rejects_windows_junction_and_skips_excluded_junction(tmp_path: Path) -> None:
    project = tmp_path / "project"
    external = tmp_path / "external"
    project.mkdir()
    external.mkdir()
    (external / "secret.txt").write_text("outside", encoding="utf-8")
    _write_basic_project(project)

    # Junction inside an excluded directory (.venv) should be pruned cleanly.
    venv_dir = project / ".venv"
    venv_dir.mkdir()
    excluded_junc = venv_dir / "linked"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(excluded_junc), str(external)],
        check=True,
        capture_output=True,
    )
    assert is_symlink_or_junction(excluded_junc)
    config = load_config(project)
    files = check_delivery_directory(project, config)
    assert all("linked" not in f.path for f in files)

    # Non-excluded junction must be rejected without following.
    bad_junc = project / "src" / "linked_ext"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(bad_junc), str(external)],
        check=True,
        capture_output=True,
    )
    assert is_symlink_or_junction(bad_junc)
    with pytest.raises(HandoffError, match="符号链接或目录联接"):
        check_delivery_directory(project, config)


def test_check_rejects_symlink_and_prunes_excluded_symlink(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_basic_project(project)
    target = tmp_path / "outside.txt"
    target.write_text("outside", encoding="utf-8")

    venv_dir = project / ".venv"
    venv_dir.mkdir()
    excluded_link = venv_dir / "python_link"
    try:
        os.symlink(target, excluded_link)
    except OSError:
        pytest.skip("Current environment does not permit creating symlinks")

    config = load_config(project)
    check_delivery_directory(project, config)

    bad_link = project / "src" / "bad_link.txt"
    os.symlink(target, bad_link)
    with pytest.raises(HandoffError, match="符号链接或目录联接"):
        check_delivery_directory(project, config)


def test_cli_init_check_default_dir_and_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["--help"]) == 0
    assert main(["--version"]) == 0
    assert main(["unknown-cmd"]) == 2

    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    assert main(["init"]) == 1
    assert main(["check"]) == 1

    (tmp_path / "README.md").write_text("hi\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    assert main(["check"]) == 0


def test_example_lab3_demo_passes_check() -> None:
    example_dir = REPO_ROOT / "examples" / "lab3-demo"
    assert main(["check", str(example_dir)]) == 0
