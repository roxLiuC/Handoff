# Changelog

All notable changes to **Handoff（交付闸）** will be documented in this file.

## [0.1.0] - 2026-11-24

### Added
- **CLI 命令**：提供 `handoff init`、`handoff check`、`handoff diff`、`handoff pack`、`--help`、`--version`（支持默认当前目录 `.` 与规范退出码 `0 / 1 / 2`）。
- **配置与校验**：基于 `tomllib` 解析 `handoff.toml`，严格校验 `name`、相对路径、必需项与排除项冲突、自动排除 `handoff.toml` 与 `.handoff/`、保留名 `_handoff_metadata` 冲突，以及跨平台符号链接和 Windows 目录联接（兼容 Python 3.11/3.12）拦截。
- **快照与差异对比**：分块计算 SHA-256 哈希，生成按 POSIX 路径排序、不含本机绝对路径的 `snapshot.json`，支持 `added / modified / deleted / unchanged` 识别（忽略纯 `mtime` 变更，提示配置变化，损坏快照明确报错）。
- **原子打包与报告**：支持 `.handoff/.pack.lock` 并发锁、流式 DEFLATE 写 ZIP、1980 时间戳钳位、打包中二次哈希与链接防篡改校验、`_handoff_metadata/manifest.json` 与 `changes.md` 输出、归档完整性校验、同文件系统原子目录切换与失败自动清理。
- **工程化与质量保障**：配套 `pytest` 自动化测试、`Ruff` 检查与格式化、`.pre-commit-config.yaml`、GitHub Actions（Windows/Linux × Python 3.11/3.12 + 干净环境 wheel 验证）、自制示例 `examples/lab3-demo/` 以及完整文档。

### Known Limitations
- 仅支持本地 CLI，不包含 GUI、云端上传、历史文件恢复、增量压缩、Docker 或 PyPI 发布。
- 不依赖操作系统级文件系统快照，打包期间应避免修改源目录。
- 不追踪非必需空目录，不跟随符号链接或 Windows 目录联接。
