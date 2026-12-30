"""Independent numerical/artifact checks; never auto-approve scientific conclusions."""
import argparse
import csv
import json
import math
import struct
from pathlib import Path

from engine_worker import parse_xyz, validate_config, write_new_json
from job_manifest import sha256
from manage_jobs import safe_path, safe_name, read_json, now


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def analyze(root, result_name):
    root = Path(root).resolve()
    errors, limitations = [], []
    report = {"schema_version": 1, "reviewed_at_utc": now(), "automated_checks_passed": False, "scientific_review": "not_reviewed", "errors": errors, "limitations": limitations}
    try:
        result_path = safe_path(root, result_name)
        record = read_json(result_path)
        report.update(result_sha256=sha256(result_path), engine=record.get("engine"))
        cfg = record["settings"]
        input_names, output_names = validate_config(cfg)
        if record.get("schema_version") != 1 or cfg["engine"] != record.get("engine") or cfg["kind"] != record.get("kind"):
            errors.append("Result schema or engine/kind mismatch")
        if record.get("completed") is not True:
            errors.append("Worker did not complete")
        if record.get("runtime", {}).get("version") != cfg["expected_version"]:
            errors.append("Runtime version mismatch")
        inputs = record.get("inputs", [])
        if len(inputs) != len(input_names) + 1 or [i["path"] for i in inputs[1:]] != input_names:
            errors.append("Missing or inconsistent input inventory")
        else:
            for i in inputs:
                path = safe_path(root, i["path"])
                if not path.is_file() or sha256(path) != i["sha256"] or path.stat().st_size != i["bytes"]:
                    errors.append(f"Input hash/size mismatch: {i['path']}")
            if read_json(safe_path(root, inputs[0]["path"])) != cfg:
                errors.append("Result settings differ from source configuration")
        if cfg["engine"] == "pyscf":
            report["energy_hartree"] = record.get("energy_hartree")
            if result_name != cfg["result_json"]:
                errors.append("Result path differs from configuration")
            if record.get("scf_converged") is not True or not finite(record.get("energy_hartree")):
                errors.append("SCF not converged or energy nonfinite")
            count = record.get("atom_count")
            if count != len(parse_xyz(safe_path(root, cfg["structure_xyz"]))):
                errors.append("Atom count mismatch")
            electrons, ab = record.get("electrons"), record.get("alpha_beta_electrons")
            if not isinstance(ab, list) or len(ab) != 2 or not all(type(v) is int and v >= 0 for v in ab) or sum(ab) != electrons or ab[0] - ab[1] != cfg["spin_2s"]:
                errors.append("Electron/spin count inconsistent")
            if record.get("actual_threads") != cfg["threads"]:
                errors.append("Actual thread count differs")
            if cfg["gradient"]:
                gradient = record.get("gradient_hartree_per_bohr")
                if not isinstance(gradient, list) or len(gradient) != count or not all(isinstance(row, list) and len(row) == 3 and all(finite(v) for v in row) for row in gradient):
                    errors.append("Gradient malformed or nonfinite")
                else:
                    maxnorm = max(math.sqrt(sum(v*v for v in row)) for row in gradient)
                    if not finite(record.get("max_gradient_norm_hartree_per_bohr")) or not math.isclose(maxnorm, record["max_gradient_norm_hartree_per_bohr"], rel_tol=1e-9, abs_tol=1e-12):
                        errors.append("Gradient norm inconsistent")
            if cfg["method"] in ("UHF", "UKS"):
                if not finite(record.get("spin_square")):
                    errors.append("Missing finite spin diagnostic")
                else:
                    s = cfg["spin_2s"] / 2
                    report["spin_square_diagnostic"] = {"actual": record["spin_square"], "nominal_pure_spin": s*(s+1)}
            limitations.extend(["SCF convergence does not prove correct electronic state, basis/method suitability or adsorption/reaction energy comparability.", "Gradient is an analytic single-point property, not geometry convergence or a minimum-frequency proof."])
        else:
            if result_name != cfg["outputs"]["result"]:
                errors.append("Result path differs from configuration")
            expected = cfg["steps"] // cfg["report_interval"]
            if record.get("actual_platform") != cfg["platform"]:
                errors.append("Actual platform differs; no fallback accepted")
            for key, property_value in cfg["platform_properties"].items():
                actual = record.get("actual_platform_properties", {}).get(key)
                if actual is None or str(actual).casefold() != property_value.casefold():
                    errors.append(f"Actual platform property differs or missing: {key}")
            if cfg["platform"] in ("CUDA", "OpenCL") and str(record.get("actual_platform_properties", {}).get("DeviceName", "")).casefold() != cfg["expected_device_name"].casefold():
                errors.append("Actual GPU device name differs from requested device")
            if record.get("actual_steps") != cfg["steps"] or record.get("trajectory_frames") != expected or record.get("sample_rows") != expected + 1:
                errors.append("MD progress/frame count mismatch")
            if type(record.get("particle_count")) is not int or record.get("particle_count", 0) <= 0 or record.get("state_xml_roundtrip_particles") != record["particle_count"]:
                errors.append("Final XML state particle count mismatch")
            expected_artifacts = set(output_names) - {result_name}
            artifacts = record.get("artifacts", [])
            if len(artifacts) != len(expected_artifacts) or {a["path"] for a in artifacts} != expected_artifacts:
                errors.append("Output artifact inventory mismatch")
            for entry in artifacts:
                path = safe_path(root, entry["path"])
                if not path.is_file() or sha256(path) != entry["sha256"] or path.stat().st_size != entry["bytes"] or entry["bytes"] <= 0:
                    errors.append(f"Artifact missing, empty, or changed: {entry['path']}")
            with safe_path(root, cfg["outputs"]["samples"]).open(encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
            if len(rows) != expected + 1:
                errors.append("CSV row count mismatch")
            else:
                for index, row in enumerate(rows):
                    step = int(row["step"])
                    values = [float(row[k]) for k in ("time_ps", "potential_kj_mol", "kinetic_kj_mol")]
                    if step != index * cfg["report_interval"] or not all(math.isfinite(v) for v in values) or not math.isclose(values[0], step * cfg["integrator"]["dt_fs"] / 1000, rel_tol=1e-8, abs_tol=1e-10):
                        errors.append(f"CSV step/time/energy mismatch at row {index}")
                        break
                if not finite(record.get("final_time_ps")) or not math.isclose(record["final_time_ps"], float(rows[-1]["time_ps"]), rel_tol=1e-8, abs_tol=1e-10):
                    errors.append("Final time differs from CSV")
                for key in ("potential_kj_mol", "kinetic_kj_mol"):
                    final = record.get("final_" + key)
                    if not finite(final) or not math.isclose(final, float(rows[-1][key]), rel_tol=1e-9, abs_tol=1e-10):
                        errors.append(f"Final {key} differs from CSV")
            with safe_path(root, cfg["outputs"]["trajectory"]).open("rb") as f:
                header = f.read(12)
            endian = "<" if len(header) == 12 and struct.unpack("<i", header[:4])[0] == 84 else ">" if len(header) == 12 and struct.unpack(">i", header[:4])[0] == 84 else None
            if not endian or header[4:8] != b"CORD" or struct.unpack(endian + "i", header[8:12])[0] != expected:
                errors.append("DCD header/frame count mismatch")
            report.update(actual_steps=record.get("actual_steps"), actual_platform=record.get("actual_platform"), trajectory_frames=record.get("trajectory_frames"))
            limitations.extend(["Header and hashes do not replace a full trajectory reader/coordinate audit.", "Serialized-state particle round trip does not demonstrate binary checkpoint restart compatibility.", "Finite short MD does not demonstrate equilibration, statistical independence, sampling convergence or force-field suitability."])
    except (OSError, ValueError, KeyError, TypeError, IndexError, struct.error) as exc:
        errors.append(f"Evidence cannot be validated: {type(exc).__name__}: {exc}")
    report["automated_checks_passed"] = not errors
    return report


def review_run(project, batch, task, result_name):
    root = safe_path(project, f"03_runs/{safe_name(batch)}/{safe_name(task)}")
    status = read_json(safe_path(root, "meta/status.json"))
    report = analyze(root / "work", result_name)
    if status.get("run_id") != f"{batch}/{task}" or status.get("state") != "exited_ok" or status.get("returncode") != 0:
        report["errors"].append("Scheduler did not record a successful process/file exit")
    else:
        expected = status.get("outputs", [])
        matches = [x for x in expected if x.get("path") == result_name]
        if len(matches) != 1 or matches[0].get("sha256") != report.get("result_sha256"):
            report["errors"].append("Result not bound to scheduler output hash")
        for entry in expected:
            path = safe_path(root / "work", entry["path"])
            if not path.is_file() or sha256(path) != entry["sha256"]:
                report["errors"].append(f"Scheduler-recorded output changed: {entry['path']}")
    report["run_id"] = status.get("run_id")
    report["automated_checks_passed"] = not report["errors"]
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--result", required=True)
    p.add_argument("--work-dir", type=Path)
    p.add_argument("--project", type=Path)
    p.add_argument("--batch")
    p.add_argument("--task")
    p.add_argument("--output", type=Path, help="New output record, never overwritten")
    a = p.parse_args()
    try:
        if a.work_dir and not any((a.project, a.batch, a.task)):
            report = analyze(a.work_dir, a.result)
        elif not a.work_dir and all((a.project, a.batch, a.task)):
            report = review_run(a.project, a.batch, a.task, a.result)
        else:
            p.error("Provide either --work-dir or all of --project --batch --task")
        if a.output:
            write_new_json(a.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["automated_checks_passed"] else 2
    except (OSError, ValueError, KeyError) as exc:
        print(f"Review not completed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
