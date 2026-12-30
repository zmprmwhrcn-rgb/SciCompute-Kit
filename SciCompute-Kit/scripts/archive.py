"""Archive one terminal toolkit run from an explicit file allowlist, with SHA-256 checks."""
import argparse
import hashlib
import json
import os
import uuid
import zipfile
from pathlib import Path

from job_manifest import relative_path, sha256
from manage_jobs import TERMINAL, file_record, now, read_json, safe_name, safe_path


def collect(project, batch, task_id, extra=()):
    directory = safe_path(project, f"03_runs/{safe_name(batch)}/{safe_name(task_id)}")
    task = read_json(safe_path(directory, "meta/task.json"))
    status = read_json(safe_path(directory, "meta/status.json"))
    if status.get("state") not in TERMINAL or status.get("run_id") != f"{batch}/{task_id}":
        raise ValueError("Only matching terminal run records can be archived")
    files, notes = {}, []
    def add(relative, expected=None, optional=False):
        path = safe_path(directory, relative)
        if optional and not path.exists():
            notes.append(f"Absent: {relative}")
            return
        rec = file_record(path, relative)
        if expected is not None and expected != rec["sha256"]:
            raise ValueError(f"File changed since run record: {relative}")
        if relative.casefold() in {x.casefold() for x in files}:
            raise ValueError(f"Duplicate archive path: {relative}")
        files[relative] = (path, rec)

    for relative in ("meta/task.json", "meta/execution.json", "meta/status.json"):
        add(relative)
    # Keep immutable input snapshots from this run, not live project source files.
    completed_process = "returncode" in status
    snapshots = {x["path"]: x["sha256"] for x in status.get("inputs", [])}
    for entry in task["inputs"]:
        rel = entry["path"]
        if completed_process and rel not in snapshots:
            raise ValueError(f"Missing recorded input: {rel}")
        expected = snapshots.get(rel, entry["sha256"])
        add(f"inputs/{rel}", expected, optional=not completed_process)
    # Preserve process logs and declared outputs only; undecided extra files are not traversed.
    logs = {x["path"]: x["sha256"] for x in status.get("logs", [])}
    for rel in ("stdout.log", "stderr.log"):
        if completed_process and rel not in logs:
            raise ValueError(f"Missing recorded log: {rel}")
        add(f"meta/{rel}", logs.get(rel), optional=not completed_process)
    expected_outputs = set(task["expected_outputs"])
    seen_outputs = set()
    for entry in status.get("outputs", []):
        rel = entry["path"]
        if rel not in expected_outputs or rel in seen_outputs:
            raise ValueError(f"Undeclared or duplicate recorded output: {rel}")
        seen_outputs.add(rel)
        add(f"work/{rel}", entry["sha256"])
    if status["state"] == "exited_ok" and seen_outputs != expected_outputs:
        raise ValueError("Successful exit lacks expected outputs")
    for rel in extra:
        if not relative_path(rel):
            raise ValueError(f"Invalid extra work path: {rel!r}")
        if rel in seen_outputs:
            continue
        add(f"work/{rel}")
        notes.append(f"Explicit additional file; hashed at archiving, not at solver exit: {rel}")
    if not completed_process:
        notes.append("Task did not reach a recorded process exit; archive documents partial evidence only")
    return files, {"schema_version": 1, "run_id": status["run_id"], "archive_created_at_utc": now(), "run_state": status["state"], "scientific_review": status["scientific_review"], "notes": notes, "files": [rec for _, rec in files.values()]}


def verify_archive(path):
    with zipfile.ZipFile(path, "r") as z:
        names = z.namelist()
        if len(set(n.casefold() for n in names)) != len(names) or any(not relative_path(n) for n in names):
            raise ValueError("Unsafe or duplicate archive names")
        if z.testzip() is not None:
            raise ValueError("ZIP CRC verification failed")
        manifest = json.loads(z.read("archive_manifest.json"))
        expected = {e["path"]: e for e in manifest["files"]}
        if len(expected) != len(manifest["files"]) or set(names) != set(expected) | {"archive_manifest.json"}:
            raise ValueError("Archive file list mismatch")
        for name, entry in expected.items():
            h = hashlib.sha256()
            size = 0
            with z.open(name) as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    h.update(block)
                    size += len(block)
            if h.hexdigest() != entry["sha256"] or size != entry["bytes"]:
                raise ValueError(f"Archive content mismatch: {name}")
    return {"verified": True, "run_id": manifest["run_id"], "files": len(expected), "archive_sha256": sha256(Path(path))}


def archive_run(project, batch, task_id, extra=(), label=None):
    project = Path(project).resolve()
    files, manifest = collect(project, batch, task_id, extra)
    destination = safe_path(project, f"05_archive/{safe_name(batch)}")
    destination.mkdir(parents=True, exist_ok=True)
    stem = safe_name(task_id) + (f"-{safe_name(label)}" if label else "")
    final = safe_path(destination, f"{stem}.zip")
    if final.exists():
        raise ValueError("Archive already exists; do not overwrite. Use an explicit label for a new revision.")
    temp = safe_path(destination, f".{stem}.{uuid.uuid4().hex}.partial")
    with zipfile.ZipFile(temp, "x", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for relative, (path, _) in files.items():
            z.write(path, relative)
        z.writestr("archive_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    result = verify_archive(temp)
    # Detect changes during archive construction, including concurrent scientific review edits.
    for relative, (path, record) in files.items():
        if sha256(path) != record["sha256"]:
            raise ValueError(f"Source changed while archiving: {relative}; partial archive retained")
    # Never overwrite an existing archive, including on POSIX.
    if os.name == "nt":
        os.rename(temp, final)
    else:
        os.link(temp, final)
        temp.unlink()
    result["archive"] = str(final)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    create = sub.add_parser("create")
    create.add_argument("--project", type=Path, required=True)
    create.add_argument("--batch", required=True)
    create.add_argument("--task", required=True)
    create.add_argument("--extra", action="append", default=[])
    create.add_argument("--label")
    verify = sub.add_parser("verify")
    verify.add_argument("archive", type=Path)
    a = p.parse_args()
    try:
        result = archive_run(a.project, a.batch, a.task, a.extra, a.label) if a.action == "create" else verify_archive(a.archive)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        p.exit(1, f"Archive not completed: {exc}\n")


if __name__ == "__main__":
    main()
