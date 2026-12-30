"""Neutral regression tests; do not require or launch a scientific solver."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import init_project
import job_manifest
import probe_env


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "中文 project"

    def prepare(self):
        init_project.initialize(self.root)
        model = self.root / "02_models" / "water.xyz"
        model.write_text("3\nneutral water\nO 0 0 0\nH 0.958 0 0\nH -0.24 0.927 0\n", encoding="utf-8")
        task = {"id": "sp", "depends_on": [], "question": "neutral test", "model_version": "v1", "method": "test-only", "engine": "mock", "engine_version": "1", "inputs": [{"path": "02_models/water.xyz", "sha256": job_manifest.sha256(model)}], "expected_outputs": ["result.log"], "resources": {"cpu_threads": 1, "memory_mib": 100, "gpu_count": 0}, "acceptance": "test-only", "approved": False}
        return {"schema_version": 1, "tasks": [task]}

    def test_dry_init(self):
        plan = init_project.initialize(self.root, True)
        self.assertFalse(self.root.exists())
        self.assertIn("tasks.json", plan["create"])

    def test_no_overwrite(self):
        self.root.mkdir()
        existing = self.root / "AGENTS.md"
        existing.write_bytes(b"original")
        init_project.initialize(self.root)
        self.assertEqual(existing.read_bytes(), b"original")
        self.assertFalse(init_project.initialize(self.root)["create"])
        self.assertEqual(json.loads((self.root / "tasks.json").read_text())["tasks"], [])

    def test_init_conflict_preflight(self):
        self.root.mkdir()
        (self.root / "02_models").write_text("not a folder")
        with self.assertRaises(ValueError):
            init_project.initialize(self.root)
        self.assertFalse((self.root / "AGENTS.md").exists())

    def test_valid_and_dependencies(self):
        data = self.prepare()
        child = copy.deepcopy(data["tasks"][0])
        child.update(id="analysis", depends_on=["sp"])
        data["tasks"].insert(0, child)
        result = job_manifest.validate(data, self.root)
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["dependency_order"], ["sp", "analysis"])
        self.assertTrue(result["warnings"])

    def test_modified_input(self):
        data = self.prepare()
        (self.root / "02_models" / "water.xyz").write_text("modified")
        self.assertTrue(any("hash mismatch" in e for e in job_manifest.validate(data, self.root)["errors"]))

    def test_unsafe_paths(self):
        data = self.prepare()
        for name in ("../other.xyz", "C:/other.xyz", "/other.xyz", "a\\b.xyz", "a/../b", "a//b", "a/./b"):
            changed = copy.deepcopy(data)
            changed["tasks"][0]["inputs"][0]["path"] = name
            self.assertFalse(job_manifest.validate(changed, self.root)["valid"], name)

    def test_duplicate_unknown_and_cycle(self):
        data = self.prepare()
        data["tasks"][0]["depends_on"] = ["missing"]
        self.assertFalse(job_manifest.validate(data, self.root)["valid"])
        data["tasks"][0]["depends_on"] = ["sp"]
        self.assertTrue(any("cycle" in e for e in job_manifest.validate(data, self.root)["errors"]))
        data["tasks"].append(copy.deepcopy(data["tasks"][0]))
        self.assertTrue(any("duplicate" in e for e in job_manifest.validate(data, self.root)["errors"]))

    def test_invalid_resources(self):
        data = self.prepare()
        data["tasks"][0]["resources"]["cpu_threads"] = True
        self.assertFalse(job_manifest.validate(data, self.root)["valid"])

    def test_probe_no_tools(self):
        self.root.mkdir()
        with patch.object(probe_env.shutil, "which", return_value=None), patch.object(probe_env, "python_inventory", return_value=[]):
            report = probe_env.inventory(self.root)
        self.assertTrue(all(t["state"] == "not_found" for t in report["tools"].values()))
        self.assertEqual(report["hardware"]["gpu"]["state"], "unknown")

    def test_explicit_tool_is_not_executed(self):
        self.root.mkdir()
        tool = self.root / "mock.exe"
        tool.write_bytes(b"not an executable")
        with patch.object(probe_env.shutil, "which", return_value=None), patch.object(probe_env, "python_inventory", return_value=[]), patch.object(probe_env, "run", side_effect=AssertionError("should not execute")):
            report = probe_env.inventory(self.root, supplied={"gaussian": str(tool)})
        self.assertEqual(report["tools"]["gaussian"]["state"], "found_unverified")
        self.assertIsNone(report["tools"]["gaussian"]["version"])

    def test_bounded_search(self):
        folder = self.root / "vendor" / "bin"
        folder.mkdir(parents=True)
        (folder / "dmol3.exe").write_bytes(b"not executable")
        found, _ = probe_env.search_tools([self.root])
        self.assertEqual(len(found["dmol3"]), 1)
        partial, notes = probe_env.search_tools([self.root], max_dirs=1)
        self.assertFalse(partial["dmol3"])
        self.assertTrue(notes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
