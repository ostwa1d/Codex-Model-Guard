# Codex Model Guard · 模型守护

**Windows 与 Apple Silicon Mac 上的 Codex 本地插件**　·　[下载 v1.3.1](https://github.com/ostwa1d/Codex-Model-Guard/releases/tag/v1.3.1)　·　[安装](#安装)　·　[题库与致谢](#题库与致谢)　·　[MIT](LICENSE)

用一张实时看板跟踪活跃对话的模型指纹。查看最像的模型、Sol 和 Astra 的家族概率，按对话查日志，选择仅记录异常或在下一个同步钩子暂停。深浅色跟随系统，适合常驻 Codex 侧栏。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/dashboard-dark.png">
  <img src="docs/dashboard-light.png" alt="两条模拟对话的检测结果，分别展示最像的模型、家族概率、暂停与继续操作">
</picture>

*预览使用模拟数据。[深色预览](docs/dashboard-dark.png) · [浅色预览](docs/dashboard-light.png)*

> **先了解成本与边界**
>
> 每次主动检测会通过已登录的 Codex 发起 3 个临时分支请求，消耗账户额度。多个对话分别计算。分支可能携带所选对话的历史上下文，适用当前模型提供方的处理规则。只安装插件、打开看板或查询已有记录不会启动采样。
>
> 统计相似度不能验证真实后端。模型更新、系统提示、上下文和未收录模型都可能影响结果。重要工作建议先用「仅记录」观察。项目由社区独立维护。

## 题库与致谢

这些工具背后有一条清晰的研究和工程传承。感谢作者们把方法、样本和实现公开，让其他人能够检查结果并继续改进。

- **[hanlinwenyuan · hlwy-ai-checker](https://github.com/hanlinwenyuan/hlwy-ai-checker)** 早期用模型选择数字时的偏好检查渠道一致性，为这种检测方法提供了启发。
- **[xqy2006 · ModelTrace](https://github.com/xqy2006/ModelTrace)** 提供中英文采样题面的基础、参考指纹库与 v6 评分器。这里的模型概率来自这套方法。
- **[kiyoakii · is-gpt-nerfed](https://github.com/kiyoakii/is-gpt-nerfed)** 提供检测框架、判断逻辑和 Codex 客户端实现。
- **[tanis90 · codex-nerfed-win](https://github.com/tanis90/codex-nerfed-win)** 完成 Windows 移植。随包检测器在此基础上改编。
- **[rcell233 · llm-checker](https://github.com/rcell233/llm-checker)** 提供可对照的一键检测实现。

[查看第三方来源、改编范围、固定版本与完整许可](plugins/codex-model-guard/runtime/codex-nerfed-win/THIRD_PARTY_NOTICES.md) · [查看题面、评分器和指纹库校验值](plugins/codex-model-guard/runtime/codex-nerfed-win/bank/provenance.json)

## 日常使用

在 Codex 的本地对话里选择「模型守护」，或输入 `$codex-model-guard:guard-console`。可直接使用这些指令。

- 打开模型守护实时看板。
- 看一下有哪些对话已经暂停，哪些只是请求暂停。
- 按对话标题筛选最近十条检测记录，告诉我最近一次异常和恢复时间。

[打开实时看板](http://127.0.0.1:18427/) 可以调整全局及单个对话的处理策略、扫描间隔和暂停后复查间隔，手动重测、暂停或继续。看板可见时每秒同步一次本机状态，右上角显示最近一次成功同步的时间。查看状态和日志只读取已有结果，不另做指纹探测。

### 活跃对话

顶部可切换「全部」「进行中」「已停止」。桌面表头与列表左右对称，滚动时保留表头。窄屏把列名放回每条对话，两个状态仍然并排。Sol 与 Astra 的细条和数值分别表示各自的置信度，无有效样本时不会伪造百分比。操作按钮在右侧上下排列，上方重新检测，下方根据当前轮次显示暂停、撤回或继续。已停止的对话只提供重新检测。

**如何理解「最像」**　这一行给出库内概率最高的单个模型。例如 GPT-6.3 Astra 为 60%，另一版 Astra 为 15%，家族总分就是 75%。当库外概率高于任何单个候选时，看板会分别显示「库外概率」与「库内最像」。无有效分数时不会用选定模型冒充检测结果。

### 状态怎么读

| 观察项 | 规则 |
| --- | --- |
| 对话列表 | 显示当前活跃的用户主对话，以及已停止且最后一次检测距今不足 1 小时的对话。过期后仍可查询保留的日志。 |
| 检测范围 | 只自动扫描选用 Sol 或 Astra 的活跃主对话。已停止的对话可手动重测，不会因此向原对话发消息。 |
| 指纹结果 | Sol 或 Astra 其中一个置信度达到 50% 就符合。两者都低于 50% 判异常。统计指纹无法证明后台模型的真实身份。 |
| 等待重试 | 缺少样本或检测失败时保留原暂停状态，活跃对话按 2、5、10 分钟退避重试，不超过当前配置间隔。 |
| 自动暂停 | 异常后按有效策略请求暂停。随后在支持的同步钩子处等待。只有收到等待确认才显示已暂停。自动暂停在复查符合后放行。 |
| 手动暂停 | 只影响当前轮次，需手动继续。手动操作不改变今后的异常处理策略。 |
| 时间 | 常规默认 30 分钟，暂停默认 10 分钟。调度器每分钟核对一次，到期才采样。排队、电脑休眠及采样耗时会影响实际时间。 |

## 从旧版升级

**Windows**　先运行 `.\Install.ps1` 更新插件，再运行 `.\Service.ps1 Update` 同步现有后台文件。更新程序只替换能识别的旧版文件，保留备份，检测中会跳过服务升级。更新时会重启正在运行的本机看板。浏览器中已有的旧版看板需要刷新。默认保留已信任的两个钩子定义和全部用户设置。

本机旧技能的守护路径继续使用 `~/.codex/skills/codex-model-guard/scripts`，其独立新版检测器放在 `~/.codex/model-guard/detector-v6`。原版独立技能的 Git 仓库不变。新部署的守护服务则使用 `~/.codex/model-guard/runtime` 中的配套文件。

**Apple Silicon Mac**　在新版解压目录执行 `sh install.sh` 更新插件，再执行 `sh service.sh update` 更新已安装的后台。更新期间保留扫描开关、设置与当前暂停记录。检测进行中时请等本次完成。保持安装时的 Python 路径和 CODEX_HOME 不变，更新后检查两个钩子的路径与信任状态。

## 检测超时和部分样本

从 1.3.1 起，开始采样前最多等待 60 秒读取历史轮次。三个临时分支准备就绪后，留给模型的时间为 300 秒，包含客户端内部的连接重试。独立检测进程总时限为 600 秒。一次检测仍只创建三个采样请求，不会为补齐样本另开新对话。

展开日志可查看有效样本数、总分支数、耗时、使用的网络配置以及超时、服务端拒绝、限流等原因。仅使用通过校验的样本，失败分支不计分。整组没有可用分数时保持原有暂停状态。若检测期间已切换轮次，只保留诊断信息。历史记录能关联到原始检测文件时，自动补充显示失败原因，原文件保持不变。

Windows 的计划任务可能没有继承终端的代理环境。OpenAI 采样子进程优先沿用已有代理环境。缺失时，只在系统已明确启用本地 HTTP 代理、未配置 PAC、未排除对应域名时复用本地代理。不会扫描端口、改写系统代理或更换模型提供方。其他提供方和 macOS 继续使用原有网络环境。

## 题库与判断

本版对照 [codex-nerfed-win](https://github.com/tanis90/codex-nerfed-win)、[llm-checker](https://github.com/rcell233/llm-checker) 和 [ModelTrace](https://github.com/xqy2006/ModelTrace/tree/9dfc8ae9e6a162b5a7f27e088bf7db7e2ecca6ab) 的公开版本。采用 ModelTrace 2026 年 12 月 23 日的 23 模型指纹库与同版 v6 评分器。通过本机 Node.js 执行离线评分，输入只包含本次临时分支的回答与期望长度。版本、许可和 SHA-256 记录在 `bank/provenance.json`。

采样仍为每次三个临时分支，从四种中英文题面中不重复抽取三个，每次选 292 至 332 个 1 至 355 之间的整数。保留相同的任务分布，不混入未校准的推理题。对 Sol、Astra 两个家族分别汇总不同版本的全局概率。库外概率不会重新分摊到已知模型。只要有有效分数，两家族都低于 50% 就按异常处理，库外概率较高也可能触发自动暂停。无有效分数时保持原对话状态，活跃对话会重试。已停止的对话只允许手动重试。历史记录保留当时的分数和操作。

## 安装

下载对应的 ZIP 并完整解压，在解压目录运行命令。两个平台都需要已登录且支持 `codex plugin` 的 Codex CLI、Python 3.10+ 和 Node.js 20+。先在 Codex 打开一次本地对话，确保本机的会话数据库已初始化。日常使用无需额外 Python 包。已使用旧版的电脑请先看[升级步骤](#从旧版升级)。

| 平台 | 安装包 | 后台调度 |
| --- | --- | --- |
| Windows x64 | [Windows.zip](https://github.com/ostwa1d/Codex-Model-Guard/releases/download/v1.3.1/Codex-Model-Guard-1.3.1-Windows.zip) | 当前用户的 Windows 计划任务 |
| Apple Silicon Mac | [macOS-arm64.zip](https://github.com/ostwa1d/Codex-Model-Guard/releases/download/v1.3.1/Codex-Model-Guard-1.3.1-macOS-arm64.zip) | 图形登录用户的两个 LaunchAgent |

[SHA-256 校验值](https://github.com/ostwa1d/Codex-Model-Guard/releases/download/v1.3.1/SHA256SUMS.txt) 可与 PowerShell 的 `Get-FileHash` 或 macOS 的 `shasum -a 256` 对照。发行包只含源文件、题库和脚本，未提供签名或公证的安装程序。

### Windows

使用 PowerShell。请确保 `python.exe` 和 `pythonw.exe` 来自同一安装目录，任务计划程序可用。定时服务使用当前用户的 `%USERPROFILE%\.codex`。

```powershell
.\Install.ps1
.\Service.ps1 Status
```

### Apple Silicon Mac

在原生 ARM64 终端运行，无需 sudo。使用能长期保留的原生 `python3` 与 `node`，确保 `codex` 在 PATH 中可用。以下三项架构检查都应输出 `arm64`。

```sh
uname -m
python3 -c 'import platform; print(platform.machine())'
node -p process.arch
sh install.sh
sh service.sh status
```

请用包内的 `install.sh` 注册插件。它会为 Mac 生成使用本机 Python 绝对路径的 MCP 入口。直接从仓库根目录注册市场会使用 Windows 默认命令。若使用自定义 `CODEX_HOME`，安装、日常操作及卸载时应指向同一目录。Mac 上的后台任务写入 `~/Library/LaunchAgents`，用户登录后由 launchd 加载，注销或电脑睡眠期间无法按时采样。

### 首次启用自动检测

上述安装只注册插件。两个安装器都会校验文件并将本地插件源复制到 `~/.codex/model-guard/plugin-source`。若新对话中未显示入口，重启 Codex 后可检查已安装的插件。解压目录可移动，建议保留以便维护。

**启用后台后，每次检测会按对话消耗账户额度。** 确认需要自动检测时，在对应平台运行下列命令。新部署的文件位于 `~/.codex/model-guard/runtime`，已有的 Windows 独立技能沿用原路径。

| 平台 | 首次启用 | 检查运行状态 |
| --- | --- | --- |
| Windows | `.\Service.ps1 Install` | `.\Service.ps1 Status` |
| Mac | `sh service.sh install` | `sh service.sh status` |

在 Codex 中审核 `PreModelRequest` 与 `PreToolUse`，仅信任这两项指向本机守护目录的 `guard.py hook` 定义。安装器不会授予信任。打开[实时看板](http://127.0.0.1:18427/) 查看上次调度、检测结果与暂停状态。打开或关闭 Codex 窗口不会切换后台扫描开关。

**暂停的边界**　守护等待下一次匹配的同步钩子，按对话、轮次和本次服务启动标识隔离。点击暂停后先显示请求状态，收到钩子确认才显示已暂停。自动暂停遇到合格样本后解除，手动暂停只由手动继续或停用守护解除。等待中检测失败会重试。正在执行的命令与已发出的请求无法撤回。

单次等待上限为 6 小时。超时后保留暂停请求，工具钩子返回拒绝，模型请求钩子仅返回诊断消息。未授予信任、客户端提前终止钩子或没有下一个检查点时，无法保证阻止后续输出。参见 [Codex 钩子文档](https://learn.chatgpt.com/docs/hooks)。

## 维护与卸载

| Windows PowerShell | Mac 终端 | 作用 |
| --- | --- | --- |
| `.\Service.ps1 Status` | `sh service.sh status` | 查看任务、钩子与扫描状态，不发起探测 |
| `.\Service.ps1 Panel` | `sh service.sh panel` | 启动已部署服务的本地看板 |
| `.\Service.ps1 Stop` | `sh service.sh stop` | 关闭后台扫描并解除守护等待，保留看板与记录 |
| `.\Service.ps1 Start` | `sh service.sh start` | 重新启用已有的扫描任务 |
| `.\Service.ps1 Remove` | `sh service.sh remove` | 停用守护，移除两项后台任务和对应钩子，保留记录 |
| `.\Uninstall.ps1` | `sh uninstall.sh` | 卸载插件和本地市场注册，保留后台服务、记录和本机源码 |

完整停用时先移除服务，再卸载插件。仅在插件管理中禁用或移除入口时，已有的后台监测仍会按原计划运行。

## 隐私与本机访问

- 看板只监听 `127.0.0.1:18427`。写操作检查来源和页面密钥。本机能访问该端口的其他进程也能获取看板内容，包括对话标题。请在可信的个人电脑上使用，不要将端口转发到外网。
- 主动采样请求创建临时、只读的分支，要求模型仅返回数字，并拒绝服务端发来的工具审批请求。请先了解提供方对历史上下文和费用的处理方式。评分在本机完成。定时检测遵循上面的代理规则，不自动探测本机代理端口。
- 本地检测器会保存探测回答、会话标识、工作路径、模型和诊断记录。列表保留 1 小时仅指显示窗口，磁盘记录不会随之删除。卸载后仍保留本机记录。提交问题时请勿直接上传日志、数据库、控制密钥或个人对话截图。

## 实现与数据范围

本地插件市场为 `model-guard-local`，插件标识为 `codex-model-guard@model-guard-local`。

- `guard_status` 返回看板可达性、守护开关、上次调度、有效间隔与汇总数量。
- `guard_conversations` 通过可选的 `query` 按标题筛选，分别显示执行和检测状态，最多返回 100 行。
- `guard_log` 通过可选的 `query` 和 `limit` 筛选看板保留的近期记录，默认 10 条，最多 50 条，最新在前。
- 三个工具按需读取本机回环接口，无法改设置或触发重测，不读取面板控制密钥。调用明细工具会把相应对话标题与检测信息带入当前 Codex 对话。查询总览不返回标题。
- 本包没有附带用户的会话、原始采样结果、登录信息、设置或信任记录。运行时数据由本机保存在 `~/.codex/model-guard` 和 `~/.codex/nerfed-win`。
- 守护脚本和网页位于 `plugins/codex-model-guard/runtime/codex-model-guard/scripts`。运行目录和插件缓存分开。安装程序只自动替换可识别的旧版文件，遇到未识别的本地修改会停止。
- 本地市场结构参见 [OpenAI 插件打包文档](https://developers.openai.com/plugins/build/plugins)。项目在 GitHub 发布源码、Windows 和 macOS ARM64 安装包，需通过本地市场安装。

## 测试与验证

[GitHub Actions](https://github.com/ostwa1d/Codex-Model-Guard/actions/workflows/checks.yml) 在 Windows x64、macOS 15 ARM64、macOS 26 ARM64 上校验原生架构，构建两个发行包，并从对应包解压后运行安装检查。Windows 使用临时目录验证插件安装、后台文件部署和插件卸载，Mac 在临时用户目录中验证插件、MCP、LaunchAgent 注册、启停、更新与移除。

在仓库根目录运行以下测试，Mac 上将 `python` 换为 `python3`。包含 20 轮离线回归、连接延迟与部分样本测试、进程间暂停与恢复测试，以及真实 Codex CLI 连接回环地址的模拟模型。CLI 测试使用临时用户目录、空账户和专用测试钩子，检查实际的模型请求、工具调用等待与放行顺序。测试不使用付费模型，也不覆盖已登录桌面客户端的所有行为。

```sh
python -I -B -X utf8 tests/review.py
python -I -B -X utf8 tests/test_sampling.py -v
python -I -B -X utf8 tests/test_hold.py -v
python -I -B -X utf8 tests/test_codex.py
```

另可运行 `python -B -X utf8 tests/test_layout.py` 检查明暗模式、窄屏、宽屏、动态内容尺寸和一秒刷新。此测试需 Playwright，Windows 使用 Edge，Mac 使用 Playwright 的 Chromium headless shell。测试环境所用版本与命令见 [Actions 配置](https://github.com/ostwa1d/Codex-Model-Guard/blob/main/.github/workflows/checks.yml)。

## 开发与分发

脚本、看板与离线测试都包含在仓库中。修改插件文件后，先暂存需要分发的文件，再运行 `python -I -B -X utf8 tests/update_manifest.py` 重建安装清单。用 `python -I -B -X utf8 tests/review.py` 做离线验证。可在临时 `CODEX_HOME` 下执行 `.\Service.ps1 Stage` 或 `sh service.sh stage` 测试部署，这一步不会注册计划任务或钩子。清单校验用于检查文件一致性，不能证明下载来源可信。

本项目新增代码采用 [MIT 许可](LICENSE)。随包分发的各上游成果保留各自的版权与许可。重新打包时请保留 [第三方声明与许可文件](plugins/codex-model-guard/runtime/codex-nerfed-win/THIRD_PARTY_NOTICES.md)。提交新题库时请注明原始项目、作者、许可证、来源版本、改动和校准依据。
