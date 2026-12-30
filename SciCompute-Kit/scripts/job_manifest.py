"""Validate a task manifest; no computation is executed."""
import argparse
import hashlib
import json
import re
from pathlib import Path, PureWindowsPath, PurePosixPath

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else _hash(f)


def _hash(file):
    h = hashlib.sha256()
    for block in iter(lambda: file.read(1024 * 1024), b""):
        h.update(block)
    return h.hexdigest()


def relative_path(value: str) -> bool:
    if not isinstance(value, str) or not value.strip() or "\\" in value or ":" in value:
        return False
    return not PurePosixPath(value).is_absolute() and not PureWindowsPath(value).drive and all(
        component not in ("", ".", "..") and not component.endswith((" ", "."))
        and not any(c in component for c in '<>"|?*') and not any(ord(c) < 32 for c in component)
        and not re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", component.split(".")[0], re.I)
        for component in value.split("/")
    )


def validate(data, project: Path) -> dict:
    errors = []
    warnings = []
    root = project.resolve()
    top = {"valid": False, "dry_run": True, "errors": errors, "warnings": warnings, "task_count": 0, "dependency_order": []}
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1 or not isinstance(data.get("tasks"), list):
        errors.append("Expected schema_version 1 and tasks array")
        return top
    top["task_count"] = len(data["tasks"])
    if not root.is_dir():
        errors.append("Project directory does not exist")
    ids, deps = set(), {}
    for index, task in enumerate(data["tasks"]):
        prefix = f"tasks[{index}]"
        if not isinstance(task, dict):
            errors.append(f"{prefix}: expected object")
            continue
        tid = task.get("id")
        if not isinstance(tid, str) or not ID.fullmatch(tid) or not relative_path(tid) or tid.casefold() in ids:
            errors.append(f"{prefix}: invalid or duplicate id")
            continue
        ids.add(tid.casefold())
        prefix = tid
        for key in ("question", "model_version", "method", "engine", "engine_version", "acceptance"):
            if not isinstance(task.get(key), str) or not task[key].strip():
                errors.append(f"{prefix}: missing {key}")
        if type(task.get("approved")) is not bool:
            errors.append(f"{prefix}: approved must be boolean")
        elif not task["approved"]:
            warnings.append(f"{prefix}: not approved; do not submit")
        if task.get("engine_version") == "unknown":
            warnings.append(f"{prefix}: engine version unknown; verify before submission")
        dep = task.get("depends_on")
        if not isinstance(dep, list) or not all(isinstance(x, str) and ID.fullmatch(x) for x in dep) or len(set(dep)) != len(dep):
            errors.append(f"{prefix}: invalid dependencies")
            dep = []
        deps[tid] = dep
        inputs = task.get("inputs")
        if not isinstance(inputs, list) or not inputs:
            errors.append(f"{prefix}: at least one input required")
        else:
            seen = set()
            for entry in inputs:
                if not isinstance(entry, dict) or not relative_path(entry.get("path")):
                    errors.append(f"{prefix}: unsafe input path")
                    continue
                name = entry["path"]
                expected = entry.get("sha256")
                if name.casefold() in seen:
                    errors.append(f"{prefix}: duplicate input {name}")
                seen.add(name.casefold())
                if not isinstance(expected, str) or not SHA.fullmatch(expected):
                    errors.append(f"{prefix}: invalid SHA-256 for {name}")
                    continue
                try:
                    path = (root / name).resolve()
                    if not path.is_relative_to(root) or not path.is_file():
                        errors.append(f"{prefix}: missing or out-of-project input {name}")
                    elif sha256(path) != expected:
                        errors.append(f"{prefix}: hash mismatch for {name}")
                except (OSError, ValueError) as exc:
                    errors.append(f"{prefix}: cannot read {name}: {exc}")
        outputs = task.get("expected_outputs")
        if not isinstance(outputs, list) or not outputs or not all(relative_path(x) for x in outputs):
            errors.append(f"{prefix}: expected_outputs must contain safe relative paths")
        elif len({x.casefold() for x in outputs}) != len(outputs):
            errors.append(f"{prefix}: duplicate expected outputs")
        resources = task.get("resources")
        if not isinstance(resources, dict):
            errors.append(f"{prefix}: missing resources")
        else:
            for key, minimum in (("cpu_threads", 1), ("memory_mib", 1), ("gpu_count", 0)):
                value = resources.get(key)
                if type(value) is not int or value < minimum:
                    errors.append(f"{prefix}: invalid {key}")
    for tid, values in deps.items():
        for dep in values:
            if dep not in deps:
                errors.append(f"{tid}: unknown dependency {dep}")
    remaining = {tid: set(values) for tid, values in deps.items()}
    order = []
    while remaining:
        ready = sorted(tid for tid, values in remaining.items() if not values)
        if not ready:
            if not errors:
                errors.append("Dependency cycle detected")
            break
        order.extend(ready)
        for tid in ready:
            del remaining[tid]
        for values in remaining.values():
            values.difference_update(ready)
    top["dependency_order"] = order
    top["valid"] = not errors
    return top


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("manifest", type=Path)
    p.add_argument("--project", type=Path, required=True)
    a = p.parse_args()
    try:
        result = validate(json.loads(a.manifest.read_text(encoding="utf-8-sig")), a.project)
    except (OSError, ValueError) as exc:
        p.exit(1, f"Manifest could not be read: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["valid"] else 1)
