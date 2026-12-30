# 项目与任务数据契约 v0.1

## 项目组织

`AGENTS.md`、`research_context.md`、`handoff.md`、`tasks.json` 是协作入口；`01_sources/` 保留原始资料，`02_models/` 保存带版本的模型，`03_runs/` 每次运行独立，`04_analysis/` 存放可复现分析，`05_archive/` 保存显式范围归档。可以保留已有组织并通过记录定位文件，不强制搬迁。

## 任务清单

`tasks.json` 使用 UTF-8 JSON，顶层含 `schema_version`（值 `1`）及 `tasks` 数组。每个任务描述科学目的及预期证据，而不是仅有执行命令。

```json
{
  "schema_version": 1,
  "tasks": [
    {
      "id": "example-sp",
      "depends_on": [],
      "question": "测试一种已知小体系的单点方法能否稳定运行",
      "model_version": "example-v1",
      "method": "由用户确认的理论水平及参数",
      "engine": "selected-engine",
      "engine_version": "verified-version",
      "inputs": [{"path": "02_models/example.xyz", "sha256": "<64 lowercase hex characters>"}],
      "expected_outputs": ["result.log"],
      "resources": {"cpu_threads": 1, "memory_mib": 1024, "gpu_count": 0},
      "acceptance": "正常退出，预定数值标记及输出满足要求",
      "approved": false
    }
  ]
}
```

所有路径使用项目相对路径或运行目录相对路径，禁止绝对路径及越界。输入须存在且 SHA-256 完全匹配才可认为预检通过。`approved` 仅记录用户已明确批准当前任务方案；清单验证通过仍不是提交授权。`engine_version` 只记录已经核实的版本，未知时写 `unknown` 并在正式提交前补足。预算用于后续调度；资源估计不能代替实测。

## 独立运行信息（开发版）

为每次提交生成 `run_id`，保留对应任务 ID、清单快照及哈希、输入哈希、软件实际路径与版本、资源、建立时间、启动及结束时间、退出码、进程/队列标识及可验证启动身份、预期输出校验、父运行 ID 和检查点。原任务描述不存放瞬时 PID。不要通过仅复制状态文件证明任务实际运行。

运行状态使用 `planned -> starting -> running -> exited_ok / failed`；`deferred` 表示有意暂缓、依赖失败或资源不足，`interrupted` 为人工核查后的中断状态（本版不自动写入）。科学审核独立记录 `not_reviewed / passed / failed / inconclusive`，当前运行器只写 `not_reviewed`；收敛、物理合理性、可比性、采样和结论需各自登记证据。即使 `exited_ok`，也不能自动填 `passed`。失败和未证明的结果不删除。

执行计划、任务快照、独立状态、进程身份、文件校验、归档与检查点说明，见 [运行管理](execution.md)。

## 验证边界

清单校验只验证描述结构、唯一 ID、依赖存在及无环、输入路径和校验值、预期输出路径以及正整数资源预算。软件许可、实际可用资源、科学方法和任务授权不由 JSON 校验器替代。
