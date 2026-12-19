# Handoff（交付闸）

面向课程作业、实验报告与项目材料提交场景的本地 Python 命令行工具：在交付前自动核验必需文件与目录、排除虚拟环境与临时噪声、基于 SHA-256 文件快照对比变更，并原子生成可核查的完整 ZIP 交付包、文件清单与变更报告。

- **零运行时第三方依赖**：仅使用 Python 标准库（Python `>= 3.11`，推荐 `3.12`）。
- **只读源目录**：绝不修改源文件，不覆盖历史成功交付。
- **失败不污染基准**：打包期间检测文件变更或发生异常时自动清理临时目录，保留上一次成功交付基准。
- **v0.1.0 范围边界**：仅提供本地 CLI；不包含 GUI、云端上传、历史文件恢复、增量压缩、插件系统、数据库、Docker 容器化或 PyPI 发布。

---

## 一、安装

### 1. 从本地构建的 Wheel 安装（推荐用于独立使用）

```bash
uv build
uv venv --python 3.12 .venv-install
uv pip install --python .venv-install dist/handoff-0.1.0-py3-none-any.whl
```

安装完成后即可运行 `handoff --version` 和 `handoff --help`。

### 2. 开发环境安装（使用 `uv` 与锁文件复现）

```bash
git clone https://github.com/roxLiuC/Handoff.git
cd Handoff
uv sync --locked
uv run handoff --version
```

---

## 二、快速开始

```bash
# 1. 在目标目录生成示例配置 handoff.toml（已有配置时拒绝覆盖）
uv run handoff init ./my-submission

# 2. 按配置编辑 handoff.toml 后，执行交付前检查（不生成交付）
uv run handoff check ./my-submission

# 3. 对比当前文件与最近一次成功交付的差异（不修改基准）
uv run handoff diff ./my-submission

# 4. 检查、扫描、对比、打包并原子保存正式交付记录
uv run handoff pack ./my-submission
```

> 所有子命令的 `[目录]` 参数均可省略，默认作用于当前工作目录 `.`。

---

## 三、命令行参考

| 命令 | 说明 |
| :--- | :--- |
| `handoff init [目录]` | 在目录中创建示例 `handoff.toml`；若已存在则拒绝覆盖并报错。 |
| `handoff check [目录]` | 校验 `handoff.toml`、目录与文件可读性、必需文件/目录及保留名冲突，不写入 `.handoff/`。 |
| `handoff diff [目录]` | 计算当前待打包文件的 SHA-256，与最近一次成功交付快照对比；无历史时提示首次交付并将全部文件计为新增。 |
| `handoff pack [目录]` | 执行完整 9 步流程：校验配置 → 加锁 → 扫描与哈希 → 对比差异 → 流式写 ZIP 并二次校验哈希 → 校验归档完整性 → 写入快照与报告 → 原子提交正式交付目录。 |
| `handoff --help` / `handoff --version` | 查看帮助信息或当前版本号。 |

### 退出码约定

- `0`：执行成功（`diff` 发现变更仍返回 `0`）。
- `1`：配置错误、检查未通过、权限/符号链接错误、快照损坏或打包失败（输出可读原因，默认不打印 Python traceback）。
- `2`：命令行参数或用法错误。

---

## 四、配置文件（`handoff.toml`）

在交付根目录放置 `handoff.toml`，示例如下（详见 [`examples/lab3-demo/handoff.toml`](examples/lab3-demo/handoff.toml)）：

```toml
name = "实验三"

[required]
files = ["报告.pdf"]
directories = ["src", "screenshots"]

[exclude]
directories = [".git", ".venv", "__pycache__"]
patterns = ["*.pyc", "*.tmp", "~$*"]
```

### 配置与扫描规则

1. **名称校验**：`name` 用于生成 `<name>.zip`，禁止空值、首尾空白、路径分隔符、控制字符、非法文件名字符及 Windows 保留设备名（如 `CON`、`NUL`、`COM1`）。
2. **必需项规则**：
   - `required.files` 与 `required.directories` 使用相对交付根目录的精确路径，拒绝绝对路径、盘符路径以及包含 `.` / `..` 的越界路径。
   - 必需路径按 `os.walk` 遍历到的真实文件名大小写精确比对（保证 `check`、快照和 ZIP 内部路径跨平台一致）。
   - 每个 `required.directories` 必须存在且**至少包含一个最终会被打包的文件**（空目录或目录内文件全部被排除均报错）。
   - 最终可打包文件总数为 `0` 时，`check` 和 `pack` 均会报错，避免交付空壳归档。
3. **排除规则**：
   - 自动排除根目录的 `handoff.toml` 与 `.handoff/`。
   - `exclude.directories` 按目录名匹配，在任意目录深度生效，且在扫描时先剪枝（因此 `.venv` 等已排除目录内的符号链接不会误报错）。
   - `exclude.patterns` 对文件名使用 `fnmatchcase` 匹配，**大小写敏感**（Windows 用户请注意 `*.tmp` 不会匹配 `KEEP.TMP`）；不实现完整 `.gitignore` 语法，也不自动读取 `.gitignore`。
   - 若必需项落在排除目录或匹配排除规则，将直接报配置错误。
4. **安全与可读性**：
   - 未排除路径中遇到符号链接或 Windows 目录联接（兼容 Python 3.11/3.12）时直接报错，不跟随。
   - 扫描或读取过程中的权限错误必须显式报错，绝不静默跳过。
   - 源根目录若存在与工具元数据同名的 `_handoff_metadata` 文件或目录，明确报错。

---

## 五、交付结构、快照语义与可靠性

### 交付目录结构

每次成功的 `handoff pack` 在源目录生成（不覆盖历史交付）：

```text
.handoff/
  deliveries/
    <YYYYMMDDTHHMMSSffffffZ>-<8位随机hex>/
      <name>.zip
      snapshot.json
      changes.md
```

ZIP 归档内部结构：
- 保持源文件相对目录结构（统一使用 `/` 分隔符、DEFLATE 压缩）。
- 工具生成的元数据统一放在 `_handoff_metadata/` 下：
  - `_handoff_metadata/manifest.json`（交付信息、文件总数、总字节数及排序后的 `path / size / sha256` 清单）
  - `_handoff_metadata/changes.md`（与交付目录同内容的变更报告）

### 快照含义与差异规则

- `snapshot.json` 记录 `schema_version`、`delivery_id`、UTC `created_at`、当次配置副本以及按 POSIX 相对路径排序的文件列表（`path / size / sha256`），**不保存本机绝对路径**。
- **快照只保存元数据与校验哈希，不保存文件内容备份，也不具备从快照恢复历史源文件的功能**。
- 比较规则：路径新增为 `added`；路径消失为 `deleted`；路径相同且 SHA-256 不同为 `modified`；仅修改时间（`mtime`）变化判为 `unchanged`；改名按删除 + 新增处理；配置变化会在 `diff` 输出和 `changes.md` 中提示。
- 若最近一次正式交付的 `snapshot.json` 损坏/缺失或其 `<name>.zip` 缺失，工具会明确报错，绝不静默回退或当作首次交付。
- 相对上次基准无文件内容变更时，`pack` 仍正常生成新交付记录并在 `changes.md` 标明“无文件变更”。

### 并发锁与失败清理

- 仅在配置校验通过后创建 `.handoff/.pack.lock`（以 `O_CREAT | O_EXCL` 原子加锁，记录 PID 与 UTC 时间）。若前一次任务因强制终止遗留锁文件，请确认当前无运行中的 `handoff pack` 后手动删除 `.handoff/.pack.lock`。
- 打包过程先在同文件系统的 `.handoff/.tmp-<delivery_id>` 中流式写入 ZIP，边写边复核符号链接状态与 SHA-256，校验 `ZipFile.testzip()` 和条目完整性后，再原子重命名为 `.handoff/deliveries/<delivery_id>`。
- 正常失败时自动清理临时目录；异常中断遗留的 `.tmp-*` 目录在后续基准扫描中会被自动忽略。

---

## 六、完整验收演示（使用自制示例 `examples/lab3-demo`）

以下演示在临时副本中执行，不会污染仓库内的 `examples/lab3-demo/`（PowerShell 示例，Linux/macOS 可用对应 `cp` / `rm` 命令）：

```powershell
# 准备临时演示目录
$demo = Join-Path $env:TEMP "handoff-demo"
Remove-Item -Recurse -Force $demo -ErrorAction SilentlyContinue
Copy-Item -Recurse examples\lab3-demo $demo

# 1. 模拟缺少必需截图：check 报错（退出码 1）
Remove-Item "$demo\screenshots\result.png"
uv run handoff check $demo

# 2. 补齐截图并完成首次打包
Copy-Item examples\lab3-demo\screenshots\result.png "$demo\screenshots\result.png"
uv run handoff pack $demo

# 3. 修改报告、新增文件、删除旧文件，先 diff 查看变化再进行第二次打包
Add-Content -Path "$demo\报告.pdf" -Value "`n% revision 2"
Set-Content -Path "$demo\src\analysis.py" -Value "print('analysis')" -Encoding UTF8
Remove-Item "$demo\src\main.py"
uv run handoff diff $demo
uv run handoff pack $demo

# 4. 查看最新交付的变更报告，并校验 ZIP 归档内容
$latest = Get-ChildItem "$demo\.handoff\deliveries" | Sort-Object Name | Select-Object -Last 1
Get-Content "$($latest.FullName)\changes.md" -Encoding UTF8
python -c "import zipfile, pathlib; z = zipfile.ZipFile(r'$($latest.FullName)\实验三.zip'); print(z.namelist()); assert z.testzip() is None"
```

---

## 七、开发与测试

### 1. 运行自动化测试与质量检查

```bash
# 按锁文件同步开发环境（禁止静默更新 uv.lock）
uv sync --locked

# 运行全部自动化测试
uv run pytest -v

# 运行静态检查与代码格式检查
uv run ruff check .
uv run ruff format --check .

# 运行 pre-commit 全量检查（与 uv.lock 中 Ruff 版本精确对齐）
uvx pre-commit run --all-files

# 构建 wheel 与 sdist
uv build
```

### 2. 测试覆盖范围与已知不足

- **已覆盖的核心与边界场景**（`tests/` 下 4 个测试文件，共 49 条用例）：
  - 配置初始化与严格校验（拒绝覆盖、越界/绝对路径、Windows 保留名、未知字段、必需项与排除项冲突、大小写精确比对、零可打包文件拦截）。
  - 扫描与安全边界（排除剪枝顺序、`_handoff_metadata` 保留名冲突、符号链接与 Windows 目录联接兼容 Python 3.11/3.12、读取与目录权限报错）。
  - 分块 SHA-256、快照校验与差异对比（空文件、多块大文件、中文/空格路径、微秒级交付 ID 排序、忽略纯 `mtime` 变更、改名识别、配置变更提示、损坏快照与缺失归档拦截、忽略残留 `.tmp-*`）。
  - 原子打包与失败恢复（连续两次交付、无变更重打、1980 年时间戳钳位、打包中文件修改/删除/替换链接中止、写入与重命名失败清理并保留原基准、`.pack.lock` 并发锁、CLI 子进程端到端验收与 ZIP 逐字节校验）。
- **测试已知不足**：
  - Windows 非开发者模式下默认无权创建符号链接，2 条符号链接用例在本地 Windows 按平台条件跳过，在 GitHub Actions `ubuntu-latest` CI 中实际执行；POSIX `chmod 000` 权限测试同样在 `ubuntu-latest` CI 中执行。
  - 当前未包含超大规模目录（如数万文件或 GB 级大文件）的性能基准测试。

---

## 八、已知限制

1. **非操作系统级快照**：工具不依赖文件系统快照（如 ZFS/Btrfs/VSS）。打包期间应避免编辑源目录；工具能检测到已扫描文件的内容修改、删除或符号链接替换并中止打包，但不保证检测到打包过程中新创建的文件。
2. **不追踪空目录**：快照与 ZIP 仅追踪常规文件，非必需空目录不会作为独立条目进入快照或归档。
3. **不支持链接**：v0.1.0 遇到未排除的符号链接或 Windows 目录联接会报错退出，不支持跟随或打包链接本身。
4. **ZIP 时间戳下限**：受 ZIP 格式限制，早于 `1980-01-01` 的文件修改时间在写入 ZIP 时会被钳位到 `1980-01-01 00:00:00`。
5. **非完整 `.gitignore` 语法**：排除规则仅支持按目录名匹配（任意深度）和按文件名大小写敏感通配符（`fnmatchcase`），不支持否定规则或路径通配符。

---

## 九、许可证与依赖/素材合规核查

本项目采用 **MIT License**（见 [`LICENSE`](LICENSE)）。

| 类别 | 组件 / 素材 | 版本（锁文件 / 固定版本） | 许可证 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| 运行时依赖 | 无（仅 Python 标准库） | Python `>= 3.11` | PSF License | 无第三方运行时依赖 |
| 构建后端 | `hatchling` | `>= 1.27.0, < 2` | MIT | 仅打包构建阶段使用 |
| 开发依赖 | `pytest` | `8.4.2` | MIT | 单元测试 |
| 开发依赖 | `ruff` | `0.17.6` | MIT | 代码检查与格式化 |
| 传递开发依赖 | `pluggy` / `iniconfig` / `packaging` / `pygments` / `colorama` | 见 `uv.lock` | MIT / Apache-2.0 OR BSD-2-Clause / BSD-2-Clause / BSD-3-Clause | 均为宽松开源许可证，与 MIT 兼容 |
| CI & Pre-commit | `actions/checkout` / `astral-sh/setup-uv` / `pre-commit-hooks` / `ruff-pre-commit` | `v6.0.3` / `v8.3.2` (`uv 0.12.19`) / `v6.0.0` / `v0.17.6` | MIT | 均已固定版本，无浮动 `latest` |
| 示例素材 | `examples/lab3-demo/` | 自制合成 | MIT | 脚本生成的最小合成 PDF/PNG/Python 文件，不含任何个人或敏感数据 |

---

## 十、Coding Agent 使用与核查说明

本项目在设计与开发过程中使用了 Coding Agent 辅助完成方案评审、模块实现、单元测试编写、CI 配置与文档撰写。

### 已由工具执行的自动化与命令核查

- 使用 `uv sync --locked` 锁定并验证可复现依赖环境（Python 3.12.14）。
- 运行 `uv run ruff check .`、`uv run ruff format --check .` 与 `uvx pre-commit run --all-files`（全部通过）。
- 运行 `uv run pytest -v`（覆盖配置校验、大小写规则、Windows 目录联接、分块 SHA-256、损坏快照拦截、连续打包、打包中修改/删除/锁冲突失败回滚及 CLI 子进程端到端流程）。
- 运行 `uv build` 构建 wheel 与 sdist，并在独立干净虚拟环境中安装 wheel 验证 `handoff` 入口命令。
- 在临时副本上完整执行“缺截图检查失败 → 补齐首次打包 → 修改/新增/删除后二次打包 → 校验 `changes.md` 与 ZIP 逐字节一致”验收演示。
- 在 GitHub Actions 中完成 `ubuntu-latest` / `windows-latest` × Python `3.11` / `3.12` 测试、`Ruff` 检查与干净环境 wheel 验证。

### 待项目所有者亲自完成的核查（需人工确认）

- [ ] 通读 `src/handoff/` 各模块代码与 `tests/` 测试用例，确认能够独立解释配置校验、扫描剪枝顺序、二次哈希防篡改及原子重命名提交的设计逻辑。
- [ ] 在自己的终端按本 README“快速开始”与“完整验收演示”手动复现一次，确认示例体验符合预期。
- [ ] 在 GitHub 仓库查看 GitHub Actions（Windows + Linux × Python 3.11 / 3.12）运行记录，确认所有 Job 均为绿色通过。
- [ ] 确认 `LICENSE`、`pyproject.toml` 作者信息、`README.md` 内容无误后，在 GitHub 发布 `v0.1.0` Release（附 `CHANGELOG.md` 说明及构建产物）。
