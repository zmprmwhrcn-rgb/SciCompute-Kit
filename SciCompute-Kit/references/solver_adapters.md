# 求解器适配与验收（开发版 v0.3）

## 1. 适配范围

| 求解器 | 当前实现 | 实测证明 | 不代表 |
|---|---|---|---|
| PySCF | XYZ 单点；RHF/UHF/RKS/UKS；可选解析梯度 | H₂，PBE/STO-3G，电荷 0、自旋 0，SCF 与梯度通过 | 基组充分、吸附能可靠、几何优化/频率/TDDFT、开壳层全部验证 |
| OpenMM | 已构建 System XML + 初始 PDB；Verlet/LangevinMiddle；明确速度初始化、平台、步数、输出间隔 | 孤立 TIP3P 水，Reference 与 NVIDIA OpenCL 分别完成短 MD；器件及文件检查通过 | 力场参数化、平衡、自由能、全轨迹解码、检查点恢复、CPU/CUDA 或大体系性能验证 |

所有版本均以实际指定 Python 中的导入及版本为准。开发验证证明指定小体系可运行，**不保证别的机器、版本、体系或方法可直接生产计算**。无自动安装、许可探测或后端降级；未通过则保留错误与已有输出，先查原因。

## 2. 识别环境与中性小试

先用环境探针识别候选 Python、可用资源，核对是否有外部作业。示例中的路径必须替换为实际路径；使用同一个经核实的 Python：

```text
python <core>/scripts/engine_worker.py doctor --engine pyscf
python <core>/scripts/engine_worker.py doctor --engine openmm
python <core>/scripts/engine_worker.py smoke --engine pyscf --work-dir <new-neutral-folder> --confirm-test
python <core>/scripts/engine_worker.py smoke --engine openmm --work-dir <another-new-neutral-folder> --confirm-test
python <core>/scripts/review_results.py --work-dir <neutral-folder> --result result.json --output <neutral-folder>/review.json
```

`doctor` 导入包并返回精确版本、模块路径、OpenMM 平台及插件错误；它不创建求解上下文。非标准安装允许显式、重复 `--package-root <dir>`，OpenMM 使用 `--openmm-plugin-dir <dir>`（若实际需要）。这些参数在 worker 和计划生成器中一致。Windows 上非 ASCII 插件绝对路径可能遇到原生加载问题；worker 导入期间暂用插件目录为工作目录和相对路径，之后恢复，不修改系统设置。不要把用户机器的路径写进公共模板。

`make-neutral` 与 `smoke` 均需 `--confirm-test`，要求新目录；前者只生成中性输入，后者生成并实际计算。计算前向研究者说明目的和资源，只在得到授权后执行。默认 H₂ 单点含梯度，默认孤立水 20 步、0.5 fs、每 5 步输出一帧，非生产设置。若需额外试算，另建目录。

## 3. 配置与结果契约

PySCF：XYZ 为单帧、长度单位 Å；配置显式指定电荷、二倍自旋量子数（2S，不是多重度）、方法、XC（DFT）、基组、网格、密度拟合、SCF 阈值和最大迭代、线程及内存。能量为 Hartree，梯度为 Hartree/bohr；输出记录 SCF 收敛、原子数/电子数、实际线程与可选梯度。自动检查 SCF 收敛和数值一致性不等于几何稳定或化学结果验证。

OpenMM：必须先在研究者确认的建模流程中生成相互一致的 System XML 和 PDB（粒子数、序、周期性、力场、约束、质子化、净电荷）。配置明确平台、属性、积分器、时间步长 fs、初始温度 K、随机种子、步数和输出间隔。步数须整除报告间隔。输出：`result.json`（实际平台/设备、实际步数、数值及文件哈希），`samples.csv`（时间 ps、能量 kJ/mol），DCD，最终 State XML，二进制 checkpoint。初始状态加每次报告是能量采样行；DCD 不含初始帧。结果检查包括有限数值、时间轴、记录帧数、DCD 头信息、文件哈希、State XML 粒子数往返；尚不是全轨迹逐坐标验证或 checkpoint 续算验证。

实际研究配置可以从中性示例的字段学习，但不直接把示例参数移入研究；先明确模型版本、可比较的参考态、验收指标及收敛/采样要求。直接调用：

```text
python <core>/scripts/engine_worker.py run --work-dir <new-work-folder> --config config.json --confirm-run
```

直接运行也拒绝覆盖既有输出；正式任务优先走下一节的调度器。

## 4. 调度、GPU 与复核

先确定模型、资源与用户允许范围。在项目中准备新任务配置及输入（项目相对路径），下面的 CPU 示例预算仅供中性小试参考：

```text
python <core>/scripts/adapter_plan.py --project <project> --config config.json --task-id neutral-001 --question "Neutral smoke test" --acceptance "Convergence or step count and expected outputs; no science approval" --memory-mib 512 --cpu-budget 1 --memory-budget-mib 512 --system-reserve-mib 512 --disk-reserve-mib 100
```

默认不批准。只有已确认该确切任务时才在生成计划时附加 `--approved`；若先生成了未批准描述，选择新文件名（`--manifest`、`--execution`）另建确认后的计划，不覆盖。执行前再次预检。附加 `--python` 可指定已核实解释器（应与实际导入环境一致）。

OpenCL GPU：先运行 doctor，检查实时 OpenCL ICD 映射及驱动库存，不使用历史设备编号。将配置的 `platform` 设为 `OpenCL`、`platform_properties` 显式指定单一字符串 `OpenCLPlatformIndex` 和 `DeviceIndex`，另设 `expected_device_name`，必要时明确精度。一张 NVIDIA 显卡的物理 index（nvidia-smi）不等于 OpenCL 的平台或设备序号。名称有歧义或编号变化就停止；不要猜测。计划生成器增加以下参数（数值按实际需求与设备修改）：

```text
--gpu-id <physical-nvidia-index> --gpu-memory-mib <estimated-MiB> --gpu-reserve-mib <headroom-MiB> --confirm-gpu-selection
```

CPU/Reference 任务不应带这些参数。CUDA、非 NVIDIA、多 GPU 计划目前拒绝自动生成。调度器要求预算＋预留不超总显存，开跑前查询实时空闲显存；OpenCL worker 创建 Context 前重新校验、随后核对实际平台/device name，不允许自动 CPU 回退。预算不是显存上限或系统锁；大型正式任务先验证真实峰值与规模。

```text
python <core>/scripts/manage_jobs.py plan --project <project> --manifest <project>/adapter_tasks.json --execution <project>/adapter_execution.json --batch batch-001
python <core>/scripts/manage_jobs.py run --project <project> --manifest <project>/adapter_tasks.json --execution <project>/adapter_execution.json --batch batch-001 --confirm-execute --auto-archive
python <core>/scripts/review_results.py --project <project> --batch batch-001 --task neutral-001 --result result.json --output <project>/review-batch-001.json
python <core>/scripts/archive.py verify <project>/05_archive/batch-001/neutral-001.zip
```

执行时保留独立工作副本、输入快照、版本和 stdout/stderr；归档在任务终态生成。复核输出是独立证据，不覆盖归档或状态。科学复核仍为 `not_reviewed`，研究者须独立确认方法适用性、数值收敛、对照、误差和实验联系；自动通过不可写成科研结论。复核文件若需正式归档，另外记录其哈希并明确关联原运行和归档版本。

更多通用调度及故障接续规则见 [本地运行管理](execution.md)。
