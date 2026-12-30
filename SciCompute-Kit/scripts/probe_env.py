"""Read-only environment inventory; discovery is not a solver smoke test."""
import argparse
import datetime as dt
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

TOOLS = {
    "dmol3": ("dmol3", "dmol3.exe"), "gaussian": ("g16", "g09", "g16.exe"),
    "orca": ("orca",), "gromacs": ("gmx", "gmx_mpi"), "lammps": ("lmp", "lmp_mpi"),
    "multiwfn": ("Multiwfn", "Multiwfn.exe"), "vmd": ("vmd",), "cp2k": ("cp2k", "cp2k.psmp"),
    "quantum-espresso": ("pw.x",), "slurm": ("sbatch",), "conda": ("conda",),
    "wsl": ("wsl.exe",),
}
PACKAGES = ("ase", "pyscf", "openmm", "torch", "mace-torch", "fairchem-core", "rdkit", "numpy", "scipy", "MDAnalysis", "mdtraj", "matplotlib")


def run(args, seconds=5):
    try:
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=seconds, **kw)
        return p.returncode, p.stdout
    except (OSError, subprocess.TimeoutExpired):
        return None, ""


def memory():
    try:
        if os.name == "nt":
            import ctypes
            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(x, ctypes.c_ulonglong) for x in ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]
            state = Status()
            state.length = ctypes.sizeof(state)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
                return {"total_mib": state.total // 2**20, "available_mib": state.available // 2**20}
        elif Path("/proc/meminfo").is_file():
            values = {}
            for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                match = re.fullmatch(r"(MemTotal|MemAvailable):\s+(\d+) kB", line)
                if match:
                    values[match[1]] = int(match[2]) // 1024
            return {"total_mib": values.get("MemTotal"), "available_mib": values.get("MemAvailable")}
    except (OSError, AttributeError, ValueError):
        pass
    return {"total_mib": None, "available_mib": None}


def architecture():
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            class SystemInfo(ctypes.Structure):
                _fields_ = [("architecture", wintypes.WORD), ("reserved", wintypes.WORD), ("page_size", wintypes.DWORD), ("minimum_address", ctypes.c_void_p), ("maximum_address", ctypes.c_void_p), ("processor_mask", ctypes.c_size_t), ("processor_count", wintypes.DWORD), ("processor_type", wintypes.DWORD), ("allocation_granularity", wintypes.DWORD), ("processor_level", wintypes.WORD), ("processor_revision", wintypes.WORD)]
            info = SystemInfo()
            ctypes.windll.kernel32.GetNativeSystemInfo(ctypes.byref(info))
            known = {0: "x86", 5: "ARM", 6: "IA64", 9: "AMD64", 12: "ARM64"}
            if info.architecture in known:
                return known[info.architecture]
        except (OSError, AttributeError, ValueError):
            pass
    return platform.machine() or os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE") or None


def graphics():
    command = shutil.which("nvidia-smi")
    if not command:
        return {"state": "unknown", "note": "nvidia-smi not on PATH; other GPU vendors not checked", "devices": []}
    code, output = run([command, "--query-gpu=index,name,memory.total,memory.free,driver_version", "--format=csv,noheader,nounits"])
    if code != 0:
        return {"state": "unavailable", "note": "nvidia-smi query failed; solver platform unverified", "devices": []}
    devices = []
    for line in output.splitlines():
        fields = [x.strip() for x in line.split(",")]
        if len(fields) == 5:
            devices.append(dict(index=fields[0], name=fields[1], total_mib=fields[2], free_mib=fields[3], driver=fields[4]))
    return {"state": "found_unverified" if devices else "unknown", "note": "Driver inventory only; GPU compute not tested", "devices": devices}


def opencl_inventory():
    """Enumerate the current OpenCL ICD/platform/device index map; create no context."""
    import ctypes as c
    try:
        if os.name == "nt":
            cl = c.WinDLL("OpenCL.dll")
        else:
            import ctypes.util
            library = ctypes.util.find_library("OpenCL")
            if not library:
                return {"state": "not_found", "platforms": [], "note": "OpenCL ICD loader not found"}
            cl = c.CDLL(library)
        U, P, I, S = c.c_uint, c.c_void_p, c.c_int, c.c_size_t
        cl.clGetPlatformIDs.argtypes = (U, c.POINTER(P), c.POINTER(U))
        cl.clGetPlatformIDs.restype = I
        cl.clGetPlatformInfo.argtypes = (P, U, S, P, c.POINTER(S))
        cl.clGetPlatformInfo.restype = I
        cl.clGetDeviceIDs.argtypes = (P, c.c_ulonglong, U, c.POINTER(P), c.POINTER(U))
        cl.clGetDeviceIDs.restype = I
        cl.clGetDeviceInfo.argtypes = (P, U, S, P, c.POINTER(S))
        cl.clGetDeviceInfo.restype = I
        def name(fn, obj, selector):
            length = S()
            if fn(obj, selector, 0, None, c.byref(length)) != 0 or not 1 <= length.value <= 65536:
                return None
            buffer = c.create_string_buffer(length.value)
            return buffer.value.decode("utf-8", "replace") if fn(obj, selector, length.value, buffer, None) == 0 else None
        def global_memory(device):
            size = c.c_ulonglong()
            # CL_DEVICE_GLOBAL_MEM_SIZE is cl_ulong, expressed in bytes.
            rc = cl.clGetDeviceInfo(device, 0x101F, c.sizeof(size), c.byref(size), None)
            return size.value // 2**20 if rc == 0 else None
        count = U()
        rc = cl.clGetPlatformIDs(0, None, c.byref(count))
        if rc != 0 or count.value == 0 or count.value > 64:
            return {"state": "unavailable", "platforms": [], "note": f"OpenCL platform query rc={rc}, count={count.value}"}
        ids = (P * count.value)()
        if cl.clGetPlatformIDs(count.value, ids, None) != 0:
            return {"state": "unavailable", "platforms": [], "note": "Cannot enumerate current OpenCL platforms"}
        platforms = []
        for index, platform_id in enumerate(ids):
            entry = {"index": index, "name": name(cl.clGetPlatformInfo, platform_id, 0x902), "devices": []}
            n = U()
            rc = cl.clGetDeviceIDs(platform_id, 0xFFFFFFFF, 0, None, c.byref(n))
            entry["device_query_rc"] = rc
            if rc == 0 and 0 < n.value <= 128:
                devices = (P * n.value)()
                if cl.clGetDeviceIDs(platform_id, 0xFFFFFFFF, n.value, devices, None) == 0:
                    for i, device in enumerate(devices):
                        entry["devices"].append({"index": i, "name": name(cl.clGetDeviceInfo, device, 0x102B), "global_memory_mib": global_memory(device)})
            platforms.append(entry)
        return {"state": "found_unverified", "platforms": platforms, "note": "Current ICD indexes only; engine compatibility, usable free memory and compute are not verified"}
    except (OSError, AttributeError, ValueError) as exc:
        return {"state": "unavailable", "platforms": [], "note": str(exc)}


def candidate_pythons(explicit, workspace=None):
    paths = [sys.executable, shutil.which("python"), shutil.which("python3"), *explicit]
    # Discover registered interpreters without scanning all files or starting WSL.
    launcher = shutil.which("py") if os.name == "nt" else None
    if launcher:
        code, output = run([launcher, "-0p"])
        if code == 0:
            for line in output.splitlines():
                match = re.search(r"([A-Za-z]:\\.+?\.exe)\s*$", line, re.I)
                if match:
                    paths.append(match[1])
    for env in (os.environ.get("CONDA_PREFIX"), os.environ.get("VIRTUAL_ENV")):
        if env:
            paths.append(str(Path(env) / ("python.exe" if os.name == "nt" else "bin/python")))
    if workspace:
        for name in (".venv", "venv", "env"):
            paths.append(str(workspace / name / ("Scripts/python.exe" if os.name == "nt" else "bin/python")))
    envs = Path.home() / ".conda" / "environments.txt"
    try:
        if envs.is_file():
            for line in envs.read_text(encoding="utf-8").splitlines()[:30]:
                if line.strip():
                    paths.append(str(Path(line.strip()) / ("python.exe" if os.name == "nt" else "bin/python")))
    except (OSError, UnicodeError):
        pass
    unique = {}
    for raw in paths:
        if raw:
            p = Path(raw).absolute()
            if p.is_file():
                # Do not resolve symlinks: virtualenvs may link to the same executable.
                unique.setdefault(os.path.normcase(str(p)), str(p))
    return list(unique.values())[:24]


def python_inventory(explicit, workspace=None):
    # Read package metadata in the actual interpreter; avoid costly imports and GPU allocation.
    probe = """import sys,json,importlib.metadata as m
out={}
for name in sys.argv[1:]:
 try: out[name]=m.version(name)
 except m.PackageNotFoundError: out[name]=None
print(json.dumps({'version':sys.version.split()[0],'packages':out}))
"""
    result = []
    for executable in candidate_pythons(explicit, workspace):
        if os.name == "nt" and "windowsapps" in {part.casefold() for part in Path(executable).parts}:
            result.append({"path": executable, "state": "unknown", "packages": {}, "note": "WindowsApps alias skipped to avoid triggering store installation"})
            continue
        code, output = run([executable, "-I", "-c", probe, *PACKAGES], 6)
        record = {"path": executable, "state": "unknown", "packages": {}}
        if code == 0:
            try:
                record.update(json.loads(output))
                record["state"] = "found_unverified"
                record["note"] = "Interpreter launched; package metadata only, imports and solver execution not tested"
            except (ValueError, TypeError):
                record["note"] = "Inventory returned non-JSON output"
        else:
            record["note"] = "Interpreter or package metadata probe failed/timed out"
        result.append(record)
    return result


def search_tools(roots, max_depth=5, max_dirs=1500):
    """Bounded opt-in discovery; never run solver candidates or follow linked directories."""
    lookup = {filename.casefold(): name for name, aliases in TOOLS.items() for alias in aliases for filename in (alias, alias + ".exe")}
    matches = {name: [] for name in TOOLS}
    notes = []
    count = 0
    for root in roots:
        root = Path(root).resolve()
        if not root.is_dir():
            notes.append(f"Search root unavailable: {root}")
            continue
        for current, dirs, files in os.walk(root, followlinks=False, onerror=lambda exc: notes.append(f"Directory could not be scanned: {exc.filename}")):
            count += 1
            here = Path(current)
            for filename in files:
                name = lookup.get(filename.casefold())
                if name:
                    path = str(here / filename)
                    if len(matches[name]) < 20 and path not in matches[name]:
                        matches[name].append(path)
            if len(here.relative_to(root).parts) >= max_depth:
                dirs[:] = []
            else:
                dirs[:] = sorted(d for d in dirs if not (here / d).is_symlink() and not getattr(here / d, "is_junction", lambda: False)())
            if count >= max_dirs:
                notes.append(f"Directory scan stopped at {max_dirs} directories; result is partial")
                return matches, notes
    return matches, notes


def inventory(workspace: Path, pythons=(), supplied=None, search_roots=(), query_opencl=False):
    supplied = supplied or {}
    engines = {}
    scanned, scan_notes = search_tools(search_roots)
    for name, aliases in TOOLS.items():
        candidates = []
        if name in supplied:
            p = Path(supplied[name]).absolute()
            if p.is_file():
                candidates.append(str(p))
        for alias in aliases:
            path = shutil.which(alias)
            if path and path not in candidates:
                candidates.append(path)
        candidates.extend(path for path in scanned[name] if path not in candidates)
        state = "found_unverified" if candidates else "not_found"
        engines[name] = {"state": state, "paths": candidates, "version": None, "note": "Path only; version, license, runtime and GPU not verified" if candidates else "Not found in PATH or supplied locations; may exist elsewhere"}
        if name in supplied and not Path(supplied[name]).is_file():
            engines[name]["note"] += "; supplied path missing or not a file"
    usage = shutil.disk_usage(workspace)
    return {
        "schema_version": 1, "checked_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "scope": "Local read-only discovery; no solver, license, import, WSL or GPU computation test",
        "hardware": {"os": platform.system(), "os_release": platform.release(), "architecture": architecture(), "logical_cpu": os.cpu_count(), "memory": memory(), "workspace_disk_free_mib": usage.free // 2**20, "gpu": graphics()},
        "python": python_inventory(pythons, workspace), "tools": engines, "search_notes": scan_notes,
        "opencl": opencl_inventory() if query_opencl else {"state": "not_queried", "note": "Use --query-opencl for current platform/device index mapping"},
        "next_step": "Select a candidate interpreter/solver; verify actual version, imports, license and a neutral small test before claiming compute readiness."
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workspace", type=Path, default=Path.cwd())
    p.add_argument("--output", type=Path, help="New report file; existing files are not overwritten")
    p.add_argument("--python", action="append", default=[])
    p.add_argument("--tool", action="append", default=[], metavar="NAME=PATH")
    p.add_argument("--search-root", action="append", type=Path, default=[], help="Opt-in bounded software directory search; candidates are not executed")
    p.add_argument("--query-opencl", action="store_true", help="Enumerate OpenCL ICD device indices; no context or computation")
    a = p.parse_args()
    supplied = {}
    for item in a.tool:
        name, sep, path = item.partition("=")
        if not sep or name not in TOOLS or not path:
            p.error(f"Use --tool NAME=PATH; supported names: {', '.join(TOOLS)}")
        supplied[name] = path
    try:
        data = inventory(a.workspace, a.python, supplied, a.search_root, a.query_opencl)
        output = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        if a.output:
            with a.output.open("x", encoding="utf-8", newline="\n") as f:
                f.write(output)
        else:
            print(output, end="")
    except (OSError, ValueError) as exc:
        p.exit(1, f"Environment probe failed: {exc}\n")
