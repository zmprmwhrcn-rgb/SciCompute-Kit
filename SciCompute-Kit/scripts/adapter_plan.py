"""Build a single explicitly configured adapter task and compatible execution plan."""
import argparse
import json
import sys
from pathlib import Path

from engine_worker import validate_config, integer, text, write_new_json
from job_manifest import sha256, validate
from manage_jobs import safe_path, safe_name, file_record, read_json, path_conflict

WORKER = Path(__file__).resolve().with_name("engine_worker.py")


def prepare(root, config_path, task_id, question, acceptance, *, python, package_roots=(), plugin_dir=None, memory_mib, cpu_budget, memory_budget_mib, system_reserve_mib, disk_reserve_mib, approved=False, previous_run=None, gpu_id=None, gpu_memory_mib=None, gpu_reserve_mib=None, confirm_gpu_selection=False):
    root = Path(root).resolve()
    safe_name(task_id)
    config = read_json(safe_path(root, config_path))
    inputs, outputs = validate_config(config)
    if any(path_conflict(config_path, x) for x in inputs + outputs):
        raise ValueError("Config collides with input/output")
    gpu = config["engine"] == "openmm" and config["platform"] == "OpenCL"
    if config["engine"] == "openmm" and config["platform"] not in ("Reference", "CPU", "OpenCL"):
        raise ValueError("GPU adapter scheduling currently supports only single NVIDIA OpenCL devices")
    if gpu:
        if confirm_gpu_selection is not True or None in (gpu_id, gpu_memory_mib, gpu_reserve_mib):
            raise ValueError("GPU adapter scheduling requires explicit physical ID, memory budget, reserve and confirmation")
        if "nvidia" not in config["expected_device_name"].casefold():
            raise ValueError("GPU adapter scheduling requires an explicit NVIDIA device")
        gpu_id = integer(gpu_id, "gpu_id", 0)
        gpu_memory_mib = integer(gpu_memory_mib, "gpu_memory_mib", 1)
        gpu_reserve_mib = integer(gpu_reserve_mib, "gpu_reserve_mib", 1)
    elif any(x is not None for x in (gpu_id, gpu_memory_mib, gpu_reserve_mib)) or confirm_gpu_selection:
        raise ValueError("GPU settings supplied to CPU job")
    interpreter = Path(python).resolve()
    if not interpreter.is_file():
        raise ValueError("Specify an actual Python executable")
    memory_mib = integer(memory_mib, "memory_mib", 1)
    cpu_budget = integer(cpu_budget, "cpu_budget", 1)
    memory_budget_mib = integer(memory_budget_mib, "memory_budget_mib", 1)
    if config["threads"] > cpu_budget or memory_mib > memory_budget_mib:
        raise ValueError("Adapter exceeds execution budget")
    if config["engine"] == "pyscf" and config["memory_mib"] > memory_mib:
        raise ValueError("PySCF memory setting exceeds declared task reservation")
    if type(approved) is not bool:
        raise ValueError("approved must be boolean")
    roots = []
    for path in package_roots:
        candidate = Path(path).resolve()
        if not candidate.is_dir():
            raise ValueError(f"Missing package root: {candidate}")
        roots.extend(["--package-root", str(candidate)])
    if plugin_dir is not None:
        candidate = Path(plugin_dir).resolve()
        if not candidate.is_dir():
            raise ValueError(f"Missing plugin directory: {candidate}")
        roots.extend(["--openmm-plugin-dir", str(candidate)])
    input_records = [file_record(safe_path(root, p), p) for p in [config_path, *inputs]]
    task = {"id": task_id, "depends_on": [], "question": text(question, "question"), "model_version": "config-and-input-sha256", "method": (config["method"] + " " + (config.get("xc") or "") + " / " + config["basis"]) if config["engine"] == "pyscf" else config["integrator"]["kind"] + " on explicit " + config["platform"], "engine": config["engine"], "engine_version": config["expected_version"], "inputs": [{"path": i["path"], "sha256": i["sha256"]} for i in input_records], "expected_outputs": outputs, "resources": {"cpu_threads": config["threads"], "memory_mib": memory_mib, "gpu_count": int(gpu)}, "acceptance": text(acceptance, "acceptance"), "approved": approved}
    manifest = {"schema_version": 1, "tasks": [task]}
    checked = validate(manifest, root)
    if not checked["valid"]:
        raise ValueError("Invalid assembled manifest: " + "; ".join(checked["errors"]))
    entry = {"argv": [str(interpreter), "-B", "-I", "-X", "utf8", str(WORKER), "run", "--config", config_path, "--worker-sha256", sha256(WORKER), *roots, "--confirm-run"], "gpu_ids": [], "thread_env": {"OMP_NUM_THREADS": config["threads"], "MKL_NUM_THREADS": config["threads"]}}
    if gpu:
        props = config["platform_properties"]
        entry.update(gpu_ids=[gpu_id], gpu_backend="opencl", gpu_selection_confirmed=True,
                     gpu_memory_mib=gpu_memory_mib, expected_gpu_name=config["expected_device_name"],
                     opencl_platform_index=int(props["OpenCLPlatformIndex"]),
                     opencl_device_index=int(props["DeviceIndex"]))
    if previous_run is not None:
        entry["previous_run"] = previous_run
    plan = {"schema_version": 1, "manifest_sha256": None, "limits": {"cpu_threads": cpu_budget, "memory_mib": memory_budget_mib, "system_memory_reserve_mib": integer(system_reserve_mib, "system_reserve_mib"), "disk_reserve_mib": integer(disk_reserve_mib, "disk_reserve_mib"), "gpu_ids": []}, "jobs": {task_id: entry}}
    if gpu:
        plan["limits"].update(gpu_ids=[gpu_id], gpu_memory_reserve_mib=gpu_reserve_mib)
    return manifest, plan


def save_plan(root, manifest_name, execution_name, manifest, plan):
    root = Path(root).resolve()
    manifest_path, execution_path = safe_path(root, manifest_name), safe_path(root, execution_name)
    used = [entry["path"] for entry in manifest["tasks"][0]["inputs"]] + manifest["tasks"][0]["expected_outputs"]
    if path_conflict(manifest_name, execution_name) or any(path_conflict(name, p) for name in (manifest_name, execution_name) for p in used):
        raise ValueError("Manifest or execution plan path collides with adapter files")
    if manifest_path.exists() or execution_path.exists():
        raise ValueError("Manifest/plan already exists; do not overwrite approved descriptions")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    execution_path.parent.mkdir(parents=True, exist_ok=True)
    write_new_json(manifest_path, manifest)
    plan["manifest_sha256"] = sha256(manifest_path)
    write_new_json(execution_path, plan)
    return {"manifest": str(manifest_path), "execution": str(execution_path), "manifest_sha256": plan["manifest_sha256"], "approved": manifest["tasks"][0]["approved"], "note": "Preflight and explicit execution confirmation still required; no tasks launched"}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", type=Path, required=True)
    p.add_argument("--config", required=True)
    p.add_argument("--task-id", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--acceptance", required=True)
    p.add_argument("--python", type=Path, default=Path(sys.executable))
    p.add_argument("--package-root", action="append", default=[])
    p.add_argument("--openmm-plugin-dir")
    p.add_argument("--memory-mib", type=int, required=True)
    p.add_argument("--cpu-budget", type=int, required=True)
    p.add_argument("--memory-budget-mib", type=int, required=True)
    p.add_argument("--system-reserve-mib", type=int, required=True)
    p.add_argument("--disk-reserve-mib", type=int, required=True)
    p.add_argument("--manifest", default="adapter_tasks.json")
    p.add_argument("--execution", default="adapter_execution.json")
    p.add_argument("--approved", action="store_true", help="Only when the researcher explicitly approved this exact task")
    p.add_argument("--previous-run")
    p.add_argument("--gpu-id", type=int, help="Physical NVIDIA driver index, not OpenCL device index")
    p.add_argument("--gpu-memory-mib", type=int)
    p.add_argument("--gpu-reserve-mib", type=int)
    p.add_argument("--confirm-gpu-selection", action="store_true")
    a = p.parse_args()
    try:
        manifest, plan = prepare(a.project, a.config, a.task_id, a.question, a.acceptance, python=a.python, package_roots=a.package_root, plugin_dir=a.openmm_plugin_dir, memory_mib=a.memory_mib, cpu_budget=a.cpu_budget, memory_budget_mib=a.memory_budget_mib, system_reserve_mib=a.system_reserve_mib, disk_reserve_mib=a.disk_reserve_mib, approved=a.approved, previous_run=a.previous_run, gpu_id=a.gpu_id, gpu_memory_mib=a.gpu_memory_mib, gpu_reserve_mib=a.gpu_reserve_mib, confirm_gpu_selection=a.confirm_gpu_selection)
        print(json.dumps(save_plan(a.project, a.manifest, a.execution, manifest, plan), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError) as exc:
        p.exit(1, f"Adapter plan refused: {exc}\n")


if __name__ == "__main__":
    main()
