"""Portable schema/plan/review tests; synthetic evidence, not solver validation."""
import copy
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import adapter_plan
import engine_worker as engine
import job_manifest
import manage_jobs
import review_results as review


class AdapterTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name) / "通用测试"
        self.root.mkdir()

    def put(self, name, value):
        p = self.root / name
        if isinstance(value, dict):
            p.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
        elif isinstance(value, bytes):
            p.write_bytes(value)
        else:
            p.write_text(value, encoding="utf-8")
        return p

    def pyscf_config(self):
        self.put("h2.xyz", "2\nneutral\nH 0 0 0\nH 0 0 0.74\n")
        cfg = {"schema_version": 1, "engine": "pyscf", "expected_version": "example-version", "kind": "single_point", "structure_xyz": "h2.xyz", "method": "RKS", "xc": "pbe", "basis": "sto-3g", "charge": 0, "spin_2s": 0, "grid_level": 1, "threads": 1, "memory_mib": 128, "max_cycle": 30, "conv_tol_hartree": 1e-8, "density_fit": False, "gradient": True, "result_json": "result.json"}
        self.put("config.json", cfg)
        return cfg

    def record(self, cfg, inputs):
        return {"schema_version": 1, "engine": cfg["engine"], "kind": cfg["kind"], "settings": cfg, "inputs": [manage_jobs.file_record(self.root / p, p) for p in ("config.json", *inputs)], "runtime": {"version": cfg["expected_version"]}, "completed": True, "scientific_review": "not_reviewed"}

    def pyscf_result(self, cfg):
        record = self.record(cfg, ["h2.xyz"])
        record.update(scf_converged=True, energy_hartree=-1.1, atom_count=2, electrons=2, alpha_beta_electrons=[1, 1], actual_threads=1, gradient_hartree_per_bohr=[[0.0,0.0,0.01],[0.0,0.0,-0.01]], max_gradient_norm_hartree_per_bohr=0.01)
        self.put("result.json", record)
        return record

    def openmm_config(self):
        self.put("system.xml", "synthetic-system")
        self.put("water.pdb", "synthetic-pdb")
        cfg = {"schema_version": 1, "engine": "openmm", "expected_version": "example-version", "kind": "md", "system_xml": "system.xml", "initial_pdb": "water.pdb", "platform": "Reference", "platform_properties": {}, "threads": 1, "integrator": {"kind": "verlet", "dt_fs": 1}, "initialize_velocities": {"temperature_k": 10, "seed": 1}, "steps": 4, "report_interval": 2, "wrap_positions": False, "outputs": {"result": "result.json", "samples": "samples.csv", "trajectory": "trajectory.dcd", "state": "final.xml", "checkpoint": "final.chk"}}
        self.put("config.json", cfg)
        return cfg

    def openmm_result(self, cfg):
        self.put("samples.csv", "step,time_ps,potential_kj_mol,kinetic_kj_mol\n0,0,0,1\n2,0.002,0,1\n4,0.004,0,1\n")
        self.put("trajectory.dcd", struct.pack("<i4si", 84, b"CORD", 2) + b"synthetic payload, not actual trajectory")
        self.put("final.xml", "synthetic-state")
        self.put("final.chk", b"synthetic-checkpoint")
        record = self.record(cfg, ["system.xml", "water.pdb"])
        record.update(actual_platform="Reference", actual_platform_properties={}, actual_steps=4, trajectory_frames=2, sample_rows=3, particle_count=3, state_xml_roundtrip_particles=3, final_time_ps=0.004, final_potential_kj_mol=0, final_kinetic_kj_mol=1, artifacts=[manage_jobs.file_record(self.root / path, path) for path in cfg["outputs"].values() if path != "result.json"])
        self.put("result.json", record)
        return record

    def test_xyz_strict(self):
        self.pyscf_config()
        self.assertEqual(len(engine.parse_xyz(self.root / "h2.xyz")), 2)
        self.put("bad.xyz", "2\ncomment\nH NaN 0 0\nH 0 0 1\n")
        with self.assertRaisesRegex(ValueError, "nonfinite"):
            engine.parse_xyz(self.root / "bad.xyz")
        self.put("bad.xyz", "1\ncomment\nH 0 0 0\nH 0 0 1\n")
        with self.assertRaisesRegex(ValueError, "count"):
            engine.parse_xyz(self.root / "bad.xyz")

    def test_pyscf_config_rejects_invalid_spin_and_paths(self):
        cfg = self.pyscf_config()
        invalid = copy.deepcopy(cfg)
        invalid["spin_2s"] = 1
        with self.assertRaisesRegex(ValueError, "closed-shell"):
            engine.validate_config(invalid)
        invalid = copy.deepcopy(cfg)
        invalid["result_json"] = "../result.json"
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            engine.validate_config(invalid)

    def test_pyscf_valid_review_distinguishes_science(self):
        cfg = self.pyscf_config()
        self.pyscf_result(cfg)
        result = review.analyze(self.root, "result.json")
        self.assertTrue(result["automated_checks_passed"], result)
        self.assertEqual(result["scientific_review"], "not_reviewed")

    def test_pyscf_rejects_nonconvergence_and_wrong_gradient(self):
        cfg = self.pyscf_config()
        record = self.pyscf_result(cfg)
        record["scf_converged"] = False
        record["max_gradient_norm_hartree_per_bohr"] = 10
        self.put("result.json", record)
        result = review.analyze(self.root, "result.json")
        self.assertFalse(result["automated_checks_passed"])
        self.assertTrue(any("SCF not converged" in e for e in result["errors"]))
        self.assertTrue(any("Gradient norm" in e for e in result["errors"]))

    def test_config_input_tamper(self):
        cfg = self.pyscf_config()
        self.pyscf_result(cfg)
        self.put("h2.xyz", "2\nchanged\nH 0 0 0\nH 0 0 0.8\n")
        self.assertTrue(any("hash/size mismatch" in e for e in review.analyze(self.root, "result.json")["errors"]))

    def test_explicit_worker_approval_and_no_overwrite(self):
        self.pyscf_config()
        with self.assertRaisesRegex(ValueError, "explicit"):
            engine.run_config("config.json", self.root)
        self.put("result.json", "existing")
        with patch.object(engine, "doctor", side_effect=AssertionError("must not import")), self.assertRaisesRegex(ValueError, "overwrite"):
            engine.run_config("config.json", self.root, confirm=True)

    def plan(self, cfg, approved=False, **kwargs):
        return adapter_plan.prepare(self.root, "config.json", "neutral", "test", "check evidence", python=sys.executable, memory_mib=256, cpu_budget=1, memory_budget_mib=256, system_reserve_mib=0, disk_reserve_mib=0, approved=approved, **kwargs)

    def test_plan_has_hashes_and_default_unapproved(self):
        cfg = self.pyscf_config()
        with patch.object(engine, "doctor", side_effect=AssertionError("planning cannot import solver")):
            manifest, plan = self.plan(cfg)
        self.assertFalse(manifest["tasks"][0]["approved"])
        self.assertIn("--worker-sha256", plan["jobs"]["neutral"]["argv"])
        info = adapter_plan.save_plan(self.root, "tasks.json", "plan.json", manifest, plan)
        self.assertEqual(info["manifest_sha256"], job_manifest.sha256(self.root / "tasks.json"))
        with self.assertRaisesRegex(ValueError, "unapproved"):
            manage_jobs.preflight(self.root, self.root / "tasks.json", self.root / "plan.json", "batch")

    def test_openmm_requires_frame_divisibility_and_explicit_platform(self):
        cfg = self.openmm_config()
        cfg["steps"] = 3
        with self.assertRaisesRegex(ValueError, "divisible"):
            engine.validate_config(cfg)
        cfg["steps"] = 4
        cfg["platform"] = "automatic"
        with self.assertRaisesRegex(ValueError, "explicit"):
            engine.validate_config(cfg)

    def test_openmm_gpu_plan_refused_until_verified(self):
        cfg = self.openmm_config()
        cfg["platform"] = "OpenCL"
        cfg["platform_properties"] = {"DeviceIndex": "0", "OpenCLPlatformIndex": "1"}
        cfg["expected_device_name"] = "example GPU"
        self.put("config.json", cfg)
        with self.assertRaisesRegex(ValueError, "GPU adapter scheduling"):
            self.plan(cfg)

    def test_opencl_plan_and_live_memory_guard(self):
        cfg = self.openmm_config()
        cfg.update(platform="OpenCL", platform_properties={"DeviceIndex": "0", "OpenCLPlatformIndex": "1"},
                   expected_device_name="NVIDIA example GPU")
        self.put("config.json", cfg)
        manifest, plan = self.plan(cfg, approved=True, gpu_id=2, gpu_memory_mib=512,
                                   gpu_reserve_mib=128, confirm_gpu_selection=True)
        self.assertEqual(manifest["tasks"][0]["resources"]["gpu_count"], 1)
        self.assertEqual(plan["jobs"]["neutral"]["gpu_ids"], [2])
        self.assertEqual(plan["jobs"]["neutral"]["opencl_device_index"], 0)
        adapter_plan.save_plan(self.root, "tasks.json", "plan.json", manifest, plan)
        gpu = {"index": "2", "name": cfg["expected_device_name"], "total_mib": "8192", "free_mib": "1000"}
        driver = {"state": "found_unverified", "devices": [gpu]}
        cl = {"state": "found_unverified", "platforms": [{"index": 1, "name": "NVIDIA CUDA",
              "devices": [{"index": 0, "name": cfg["expected_device_name"]}]}]}
        with patch.object(manage_jobs, "graphics", return_value=driver), patch.object(manage_jobs, "opencl_inventory", return_value=cl), patch.object(manage_jobs, "memory", return_value={"available_mib": 4096, "total_mib": 8192}):
            prepared = manage_jobs.preflight(self.root, self.root/"tasks.json", self.root/"plan.json", "batch")
            self.assertTrue(manage_jobs.can_start(prepared, "neutral", {}, self.root)[0])
            gpu["free_mib"] = "639"
            self.assertIn("insufficient", manage_jobs.can_start(prepared, "neutral", {}, self.root)[1])
            gpu["free_mib"] = "N/A"
            self.assertIn("unavailable", manage_jobs.can_start(prepared, "neutral", {}, self.root)[1])
            gpu["free_mib"] = "1000"
            gpu["total_mib"] = "639"
            with self.assertRaisesRegex(ValueError, "exceeds"):
                manage_jobs.preflight(self.root, self.root/"tasks.json", self.root/"plan.json", "batch")
            gpu["total_mib"] = "8192"
            cl["platforms"][0]["index"] = 0
            self.assertIn("mapping changed", manage_jobs.can_start(prepared, "neutral", {}, self.root)[1])
            cl["platforms"][0]["index"] = 1
            driver["devices"].append({**gpu, "index": "3"})
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                manage_jobs.preflight(self.root, self.root/"tasks.json", self.root/"plan.json", "batch")

    def test_gpu_settings_rejected_for_cpu_and_unverified_cuda(self):
        cfg = self.openmm_config()
        with self.assertRaisesRegex(ValueError, "CPU job"):
            self.plan(cfg, gpu_id=0)
        cfg.update(platform="CUDA", platform_properties={"DeviceIndex": "0"}, expected_device_name="NVIDIA example GPU")
        self.put("config.json", cfg)
        with self.assertRaisesRegex(ValueError, "single NVIDIA OpenCL"):
            self.plan(cfg, gpu_id=0, gpu_memory_mib=512, gpu_reserve_mib=128, confirm_gpu_selection=True)

    def test_opencl_requires_explicit_platform_and_device(self):
        cfg = self.openmm_config()
        cfg["platform"] = "OpenCL"
        cfg["platform_properties"] = {"DeviceIndex": "0"}
        cfg["expected_device_name"] = "example GPU"
        with self.assertRaisesRegex(ValueError, "OpenCLPlatformIndex"):
            engine.validate_config(cfg)

    def test_openmm_review_and_output_tampering(self):
        cfg = self.openmm_config()
        self.openmm_result(cfg)
        self.assertTrue(review.analyze(self.root, "result.json")["automated_checks_passed"])
        self.put("final.chk", b"changed-checkpoint")
        self.assertTrue(any("changed" in e for e in review.analyze(self.root, "result.json")["errors"]))

    def test_openmm_dcd_header_and_platform_mismatch(self):
        cfg = self.openmm_config()
        record = self.openmm_result(cfg)
        record["actual_platform"] = "CPU"
        self.put("trajectory.dcd", struct.pack("<i4si", 84, b"CORD", 1) + b"fake")
        record["artifacts"] = [manage_jobs.file_record(self.root / r["path"], r["path"]) for r in record["artifacts"]]
        self.put("result.json", record)
        errors = review.analyze(self.root, "result.json")["errors"]
        self.assertTrue(any("platform differs" in e for e in errors))
        self.assertTrue(any("DCD header" in e for e in errors))


if __name__ == "__main__":
    unittest.main(verbosity=2)
