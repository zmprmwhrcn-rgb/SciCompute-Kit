# SciCompute-Kit

**面向科研计算的 AI Agent 协作工具包**  
*Scientific Computing Toolkit for AI-Assisted Research*

`v0.1 试用版` · `Windows / Python 3.13 已验证` · `46 项自动化测试通过`

SciCompute-Kit 面向材料科学、化学与分子模拟研究，将科研计算中的通用工作流程、项目管理方法和重复操作封装为可复用的脚本与协作规则。它帮助研究人员从科研问题出发，逐步开展环境检测、模型构建、方法选择、最小体系试算、计算执行、结果分析和研究接续。

**核心理念：让 AI Agent 成为可核验的科研计算协作者，而不是替代研究者的科学判断。**

## 科研计算全流程

```mermaid
flowchart TD
    A[科研问题与已有资料] --> B[环境检测与项目组织]
    B --> C[模型构建与方法选择]
    C --> D[最小体系试算]
    D --> E{试算是否满足验收条件}
    E -->|否| C
    E -->|是| F[正式计算与任务调度]
    F --> G[结果分析与证据复核]
    G --> H[归档与研究接续]
    H -->|下一轮研究| A
```

工作流不要求每次从头开始。如果已有研究项目，可直接接续已有模型、任务和分析结果；如果只需要某一项计算或数据分析，也可以直接调用对应工具。

## 一套核心，两种使用方式

```mermaid
flowchart LR
    A[AI Agent 协作] --> C[SciCompute-Kit]
    B[Python 命令行] --> C
    C --> D[项目及任务管理]
    C --> E[计算与结果核验]
    C --> F[分析及归档]
```

| 功能模块 | 能够做什么 |
| --- | --- |
| 环境检测 | 识别本机 CPU、内存、GPU、Python 和候选科研计算软件，区分“发现软件”与“实际可运行” |
| 项目管理 | 初始化目录、研究背景、接续记录和任务清单，保留模型版本及计算依据 |
| 任务调度 | 独立工作目录、资源预算、运行监控、温和停止、失败记录与归档 |
| 求解器适配 | PySCF 量子化学单点能和梯度；OpenMM 明确平台的分子动力学小试与结果核验 |
| 科研数据分析 | 能量差与吸附能换算、XYZ 原子间距、CSV 时间序列描述统计 |
| 教学与接续 | 工作流指南、项目模板、三项合成教学示例、可追溯的输入和输出记录 |

## 快速开始

### 方式一：交给 AI Agent（推荐）

1. 下载本仓库，保留 [SciCompute-Kit 工具包目录](SciCompute-Kit/)。
2. 在你自己的科研项目中打开 AI Agent，让它先读取 [AGENTS.md](SciCompute-Kit/AGENTS.md)。
3. 根据当前任务提出需求，而不是强制执行所有步骤。

可以这样开始：

> 请读取 SciCompute-Kit，检查本机计算环境，结合我的科研问题制定最小可行的计算方案。先核实已有资料与任务，未经确认不要启动正式计算。

> 请接手我已有的计算项目，检查实际运行状态、输入版本、日志和结果，帮助我继续分析，而不要重复提交已完成的任务。

### 方式二：直接使用 Python

主体脚本使用 Python 标准库，真实 PySCF/OpenMM 求解需另外安装并验证相应软件及依赖。当前仓库的核心文件位于内层 `SciCompute-Kit/` 目录。

```bash
git clone https://github.com/zmprmwhrcn-rgb/SciCompute-Kit.git
cd SciCompute-Kit/SciCompute-Kit
python -B -X utf8 scripts/init_project.py "../../research-demo"
python -B -X utf8 scripts/probe_env.py --workspace "../../research-demo" --output "../../research-demo/environment.json"
python -B -X utf8 scripts/analyze_data.py energy --input assets/examples/energy_demo.json --output "../../research-demo/04_analysis/energy_demo_result.json"
```

最后一个命令计算合成能量数据，预期结果为 **−1 eV**（约 −96.49 kJ/mol）。该示例用于学习计算方式，不代表任何实际科研体系。计算输出和环境报告应留在自己的研究项目，不要提交到公开仓库。

## 文档与项目文件

| 需求 | 对应指南 |
| --- | --- |
| 科研计算方法与协作步骤 | [通用工作流](SciCompute-Kit/references/workflow.md) |
| 任务组织、模型版本与验收条件 | [任务契约](SciCompute-Kit/references/task_contract.md) |
| 计算启动、监控、停止及归档 | [运行管理](SciCompute-Kit/references/execution.md) |
| PySCF 和 OpenMM 试算与复核 | [求解器适配](SciCompute-Kit/references/solver_adapters.md) |
| 能量、距离和时间序列数据处理 | [结果分析](SciCompute-Kit/references/analysis.md) |

```text
SciCompute-Kit/                 # 仓库首页
├── README.md                   # 当前项目介绍
└── SciCompute-Kit/             # 独立工具包
    ├── AGENTS.md               # Agent 协作入口
    ├── README.md               # 工具包使用说明
    ├── scripts/                # 9 个通用 Python 脚本
    ├── references/             # 方法与操作指南
    ├── assets/                 # 项目模板和教学示例
    ├── tests/                  # 自动化测试
    └── SHA256SUMS.txt           # 本地首版文件校验清单
```

## 版本状态与适用范围

| 验证项 | v0.1 当前状态 |
| --- | --- |
| 自动化测试 | 46 项通过 |
| PySCF | 中性 H₂ 单点及梯度小试 |
| OpenMM | 孤立水短分子动力学，Reference 与 NVIDIA OpenCL 小试 |
| 独立使用 | 新目录初始化、能量、间距及时间序列示例通过 |
| 其他软件与跨平台 | 按实际需求进一步验证 |

GPU 显存预算是资源预估与余量检查，不代表系统硬性限额。计算程序退出成功、SCF 收敛或文件完整，也不等于模型可靠、采样收敛或科学结论成立。其他软件（如 Gaussian、ORCA、ASE、LAMMPS）可结合安装环境由 Agent 按需使用，目前并未提供全部专用适配器。

后续将以真实科研需求为基础完善专业工具、典型教学案例以及跨平台支持，不以软件数量作为工具包成熟度的唯一标准。

## 反馈与使用边界

欢迎通过仓库 Issues 反馈使用问题、教学需求或改进建议。请勿向公开仓库提交个人科研数据、真实计算模型、密码、许可密钥或包含敏感路径的环境报告。原生科研求解器及商业软件不随本工具包分发。

当前仓库为公开试用版，暂未指定开源许可证；如需再分发或其他授权，请联系项目维护者。该版本可独立使用，尚不是已安装的 ChatGPT Skill。

**让科研计算更容易学习、更容易执行、更容易复现。**
