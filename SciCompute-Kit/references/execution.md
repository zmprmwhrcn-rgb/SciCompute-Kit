# 本地运行管理（开发版 v0.3）

## 1. 什么时候使用

在问题、模型、方法、软件版本、实际运行平台、资源及小试已由研究者和 Agent 核实后，才准备正式运行。已有真实作业先查实际进程和日志，不让本工具接管或重启外部队列。此通用层适用于能用明确可执行文件及参数启动、并一直等待到求解子进程结束的前台命令；**自行派生后台任务后立即退出的程序不能直接交给本运行器**。需要专门的等待适配器。

不要在执行计划、任务记录或日志中放登录令牌、许可密钥、SSH 密码等。执行命令会按批准的原样参数运行；本工具不是操作系统沙箱。检查求解器不会写入原始资料、使用未获授权的命令或连接未经许可的服务。

## 2. 准备执行计划（与任务清单分离）

在用户自己的项目目录建立 `execution.json`。使用之前的 `tasks.json` 契约；本文件只指定当前运行的命令、资源、历史关系。先核对任务清单，然后计算其 SHA-256（Windows 可用 `Get-FileHash -Algorithm SHA256`，转换为小写；Python 可调用 `job_manifest.sha256`）。

```json
{
  "schema_version": 1,
  "manifest_sha256": "替换为任务清单的64位小写SHA-256",
  "limits": {
    "cpu_threads": 2,
    "memory_mib": 2048,
    "system_memory_reserve_mib": 1024,
    "disk_reserve_mib": 1024,
    "gpu_ids": []
  },
  "jobs": {
    "example-sp": {
      "argv": ["实际核实的可执行文件路径", "输入参数1", "输入参数2"],
      "gpu_ids": [],
      "thread_env": {"OMP_NUM_THREADS": 1, "MKL_NUM_THREADS": 1}
    }
  }
}
```

示例只是格式，不是可直接运行的计算。`jobs` 必须与清单全部任务 ID 严格一致。`argv` 必须是字符串数组，不拼接 shell 命令，不依赖隐式管道、重定向、变量展开。Windows 明确使用 `.exe`；Python 脚本可由已经核实的 `python.exe` 接收。执行目录为每项任务的独立 `work/`，输入按项目相对路径复制至 `work/` 中；同时留原始输入快照 `inputs/`，两者均校验哈希。预期输出相对于 `work/`，不得与输入路径冲突。

`limits` 是同一项目内本批的合作式资源预算，不是操作系统强限制。提交前应考虑其他运行作业、许可、实际 CPU/MPI 进程与线程总量、显存、预计轨迹输出量。默认 OMP/MKL/OpenBLAS/NUMEXPR 为 1，可按已核实配置调整但不能超出单任务 CPU 预算。GPU 调度当前仅接入**单张 NVIDIA OpenCL GPU**。需要在 `limits` 中声明允许的物理 `gpu_ids` 和正整数 `gpu_memory_reserve_mib`；在对应 job 中声明物理 `gpu_ids`（恰好一个）、`gpu_backend: "opencl"`、`gpu_selection_confirmed: true`、`gpu_memory_mib`、`expected_gpu_name`、`opencl_platform_index`、`opencl_device_index`。物理索引与 OpenCL 平台/设备索引不同，不得直接等同。预检核对当前 NVIDIA 驱动和 OpenCL 的设备名与索引，名称重复、编号改变、总显存不足或无法枚举时拒绝；开跑前再次核对映射和实时空闲显存，低于需求加预留时等待或暂缓。GPU 在同一批中独占预约；不改变 OpenCL 作业的 CUDA 环境变量，实际 OpenCL 设备由适配器明确选择。旧 CUDA-only 选择字段不再视为有效 GPU 配置，CUDA、AMD 以及多 GPU 仍需单独开发验证。显存预算是估计，而非显存限额，不监控峰值，不防止其他程序/项目争用，也不替代计算规模验证。建议用已验证的代表性小试测估真实资源需求。留够内存与磁盘余量。

## 3. 预检查、后台运行、监控及温和停止

命令中的 `<core>`、`<project>` 等应替换为用户自己的路径。路径含空格时加引号。以下为通用示例：

```text
python <core>/scripts/manage_jobs.py plan --project <project> --manifest <project>/tasks.json --execution <project>/execution.json --batch batch-001
python <core>/scripts/manage_jobs.py start --project <project> --manifest <project>/tasks.json --execution <project>/execution.json --batch batch-001 --confirm-execute --auto-archive
python <core>/scripts/manage_jobs.py inspect --project <project> --batch batch-001
python <core>/scripts/manage_jobs.py request-stop --project <project> --batch batch-001 --confirm-stop
```

- `plan` 只读预检，不启动任务；核对任务/执行清单一致、批准、输入哈希、路径、资源、旧运行、程序路径及文件哈希。
- `start` 独立后台启动本地调度器，复制并校验清单快照；Windows 不弹出专门计算窗口。`run` 使用相同调度逻辑在前台执行，适用于调试。启动回执仅证明启动请求，需再读 `progress.json`、启动日志和状态，确认每项任务实际进入运行。
- 项目级锁避免同一工具的多个批次同时执行。CPU、RAM、GPU 预约分别核算，运行前还检查当前可用内存、磁盘及余量；对于已接入的 GPU 任务还核对当前设备映射和可用显存。资源暂不足可等待（`--resource-wait-seconds`，默认 30 秒）；无运行项且仍不足则暂缓。需要利用已验证的并行运行方式，而非仅依据预计核心数。
- `inspect` 读当前状态，核查运行中 PID 对应的操作系统启动身份，Windows 使用进程创建时间，Linux 使用启动 ID 与进程启动 tick。只能作为一次查询的证据，不能将 PID 或早期状态当作当前活跃证明；还需结合实际求解器日志。未实现跨节点、远端或操作系统级进程树管理。
- `request-stop` 仅在活跃调度器身份核实后写入停止请求，禁止新的提交、让已启动程序自然结束；等待状态确认，不强制终止子进程。如果计算异常卡住，研究者须直接核查实际求解器与子进程，并选择合适的停止方式，不能仅凭 PID 批量杀进程。
- 若调度器突然中断，锁保留且未完成任务冻结。不得自动清除锁、复用原批次或重启。需核对所有进程、日志、输出和检查点，明确原任务已退出，再由研究者确认处理遗留锁。断网/关闭聊天后的后台保持能力还需实机测试；本阶段只验证独立启动与温和停止。关机、注销、系统重启不能保证延续。

目录结构：

```text
03_runs/
  .launches/batch-001/     # 后台启动记录、启动日志和清单快照
  batch-001/
    batch_plan.json
    progress.json
    example-sp/
      inputs/             # 原始输入快照
      work/               # 计算工作副本及输出
      meta/               # task、execution、status、stdout/stderr、可选归档回执
05_archive/batch-001/example-sp.zip
```

依赖只按程序退出且预期输出存在/输入快照完整来排队，不评价科研质量，也不自动把前一任务输出复制给下一任务。依赖需要使用上游输出时，先独立检查其有效性与哈希，再将该输出登记为新清单的输入，以新的批次继续。暂未实现动态数据依赖传递。

## 4. 重试与检查点

失败、资源暂缓或之前正常完成的任务，若确实需重复或续算，先核对原运行是否终态、是否所有实际子进程已退出、检查点是否有效、原输入与结果已保存。使用新批次，并为重复的同一任务 ID 在执行计划中设置 `"previous_run": "batch-001/example-sp"`。如为检查点续算，把已确认的检查点相对路径与 SHA-256 显式放进任务输入，更新运行参数、方法/模型版本及作者授权。旧运行不会被覆盖。此功能记录父运行与显式重新提交，**不是**自动重试、自动判断检查点有效、自动恢复求解或清除遗留锁。

## 5. 逐项归档与验证

`--auto-archive` 对每个达到终态的任务按已登记文件归档，归档回执独立记录，归档失败不改写求解状态。手动归档时：

```text
python <core>/scripts/archive.py create --project <project> --batch batch-001 --task example-sp
python <core>/scripts/archive.py verify <project>/05_archive/batch-001/example-sp.zip
```

归档仅包含任务/执行/状态记录、输入快照、stdout/stderr、已记录的预期输出。可通过 `--extra <work中的相对路径>` 显式增加轨迹或检查点，注明是在归档时而非计算退出时校验。失败或暂缓记录同样保留；缺页、篡改、输出不完整均不能写成成功。归档以文件白名单、SHA-256、大小、ZIP CRC 验证；不递归打包整个项目，不删除运行目录。已有归档不覆盖；显式增加 `--label revision2` 另建版本。大文件压缩可能暂时影响调度轮询频率，尚未进行大型轨迹性能测试。

## 6. 科学结果验收与实测范围

本层只认定程序的退出码、预期文件、输入快照与归档完整性。`exited_ok` 不是 DFT 收敛、MD 平衡、PMF 收敛或真实机理结论，科学审核始终为 `not_reviewed`。PySCF 与 OpenMM 适配器以及独立证据审核见 [求解器适配与验收](solver_adapters.md)。

开发测试使用标准库 Python 临时目录的无害模拟任务。Windows 已测试后台启动、调度、终止新任务、哈希检查和归档。Windows 已用无个人研究数据的 H₂/PySCF 与孤立水/OpenMM 测试；实测 Reference CPU 路径及单张 NVIDIA OpenCL GPU 路径的短 MD，并通过调度、自动归档、独立结果检查。其他后端（包括 CUDA、OpenMM CPU 平台）、Linux/WSL、Slurm、商业许可、DMol³/Gaussian/ORCA/LAMMPS/GROMACS 和大规模性能未验证。
