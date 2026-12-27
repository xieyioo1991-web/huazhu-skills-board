# 华筑 Skills 版本看板

在 Windows 上并排核对**开发目录、GitHub `main` 和运行目录**。点击一个技能，即可查看是版本落后、文件缺失，还是同一版本下的内容发生了变化。

[下载 Windows 版](https://github.com/xieyioo1991-web/huazhu-skills-board/releases) · [构建与测试](#构建与测试) · [版本记录](CHANGELOG.md)

![华筑 Skills 版本看板的示例界面](docs/preview.png)

图中使用模拟数据。这个仓库只包含看板程序。访问实际技能、拉取请求和文件内容需要对应项目的读取权限。

## 快速开始

1. 在 Releases 的 **Assets** 中下载 `HuazhuSkills.exe`。将它放到技能目录外，双击运行。无需安装 Python。
2. 在这台电脑上使用有权限的 GitHub 账号登录。已登录 [GitHub CLI](https://cli.github.com/) 的用户可以跳过这一步。

   ```powershell
   gh auth login --hostname github.com
   ```

3. 首次打开时选择或粘贴开发目录和运行目录。可以选仓库根目录，也可以选其中的 `skills` 目录。核实程序解析出的两个路径后点击「保存并刷新」。
4. 看板从所选仓库的 `origin` 识别固定的华筑项目，读取已合并的 `main`。要显示分支和工作区状态，请使用支持 `--no-lazy-fetch` 的 [Git for Windows](https://git-scm.com/download/win)。

若两个目录都是普通文件夹，可以在本机设置 `HZS_REPOSITORY` 为已获授权的华筑项目标识（`owner/name`）。看板只接受匹配固定项目的标识。该变量不应包含令牌。

### 验证下载

下载同一版本的 `SHA256SUMS.txt`，在 EXE 所在目录运行下面的命令，并将结果与校验文件中的值对照。

```powershell
Get-FileHash -LiteralPath .\HuazhuSkills.exe -Algorithm SHA256
```

## 日常使用

| 要看什么 | 操作 |
| --- | --- |
| 本机有哪些技能 | 选「本机已有」。嵌套扩展独立显示，文件不重复计数 |
| 隐藏运行端未受管的技能 | 勾选「隐藏未受管」，可同时搜索或按状态筛选。选择「未受管」会自动取消隐藏。后台核验和提醒保持不变 |
| 版本相同但运行结果不同 | 选「同版本内容不同」，点击技能查看路径和逐行差异 |
| 正式运行端是否落后 | 选「运行端待更新」。未合并的 PR 不参与这个判断 |
| 哪些改动还在审查 | 打开「PR 列表」查看版号、检查结果、冲突和 GitHub 链接 |
| 本地 Git 提交与磁盘文件有何差别 | 在「文件差异」中选择「开发端 HEAD → 开发端文件」或「运行端 HEAD → 运行端文件」 |
| 哪些本机文件没有计入正式差异 | 选择「本机保留项」，打开技能的「核验依据」查看保留路径和排除项 |
| 希望持续查看 | 使用置顶悬浮窗，或关闭主窗口后在托盘监控。右键托盘可退出 |

- 用 **Ctrl+F** 查找技能、版本或 PR，用 **F5** 联网并重新计算文件指纹。
- 本机每 10 秒扫描一次，复用属性未变的文件指纹。默认每 5 分钟联网，检查间隔和十类提醒可在设置中调整。
- 文本支持逐行比较，二进制资源及超过 2 MB 的文件展示大小和内容指纹。虚拟环境、缓存和机器配置分开处理，正式清单中的同名资源仍参与比较。
- 只读核对，不自动安装、同步、提交或推送。可以复制给 Codex 的核查提示词，是否执行由使用者决定。

### 如何理解绿色状态

「与 main 一致」表示该端磁盘上的正式文件与 GitHub 主线逐项相同。如果运行端按技能单独安装，本地 Git 的当前提交（HEAD）可能仍停在旧版本。详情中的「核验依据」会列出相对 HEAD 的差异数量。仅在本地有对应 Git 对象时才能查看 HEAD 的文本内容。

建筑平面安装器生成的四个字体副本、电气施工图的旧编译缓存等本机文件单独列出。正式字体和模板始终按内容核对。只要主线或本地 HEAD 跟踪了某条路径，就会继续检查该文件。

电气运行端的旧版 `cad_pool/` 和 `work/` 文件可能仍由本地 HEAD 跟踪。对 main 已移除的路径，看板会核对本地 HEAD 原文和 main 历史中同一路径的内容。匹配的文件列入「核验依据 → 历史保留」，原始字节差异仍可在「运行端 HEAD → 运行端文件」查看。

历史核对只用运行仓库中已有的 Git 对象，从本次 main 快照沿第一父提交回查最近 128 次相关变更。仅对这些历史路径下不超过 2 MB 的 PowerShell 文本，允许将 CRLF 转为 LF 后与历史原文比较。历史不可读或内容无法匹配时，偏离 HEAD 的文件仍提示差异。开发端和 main 仍收录的文件（含 `runtime/cad-pool/`）始终按原始字节核对。

## 配置与数据

两台电脑可独立使用同一个 EXE。各自只读取本机选择的目录和 GitHub，不要求机器之间互联。

- 程序使用本机 GitHub CLI 登录，或读取现有的 `GH_TOKEN`、`GITHUB_TOKEN` 环境变量。账户需要项目内容与 PR 的读取权限。缺少检查权限时，检查结果可能显示为未知。
- 设置、文件清单、PR 摘要和通知记录保存在 `%LOCALAPPDATA%\HuazhuSkillsBoard`。请勿公开这些文件。程序不会把令牌保存到配置中。
- 可以用 `HZS_DEV_ROOT`、`HZS_RUN_ROOT` 指定首次打开时的两个目录。已保存的选择优先。用 `HZS_DATA` 可以指定独立的缓存目录。
- 断网时会显示上一次成功核实的时间。历史匹配基于已有快照与可读的本地 Git 历史，无法证明内容关系时保留待核状态。

## 构建与测试

构建环境为 64 位 Windows、Python 3.13、Git 和 PowerShell。在源码根目录运行构建脚本。脚本创建虚拟环境、执行测试、生成图标，再以 PyInstaller 打包单文件程序。

```powershell
.\build.ps1
```

程序输出到 `dist\HuazhuSkills.exe`。单独运行测试使用以下命令。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q test_board.py test_ui.py
```

测试使用临时仓库和模拟数据。要在已配置的电脑上执行实际只读核验，可运行 `HuazhuSkills.exe --verify`。核验产生的 JSON 报告和界面截图可能包含私有数据，仅供本机使用。

## 依赖

界面使用 PySide6 和 Qt，打包使用 PyInstaller。第三方组件的许可材料见 [licenses](licenses)。可从 [Qt](https://code.qt.io/cgit/qt/qtbase.git/) 和 [Qt for Python](https://code.qt.io/cgit/pyside/pyside-setup.git/) 获取对应源代码，并使用本项目的构建脚本替换兼容依赖后重新构建。
