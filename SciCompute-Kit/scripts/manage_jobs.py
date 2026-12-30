"""Local, explicitly approved task runner; no shell, implicit retry or scientific approval."""
import argparse
import datetime as dt
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
import warnings
from pathlib import Path

from job_manifest import ID, relative_path, sha256, validate
from probe_env import memory, graphics, opencl_inventory

TERMINAL = {"exited_ok", "failed", "deferred", "interrupted"}
THREAD_VARS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def process_identity(pid):
    """Read OS start identity and liveness without sending a signal."""
    if type(pid) is not int or pid <= 0:
        return {"state": "unknown", "token": None}
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.OpenProcess.restype = wintypes.HANDLE
        k.GetProcessTimes.argtypes = (wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
        k.GetProcessTimes.restype = wintypes.BOOL
        k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k.WaitForSingleObject.restype = wintypes.DWORD
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = k.OpenProcess(0x1000 | 0x00100000, False, pid)  # Query limited + synchronize
        if not handle:
            return {"state": "not_found" if ctypes.get_last_error() == 87 else "unknown", "token": None}
        try:
            start, end, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not k.GetProcessTimes(handle, ctypes.byref(start), ctypes.byref(end), ctypes.byref(kernel), ctypes.byref(user)):
                return {"state": "unknown", "token": None}
            stamp = (start.dwHighDateTime << 32) | start.dwLowDateTime
            waited = k.WaitForSingleObject(handle, 0)
            return {"state": "live" if waited == 258 else "not_running" if waited == 0 else "unknown", "token": f"windows:{stamp}"}
        finally:
            k.CloseHandle(handle)
    try:
        rest = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        return {"state": "not_running" if rest[0] in ("Z", "X") else "live", "token": f"linux:{boot_id}:{rest[19]}"}
    except FileNotFoundError:
        return {"state": "not_found" if Path("/proc").exists() else "unknown", "token": None}
    except (OSError, ValueError, IndexError):
        return {"state": "unknown", "token": None}


def check_identity(pid, token):
    current = process_identity(pid)
    if not token or not current["token"]:
        return current["state"] if current["state"] != "live" else "unknown"
    if current["token"] != token:
        return "pid_reused"
    return "matching_live" if current["state"] == "live" else current["state"]


def read_json(path):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"Duplicate JSON key: {key}")
            obj[key] = value
        return obj
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def write_json(path, value):
    """Atomic status publication; never write inside solver working files."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with tmp.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    # Windows readers may momentarily hold the destination open.
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05 * (attempt + 1))


def safe_name(value):
    if not isinstance(value, str) or not ID.fullmatch(value) or not relative_path(value):
        raise ValueError(f"Invalid identifier: {value!r}")
    return value


def safe_path(root, rel):
    """Reject links/junctions as well as lexical traversal."""
    root = Path(root).resolve()
    if not relative_path(rel):
        raise ValueError(f"Unsafe relative path: {rel!r}")
    path = root
    for part in rel.split("/"):
        path = path / part
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError(f"Linked path not permitted: {rel}")
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"Path escapes root: {rel}")
    return path


def file_record(path, rel):
    if not path.is_file():
        raise ValueError(f"Missing file: {rel}")
    return {"path": rel, "sha256": sha256(path), "bytes": path.stat().st_size}


def integer(obj, key, minimum=0):
    value = obj.get(key)
    if type(value) is not int or value < minimum:
        raise ValueError(f"Invalid {key}: expected integer >= {minimum}")
    return value


def gpu_ids(values):
    if not isinstance(values, list) or any(type(x) is not int or x < 0 for x in values) or len(set(values)) != len(values):
        raise ValueError("gpu_ids must be a list of unique nonnegative integers")
    return set(values)


def gpu_memory_status(job, reserve, *, live):
    """Map one NVIDIA physical index to an explicit OpenCL pair, failing closed."""
    expected = job["expected_gpu_name"].casefold()
    info = graphics()
    devices = info.get("devices", [])
    if info.get("state") != "found_unverified" or not devices:
        raise ValueError("NVIDIA driver inventory unavailable")
    named = [d for d in devices if str(d.get("name", "")).casefold() == expected]
    if len(named) != 1 or str(named[0].get("index")) != str(job["gpu_ids"][0]):
        raise ValueError("NVIDIA physical index/name mapping is missing, ambiguous or changed")
    cl = opencl_inventory()
    matches = [(p, d) for p in cl.get("platforms", []) for d in p.get("devices", [])
               if str(d.get("name", "")).casefold() == expected]
    if cl.get("state") != "found_unverified" or len(matches) != 1:
        raise ValueError("OpenCL GPU name missing or ambiguous")
    platform, device = matches[0]
    if ("nvidia" not in str(platform.get("name", "")).casefold()
            or platform.get("index") != job["opencl_platform_index"]
            or device.get("index") != job["opencl_device_index"]):
        raise ValueError("OpenCL platform/device index mapping changed")
    try:
        total = int(named[0]["total_mib"])
        free = int(named[0]["free_mib"]) if live else None
    except (KeyError, ValueError, TypeError):
        raise ValueError("GPU memory inventory unavailable") from None
    required = job["gpu_memory_mib"] + reserve
    if total <= 0 or required > total:
        raise ValueError("GPU memory budget plus reserve exceeds physical VRAM")
    if live and (free is None or not 0 <= free <= total or free < required):
        raise ValueError("live GPU memory unavailable or insufficient")
    return {"total_mib": total, "free_mib": free, "required_mib": required}


def path_conflict(a, b):
    a, b = a.casefold(), b.casefold()
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def executable(value):
    # Execute only programs explicitly specified by the plan, with no shell expansion.
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("Invalid executable")
    candidate = shutil.which(value) if not Path(value).is_absolute() else value
    if not candidate or not Path(candidate).is_file():
        raise ValueError(f"Executable not found: {value}")
    candidate = Path(candidate).resolve()
    if os.name == "nt" and candidate.suffix.casefold() != ".exe":
        raise ValueError("Windows plans must specify an executable (.exe), not a batch/shell script")
    if os.name != "nt" and not os.access(candidate, os.X_OK):
        raise ValueError(f"Executable permission missing: {candidate}")
    return str(candidate)


def previous_runs(project, tid):
    runs = safe_path(project, "03_runs")
    found = []
    if runs.is_dir():
        for batch in sorted(runs.iterdir()):
            if not batch.is_dir() or not ID.fullmatch(batch.name) or batch.is_symlink() or getattr(batch, "is_junction", lambda: False)():
                continue
            candidate = safe_path(runs, f"{batch.name}/{tid}/meta/status.json")
            if candidate.is_file():
                status = read_json(candidate)
                found.append((f"{batch.name}/{tid}", status.get("state")))
    return found


def preflight(project, manifest_path, plan_path, batch):
    project = Path(project).resolve()
    safe_name(batch)
    manifest_path, plan_path = Path(manifest_path), Path(plan_path)
    manifest_hash, plan_hash = sha256(manifest_path), sha256(plan_path)
    manifest, plan = read_json(manifest_path), read_json(plan_path)
    result = validate(manifest, project)
    if not result["valid"]:
        raise ValueError("Manifest invalid: " + "; ".join(result["errors"]))
    if not isinstance(plan, dict) or type(plan.get("schema_version")) is not int or plan["schema_version"] != 1:
        raise ValueError("Execution plan schema_version must be 1")
    if plan.get("manifest_sha256") != manifest_hash:
        raise ValueError("Execution plan refers to a different manifest hash")
    if not manifest["tasks"]:
        raise ValueError("No tasks to run")
    limits = plan.get("limits")
    if not isinstance(limits, dict):
        raise ValueError("Missing limits")
    cpu, mem = integer(limits, "cpu_threads", 1), integer(limits, "memory_mib", 1)
    reserve, disk = integer(limits, "system_memory_reserve_mib"), integer(limits, "disk_reserve_mib")
    available_gpu = gpu_ids(limits.get("gpu_ids"))
    if os.cpu_count() is not None and cpu > os.cpu_count():
        raise ValueError("CPU budget exceeds logical CPUs")
    total = memory().get("total_mib")
    if total is not None and mem + reserve > total:
        raise ValueError("Memory budget plus headroom exceeds physical memory")
    jobs = plan.get("jobs")
    tasks = {t["id"]: t for t in manifest["tasks"]}
    if not isinstance(jobs, dict) or set(jobs) != set(tasks):
        raise ValueError("Execution plan jobs must match task IDs exactly")
    runs = safe_path(project, "03_runs")
    if safe_path(runs, batch).exists():
        raise ValueError("Batch already exists; choose a new batch ID after review")
    if safe_path(runs, ".scheduler-lock").exists():
        raise ValueError("Scheduler lock present; inspect previous run before doing anything")
    normalized = {}
    for tid in result["dependency_order"]:
        safe_name(tid)
        task, job = tasks[tid], jobs[tid]
        if not task["approved"] or task["engine_version"].casefold() == "unknown":
            raise ValueError(f"{tid}: unapproved task or unknown engine version")
        if not isinstance(job, dict):
            raise ValueError(f"{tid}: job must be an object")
        argv = job.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and "\x00" not in x for x in argv):
            raise ValueError(f"{tid}: argv must be a nonempty array of strings")
        selected_gpu = gpu_ids(job.get("gpu_ids", []))
        resources = task["resources"]
        if resources["cpu_threads"] > cpu or resources["memory_mib"] > mem:
            raise ValueError(f"{tid}: task exceeds batch budget")
        if len(selected_gpu) != resources["gpu_count"] or not selected_gpu <= available_gpu:
            raise ValueError(f"{tid}: GPU reservation does not match budget")
        gpu_fields = ("gpu_backend", "gpu_selection_confirmed", "gpu_memory_mib", "expected_gpu_name",
                      "opencl_platform_index", "opencl_device_index", "cuda_selection_confirmed")
        gpu_spec = {}
        if selected_gpu:
            if len(selected_gpu) != 1 or job.get("gpu_backend") != "opencl" or job.get("gpu_selection_confirmed") is not True:
                raise ValueError(f"{tid}: GPU scheduler requires explicit single NVIDIA OpenCL selection")
            name = job.get("expected_gpu_name")
            if not isinstance(name, str) or not name.strip() or "nvidia" not in name.casefold():
                raise ValueError(f"{tid}: explicit NVIDIA device name required")
            gpu_spec = {"gpu_backend": "opencl", "gpu_selection_confirmed": True,
                        "expected_gpu_name": name, "gpu_memory_mib": integer(job, "gpu_memory_mib", 1),
                        "opencl_platform_index": integer(job, "opencl_platform_index"),
                        "opencl_device_index": integer(job, "opencl_device_index")}
            gpu_memory_status({**gpu_spec, "gpu_ids": sorted(selected_gpu)},
                              integer(limits, "gpu_memory_reserve_mib", 1), live=False)
        elif any(k in job for k in gpu_fields):
            raise ValueError(f"{tid}: GPU settings supplied to CPU job")
        thread_env = job.get("thread_env", {})
        if not isinstance(thread_env, dict) or any(k not in THREAD_VARS or type(v) is not int or not 1 <= v <= resources["cpu_threads"] for k, v in thread_env.items()):
            raise ValueError(f"{tid}: invalid thread_env")
        paths = [e["path"] for e in task["inputs"]] + task["expected_outputs"]
        if any(path_conflict(a, b) for i, a in enumerate(paths) for b in paths[i + 1:]):
            raise ValueError(f"{tid}: colliding input/output paths")
        for entry in task["inputs"]:
            safe_path(project, entry["path"])
        prior = previous_runs(project, tid)
        parent = job.get("previous_run")
        if any(state not in TERMINAL for _, state in prior):
            raise ValueError(f"{tid}: previous run is not terminal; inspect it first")
        if prior and parent not in {ref for ref, _ in prior}:
            raise ValueError(f"{tid}: previous run exists; explicit previous_run required: {prior}")
        if not prior and parent is not None:
            raise ValueError(f"{tid}: previous_run not found")
        resolved = executable(argv[0])
        normalized[tid] = {"argv": [resolved, *argv[1:]], "executable_sha256": sha256(Path(resolved)), "gpu_ids": sorted(selected_gpu), "thread_env": {k: thread_env.get(k, 1) for k in THREAD_VARS}, "previous_run": parent, **gpu_spec}
    if sha256(manifest_path) != manifest_hash or sha256(plan_path) != plan_hash:
        raise ValueError("Manifest or execution plan changed during preflight")
    return {"schema_version": 1, "batch": batch, "manifest_sha256": manifest_hash, "plan_sha256": plan_hash, "limits": limits, "order": result["dependency_order"], "tasks": tasks, "jobs": normalized, "warnings": ["Resource budgets are cooperative reservations, not OS quotas. GPU snapshot and name/index mapping are not hard VRAM limits or cross-project locks. External jobs, compute readiness and licenses need separate verification."]}


def can_start(prepared, tid, running, project):
    task = prepared["tasks"][tid]
    res, limits = task["resources"], prepared["limits"]
    reserved = [prepared["tasks"][i]["resources"] for i in running]
    if res["cpu_threads"] + sum(r["cpu_threads"] for r in reserved) > limits["cpu_threads"]:
        return False, "CPU reservation"
    if res["memory_mib"] + sum(r["memory_mib"] for r in reserved) > limits["memory_mib"]:
        return False, "memory reservation"
    occupied = {g for i in running for g in prepared["jobs"][i]["gpu_ids"]}
    if occupied.intersection(prepared["jobs"][tid]["gpu_ids"]):
        return False, "GPU reservation"
    job = prepared["jobs"][tid]
    if job["gpu_ids"]:
        try:
            gpu_memory_status(job, limits["gpu_memory_reserve_mib"], live=True)
        except (ValueError, OSError, KeyError) as exc:
            return False, str(exc)
    available = memory().get("available_mib")
    if available is None or available < res["memory_mib"] + limits["system_memory_reserve_mib"]:
        return False, "live memory unavailable or insufficient"
    needed = sum(safe_path(project, e["path"]).stat().st_size for e in task["inputs"]) * 2
    if shutil.disk_usage(project).free < needed + limits["disk_reserve_mib"] * 2**20:
        return False, "disk headroom"
    return True, "ready"


def update_status(directory, record, **fields):
    record.update(fields, checked_at_utc=now())
    write_json(directory / "meta" / "status.json", record)


def issue(prepared, tid, directory, project, state):
    task, job = prepared["tasks"][tid], prepared["jobs"][tid]
    # Commands run in an isolated writable working copy; original inputs remain untouched.
    for entry in task["inputs"]:
        rel, expected = entry["path"], entry["sha256"]
        source = safe_path(project, rel)
        if sha256(source) != expected:
            raise ValueError(f"Input changed before launch: {rel}")
        snapshot, work = safe_path(directory / "inputs", rel), safe_path(directory / "work", rel)
        for dest in (snapshot, work):
            dest.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as fi, dest.open("xb") as fo:
                shutil.copyfileobj(fi, fo)
            if sha256(dest) != expected:
                raise ValueError(f"Input copy hash mismatch: {rel}")
    if sha256(Path(job["argv"][0])) != job["executable_sha256"]:
        raise ValueError("Executable changed before launch")
    env = os.environ.copy()
    env.update({k: str(v) for k, v in job["thread_env"].items()})
    # OpenCL uses its own explicit ICD indexes; CUDA visibility is not an OpenCL binding.
    if not job["gpu_ids"]:
        env["CUDA_VISIBLE_DEVICES"] = ""
    update_status(directory, state, state="starting", launch_requested_at_utc=now())
    creation = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    with (directory / "meta/stdout.log").open("xb") as out, (directory / "meta/stderr.log").open("xb") as err:
        try:
            process = subprocess.Popen(job["argv"], cwd=directory / "work", env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, shell=False, **creation)
        except OSError as exc:
            update_status(directory, state, state="failed", ended_at_utc=now(), reason=f"Process could not be created: {exc}")
            return None
    # If status publication fails after launch, outer scheduler retains its lock for reconciliation.
    update_status(directory, state, state="running", pid=process.pid, process_identity=process_identity(process.pid), launcher_pid=os.getpid(), started_at_utc=now(), identity_note="OS start identity and live Popen handle; do not infer child solver state from parent PID alone")
    return process


def finish(prepared, tid, directory, state, returncode):
    outputs, missing, inputs, logs = [], [], [], []
    for rel in prepared["tasks"][tid]["expected_outputs"]:
        try:
            outputs.append(file_record(safe_path(directory / "work", rel), rel))
        except (ValueError, OSError):
            missing.append(rel)
    for entry in prepared["tasks"][tid]["inputs"]:
        rel = entry["path"]
        inputs.append(file_record(safe_path(directory / "inputs", rel), rel))
    for rel in ("stdout.log", "stderr.log"):
        logs.append(file_record(safe_path(directory / "meta", rel), rel))
    intact = all(a["sha256"] == b["sha256"] for a, b in zip(inputs, prepared["tasks"][tid]["inputs"]))
    update_status(directory, state, state="exited_ok" if returncode == 0 and not missing and intact else "failed", returncode=returncode, ended_at_utc=now(), inputs=inputs, outputs=outputs, missing_outputs=missing, logs=logs, input_snapshot_intact=intact)


def run_batch(project, manifest_path, plan_path, batch, *, confirm=False, poll_seconds=1.0, resource_wait_seconds=30.0, auto_archive=False):
    if not confirm:
        raise ValueError("Execution requires explicit --confirm-execute")
    if poll_seconds <= 0 or resource_wait_seconds < 0:
        raise ValueError("Invalid polling settings")
    project = Path(project).resolve()
    prepared = preflight(project, manifest_path, plan_path, batch)
    runs = safe_path(project, "03_runs")
    runs.mkdir(exist_ok=True)
    lock = safe_path(runs, ".scheduler-lock")
    lock.mkdir()  # Exclusive across toolkit batches in this project; no auto stale-lock removal.
    completed = False
    old_handlers = {}
    stopping = False
    def drain(signum, frame):
        nonlocal stopping
        stopping = True  # Stop new launches; existing children drain naturally.
    try:
        write_json(lock / "owner.json", {"scheduler_pid": os.getpid(), "identity": process_identity(os.getpid()), "batch": batch, "created_at_utc": now()})
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                old_handlers[sig] = signal.signal(sig, drain)
            except (ValueError, OSError):
                pass
        folder = safe_path(runs, batch)
        folder.mkdir()
        write_json(folder / "batch_plan.json", prepared)
        states, active, archives = {}, {}, {}
        for tid in prepared["order"]:
            directory = safe_path(folder, tid)
            directory.mkdir()
            for subdir in ("inputs", "work", "meta"):
                (directory / subdir).mkdir()
            write_json(directory / "meta/task.json", prepared["tasks"][tid])
            write_json(directory / "meta/execution.json", prepared["jobs"][tid])
            states[tid] = {"run_id": f"{batch}/{tid}", "task_id": tid, "state": "planned", "scientific_review": "not_reviewed", "created_at_utc": now(), "manifest_sha256": prepared["manifest_sha256"], "plan_sha256": prepared["plan_sha256"]}
            update_status(directory, states[tid])
        idle_since = time.monotonic()
        while True:
            progress = False
            for tid, process in list(active.items()):
                directory = folder / tid
                code = process.poll()
                if code is None:
                    update_status(directory, states[tid])
                else:
                    finish(prepared, tid, directory, states[tid], code)
                    del active[tid]
                    progress = True
            for tid in prepared["order"]:
                if (folder / "stop.request.json").is_file():
                    stopping = True
                state = states[tid]
                if state["state"] != "planned":
                    continue
                directory = folder / tid
                deps = [states[d]["state"] for d in prepared["tasks"][tid]["depends_on"]]
                if stopping or any(s in TERMINAL - {"exited_ok"} for s in deps):
                    update_status(directory, state, state="deferred", ended_at_utc=now(), reason="stop requested" if stopping else "dependency did not exit successfully")
                    progress = True
                    continue
                if not all(s == "exited_ok" for s in deps):
                    continue
                try:
                    ready, reason = can_start(prepared, tid, active, project)
                except (OSError, ValueError) as exc:
                    update_status(directory, state, state="failed", ended_at_utc=now(), reason=str(exc))
                    progress = True
                    continue
                if not ready:
                    if not active and time.monotonic() - idle_since >= resource_wait_seconds:
                        update_status(directory, state, state="deferred", ended_at_utc=now(), reason=reason)
                        progress = True
                    continue
                # Only errors before Popen are normal launch failures. If state is starting, an
                # unexpected failure may have occurred after Popen; retain lock and stop.
                try:
                    process = issue(prepared, tid, directory, project, state)
                    if process is not None:
                        active[tid] = process
                except (OSError, ValueError) as exc:
                    if state["state"] in ("starting", "running"):
                        raise
                    update_status(directory, state, state="failed", ended_at_utc=now(), reason=str(exc))
                progress = True
            if auto_archive:
                from archive import archive_run
                for tid, state in states.items():
                    if state["state"] in TERMINAL and tid not in archives:
                        try:
                            archives[tid] = archive_run(project, batch, tid)
                        except Exception as exc:
                            archives[tid] = {"verified": False, "error": str(exc)}
                        write_json(folder / tid / "meta/archive_receipt.json", archives[tid])
            write_json(folder / "progress.json", {"batch": batch, "checked_at_utc": now(), "states": {t: s["state"] for t, s in states.items()}, "archives": archives, "stop_requested": stopping})
            if all(s["state"] in TERMINAL for s in states.values()):
                completed = True
                return states
            if progress or active:
                idle_since = time.monotonic()
            time.sleep(poll_seconds)
    finally:
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
        # A killed scheduler may leave live solver descendants. Never clear its lock automatically.
        if completed:
            (lock / "owner.json").unlink()
            lock.rmdir()


def inspect_batch(project, batch):
    directory = safe_path(Path(project), f"03_runs/{safe_name(batch)}")
    data = read_json(directory / "batch_plan.json")
    states = []
    for tid in data["order"]:
        record = read_json(safe_path(directory, f"{safe_name(tid)}/meta/status.json"))
        if record["state"] in ("running", "starting"):
            record["current_identity_check"] = check_identity(record.get("pid"), record.get("process_identity", {}).get("token"))
        states.append(record)
    lock = safe_path(project, "03_runs/.scheduler-lock/owner.json")
    try:
        owner = read_json(lock)
    except FileNotFoundError:
        owner = None
    if owner:
        owner["current_identity_check"] = check_identity(owner.get("scheduler_pid"), owner.get("identity", {}).get("token"))
    return {"batch": batch, "read_at_utc": now(), "note": "Identity checks are point-in-time; no convergence or descendant GPU use inferred from process liveness", "scheduler_lock": owner, "states": states}


def request_stop(project, batch, *, confirm=False):
    """Cooperatively prevent new submissions, never kill or identify processes by PID alone."""
    if not confirm:
        raise ValueError("Stop requires explicit --confirm-stop")
    owner = read_json(safe_path(project, "03_runs/.scheduler-lock/owner.json"))
    if owner.get("batch") != batch or check_identity(owner.get("scheduler_pid"), owner.get("identity", {}).get("token")) != "matching_live":
        raise ValueError("Cannot verify an active scheduler for this batch; inspect manually")
    path = safe_path(project, f"03_runs/{safe_name(batch)}/stop.request.json")
    with path.open("x", encoding="utf-8") as f:
        json.dump({"requested_at_utc": now(), "behavior": "stop new launches, drain active children"}, f)
    return {"request_written": str(path), "note": "Request only; inspect progress to verify acknowledgement. Active jobs are not terminated."}


def start_background(project, manifest_path, plan_path, batch, *, confirm=False, poll_seconds=1.0, resource_wait_seconds=30.0, auto_archive=False):
    """Start an independent local scheduler with persistent launcher logs."""
    if not confirm:
        raise ValueError("Background launch requires explicit --confirm-execute")
    project, manifest_path, plan_path = Path(project).resolve(), Path(manifest_path).resolve(), Path(plan_path).resolve()
    prepared = preflight(project, manifest_path, plan_path, batch)
    launches = safe_path(project, "03_runs/.launches")
    launches.mkdir(parents=True, exist_ok=True)
    record_dir = safe_path(launches, safe_name(batch))
    record_dir.mkdir()  # prevent duplicate background launch for same batch
    # Bind the detached worker to the exact approved input descriptions, not mutable originals.
    manifest_snapshot, plan_snapshot = record_dir / "manifest.json", record_dir / "execution.json"
    for original, snapshot, expected in ((manifest_path, manifest_snapshot, prepared["manifest_sha256"]), (plan_path, plan_snapshot, prepared["plan_sha256"])):
        with original.open("rb") as fi, snapshot.open("xb") as fo:
            shutil.copyfileobj(fi, fo)
        if sha256(snapshot) != expected:
            raise ValueError("Manifest or plan changed during background launch")
    argv = [sys.executable, str(Path(__file__).resolve()), "run", "--project", str(project), "--manifest", str(manifest_snapshot), "--execution", str(plan_snapshot), "--batch", batch, "--confirm-execute", "--poll-seconds", str(poll_seconds), "--resource-wait-seconds", str(resource_wait_seconds)]
    if auto_archive:
        argv.append("--auto-archive")
    flags = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    with (record_dir / "stdout.log").open("xb") as out, (record_dir / "stderr.log").open("xb") as err:
        proc = subprocess.Popen(argv, cwd=project, stdin=subprocess.DEVNULL, stdout=out, stderr=err, shell=False, **flags)
    receipt = {"batch": batch, "scheduler_pid": proc.pid, "identity": process_identity(proc.pid), "requested_at_utc": now(), "note": "Launch accepted; verify batch status/logs before treating tasks as submitted"}
    write_json(record_dir / "launch.json", receipt)
    # The detached scheduler deliberately outlives this launcher. Do not wait for it.
    # Suppress only Popen's expected live-child destruction warning at this point.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=r"subprocess \d+ is still running", category=ResourceWarning)
        del proc
    return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("plan", "run", "start", "inspect", "request-stop"))
    p.add_argument("--project", type=Path, required=True)
    p.add_argument("--manifest", type=Path)
    p.add_argument("--execution", type=Path)
    p.add_argument("--batch", required=True)
    p.add_argument("--confirm-execute", action="store_true")
    p.add_argument("--confirm-stop", action="store_true")
    p.add_argument("--poll-seconds", type=float, default=1.0)
    p.add_argument("--resource-wait-seconds", type=float, default=30.0)
    p.add_argument("--auto-archive", action="store_true", help="Archive each terminal run and record independent archive receipt")
    a = p.parse_args()
    try:
        if a.action == "inspect":
            result = inspect_batch(a.project, a.batch)
        elif a.action == "request-stop":
            result = request_stop(a.project, a.batch, confirm=a.confirm_stop)
        else:
            if not a.manifest or not a.execution:
                p.error("plan/run require --manifest and --execution")
            if a.action == "plan":
                result = preflight(a.project, a.manifest, a.execution, a.batch)
            else:
                runner = start_background if a.action == "start" else run_batch
                result = runner(a.project, a.manifest, a.execution, a.batch, confirm=a.confirm_execute, poll_seconds=a.poll_seconds, resource_wait_seconds=a.resource_wait_seconds, auto_archive=a.auto_archive)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if a.action == "run" and any(s["state"] != "exited_ok" for s in result.values()):
            return 2
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Refused or stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
