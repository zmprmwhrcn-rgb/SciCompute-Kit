# SciCompute-Kit

**面向科研计算的 Agent 协作工具包 | Scientific Computing Toolkit for AI-Assisted Research**

SciCompute-Kit 面向材料、化学与分子模拟研究，将科研计算中常用的环境检查、项目组织、模型与方法确认、小试、计算管理、结果分析和归档接续整理为可复用的工作流程与 Python 工具。

它既可以交给 AI Agent 作为科研计算协作入口，也可以由研究者直接运行。项目的目标是降低入门与反复操作成本，提高实际计算的可追溯性，而不是替代专业求解器或研究者对科学问题的判断。

> 当前版本：v0.1 试用版。核心脚本已在 Windows + Python 3.13 环境完成 46 项自动化测试，并通过独立目录试用；不是跨平台或所有科研软件的完整认证。

## 主要功能

| 模块 | 功能 |
| --- | --- |
| 环境检查 | 识别 CPU、内存、存储、GPU、Python 和候选求解器；明确发现路径与实际可运行的区别 |
| 项目管理 | 初始化研究目录和协作记录，管理任务、输入版本、资源及验收条件 |
| 计算执行 | 对获准任务进行独立目录运行、资源预约、监控、温和停止及校验；单张 NVIDIA OpenCL GPU 的显存预留 |
| 求解器适配 | PySCF 单点与梯度、OpenMM 显式平台分子动力学小试，以及独立输出检查 |
| 结果分析 | 能量差/吸附能及单位换算、普通 XYZ 原子间距、CSV 时间序列描述统计 |
| 归档与接续 | 保留输入哈希、日志、结果及失败证据，生成可核验归档，避免重复计算 |
| 教学示例 | 通过三个合成已知答案示例学习基本分析，使用纯 Python 即可尝试 |

## 如何使用

### A. 交给 AI Agent（推荐）

下载或克隆此仓库，在自己的科研项目中打开 Agent，将工具包的位置告诉它，并请它先读取 [AGENTS.md](AGENTS.md)。例如：

- “请使用 SciCompute-Kit 检查我的计算环境，并给出最小可行的试算方案。”
- “接手我的已有科研计算项目，先核实日志、已有进程和进度，不要重复提交任务。”
- “使用 SciCompute-Kit 检查能量、参考态和单位，并计算吸附能，保留原始数据来源。”

在已有项目中可以直接使用某一项功能，不需要重走整个流程。实际研究文件保留在自己确认的工作目录中，不应放入公开代码仓库。

### B. 直接运行 Python

主体脚本仅使用 Python 标准库；请确认本机有可用的 Python。实际 PySCF/OpenMM 求解需要另行准备、验证相应软件及其依赖。

进入仓库目录，使用以下三条命令创建相邻的教学项目、检测环境并运行能量差计算。请确认目标目录是可写的新目录：

```text
python -B -X utf8 scripts/init_project.py "../research-demo"
python -B -X utf8 scripts/probe_env.py --workspace "../research-demo" --output "../research-demo/environment.json"
python -B -X utf8 scripts/analyze_data.py energy --input assets/examples/energy_demo.json --output "../research-demo/04_analysis/energy_demo_result.json"
```

第三条命令应得到能量差 **−1 eV**。该数据纯属人工构造，用于验证计算与使用方式，不是物理求解或真实研究结果。环境报告可能包含本机安装路径，不要直接公开。

## 文档导航

| 需求 | 指南 |
| --- | --- |
| 学习方法及科研协作流程 | [通用工作流](references/workflow.md) |
| 组织模型、任务及验收条件 | [任务数据契约](references/task_contract.md) |
| 运行、监控、温和停止与归档 | [运行管理](references/execution.md) |
| PySCF、OpenMM 的小试与复核 | [求解器适配](references/solver_adapters.md) |
| 能量、距离与时间序列分析 | [结果分析](references/analysis.md) |

## 项目结构

```text
SciCompute-Kit/
├── AGENTS.md            # Agent 协作入口
├── README.md            # 项目说明
├── scripts/             # 9 个通用 Python 工具
├── references/          # 工作流程与专业使用说明
├── assets/
│   ├── project_templates/  # 空白项目模板
│   └── examples/           # 三个合成教学示例
├── tests/               # 自动化测试
└── SHA256SUMS.txt       # 文件完整性清单
```

### 自检

建议在独立测试目录复现：

```text
python -B -X utf8 -m unittest discover -s tests -v
```

## 当前适用范围与后续方向

- GPU 调度目前仅验证单张 NVIDIA OpenCL GPU，显存预算为合作式预估与余量检查，不是系统强制配额；CUDA、多卡及大规模性能未经验证。
- PySCF 实际小试为中性 H₂，OpenMM 为孤立水短 MD。程序成功运行、SCF 收敛与轨迹文件完整，都不代表科学结论已获验证。
- Gaussian、ASE、ORCA、LAMMPS 等可由 Agent 配合本机真实安装的软件开展计算，但目前不提供完整专用自动适配器。后续以实际使用需求逐项扩展。
- 尚未验证跨平台兼容性、通用自动检查点恢复及大型轨迹分析。研究者需要复核理论水平、参数、软件实际版本、收敛、采样和结论适用范围。

## 来源、使用与反馈

仓库仅包含通用工具、说明及合成教学示例，不包含个人论文、实验与科研计算原始数据、真实运行日志、环境报告、第三方求解器或许可密钥。PySCF、OpenMM、NumPy 等为可选外部依赖，相关软件与许可由使用者自行准备。

欢迎在 Issues 中反馈实际使用中的问题与改进建议；请勿提交含有个人研究数据、凭证或敏感本机路径的文件。

本仓库当前公开供查阅、试用和交流，**暂未指定开源许可证**。如需再分发、商业使用或其他授权，请联系项目维护者。此仓库不是已经安装到 ChatGPT 的 Skill；可先按 Agent 协作入口独立使用。
