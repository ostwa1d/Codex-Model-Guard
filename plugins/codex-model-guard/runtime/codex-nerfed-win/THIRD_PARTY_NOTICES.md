# 第三方成果与致谢 · Third-party notices

## 直接使用或改编

感谢以下维护者与贡献者。发行包、插件缓存和检测器部署目录均随附对应的版权与许可全文。

| 项目及固定版本 | 在这里用到了什么 | 原作者及许可 |
| --- | --- | --- |
| [ModelTrace](https://github.com/xqy2006/ModelTrace/tree/9dfc8ae9e6a162b5a7f27e088bf7db7e2ecca6ab) | 原样分发 23 模型指纹库与 v6 JavaScript 评分器。中英文数字采样题面和临时分支核验方式参考其 Guard 实现。 | Copyright (c) 2026 xqy2006 · [MIT 全文](bank/LICENSE-ModelTrace.txt) |
| [codex-nerfed-win](https://github.com/tanis90/codex-nerfed-win/tree/c2901d34a0d5f619f4843c5cd273c21407a54826) | Windows 移植、会话读取、命令行检测与采样客户端。以此版本为基础修改 nerfed_win.py 和 codex_appserver.py。 | Copyright (c) 2026 tanis90 · [MIT 全文](LICENSE) |
| [is-gpt-nerfed](https://github.com/kiyoakii/is-gpt-nerfed) | 由 Windows 移植继承的检测框架、原始判定逻辑和 Codex 客户端代码。 | Copyright (c) 2026 is-gpt-nerfed contributors · [MIT 全文](LICENSE-is-gpt-nerfed.txt) |

is-gpt-nerfed 的许可核对自 [ff0d7c0](https://github.com/kiyoakii/is-gpt-nerfed/blob/ff0d7c0c8fdc8713273b6570b1ada1838eaad84c/LICENSE)。Windows 上游没有指明每个移植文件对应的原始提交，因此这里只标记核对版本。

### 题面、指纹库与评分

- [题面来源 prompts.mjs](https://github.com/xqy2006/ModelTrace/blob/9dfc8ae9e6a162b5a7f27e088bf7db7e2ecca6ab/codex-plugin/modeltrace-guard/scripts/prompts.mjs) 经 Windows 移植和本地改写后，形成两种语言、各两种表述的同类任务。目标是观察数字选择的统计偏好。题面与抽样代码位于 [codex_appserver.py](codex_appserver.py)。
- [原始指纹库](https://github.com/xqy2006/ModelTrace/blob/9dfc8ae9e6a162b5a7f27e088bf7db7e2ecca6ab/data/unified_bank.json) 与 [原始评分器](https://github.com/xqy2006/ModelTrace/blob/9dfc8ae9e6a162b5a7f27e088bf7db7e2ecca6ab/codex-plugin/modeltrace-guard/scripts/fingerprint-core.mjs) 的文件路径、提交号与 SHA-256 见 [provenance.json](bank/provenance.json)。评分器通过本地 Node.js 调用。
- 本地修改包括采样进程网络环境传递、读取历史与回复超时调整、双语题面变体、排除失败样本、只读采样参数、显式代理选项、全局概率校验、Windows 与 Apple Silicon Mac 的会话数据库定位和 Python / Node.js 适配。定时监测、50% 家族阈值、暂停与恢复、看板和 MCP 查询属于本项目的应用层设计。上游的测试结果不能直接作为本项目的准确率。
- 本项目新增代码的许可见 [LICENSE-Model-Guard.txt](LICENSE-Model-Guard.txt)。修改或再分发请一并保留适用的版权与许可声明。

## 思路与对照

感谢 [hanlinwenyuan / hlwy-ai-checker](https://github.com/hanlinwenyuan/hlwy-ai-checker) 早期用数字选择偏好检查模型一致性的工作。这项启发也见于 [ModelTrace 的致谢](https://github.com/xqy2006/ModelTrace/tree/9dfc8ae9e6a162b5a7f27e088bf7db7e2ecca6ab#致谢)。感谢 [rcell233 / llm-checker](https://github.com/rcell233/llm-checker/tree/ad098454ab2720ca5c44da9ac6870483555efd84) 提供便于对照的一键检测实现。这里列出两个项目作为方法背景与对照，本包没有从这两个项目复制代码、题面或数据。

以上署名说明成果来源。各上游项目独立维护，未表示对本项目的背书。
