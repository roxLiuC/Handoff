# 贡献指南（Contributing to Handoff）

感谢你关注 **Handoff（交付闸）**！欢迎通过 Issue 反馈问题、提出改进建议，或通过 Pull Request 提交代码与文档改进。

---

## 一、开发环境准备

环境要求：

- Python `>= 3.11`（日常开发推荐使用 `3.12`）
- [`uv`](https://docs.astral.sh/uv/)（用于管理虚拟环境、锁定依赖与打包构建）
- Git

拉取代码并按锁文件同步环境：

```bash
git clone https://github.com/roxLiuC/Handoff.git
cd Handoff
uv sync --locked
```

> 请勿提交 `.venv/`、`dist/` 或 `.handoff/` 等本地运行产物，也不要在无需求的情况下改动 `uv.lock`。

---

## 二、日常检查与测试命令

提交代码前，请确保以下命令全部通过：

```bash
# 1. 代码风格检查与格式校验
uv run ruff check .
uv run ruff format --check .

# 2. 运行全部单元测试与集成测试
uv run pytest -v

# 3. 本地打包并验证 wheel 入口（可选但推荐）
uv build
```

### 配置 `pre-commit`

项目已提供 [`.pre-commit-config.yaml`](.pre-commit-config.yaml)，其中 `ruff-pre-commit` 版本与 `uv.lock` 保持严格一致。安装并启用本地提交前检查：

```bash
uv tool install pre-commit
pre-commit install
pre-commit run --all-files
```

---

## 三、开发规范与提交约定

1. **保持简洁克制**：优先使用 Python 标准库与清晰的函数/数据结构，不引入不必要的运行时第三方依赖或过度抽象。
2. **补齐对应测试**：新增功能或修复缺陷时，请在 `tests/` 中补充可复现的自动化测试（使用 `tmp_path` 隔离，平台相关测试需标明清晰的 `pytest.mark.skipif` 跳过条件）。
3. **清晰的提交历史**：每次提交聚焦一个独立且可验证的改动，推荐使用语义化前缀（如 `feat:`、`fix:`、`test:`、`docs:`、`ci:`）。
4. **Pull Request 要求**：
   - 说明变更目的与验证方式；
   - 确保 GitHub Actions 中 `test`（Windows/Linux × Python 3.11/3.12）、`lint` 和 `build` 全部通过。
5. **许可证合规**：所有贡献默认以本项目 [MIT License](LICENSE) 发布；请勿引入来历不明的受限素材或个人敏感文件。
