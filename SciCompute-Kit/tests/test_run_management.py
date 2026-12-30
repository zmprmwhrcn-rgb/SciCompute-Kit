"""Synthetic local process/queue/archive tests; no scientific solver or private data."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import archive
import job_manifest
import manage_jobs as jobs


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "中文 空格项目"
        self.project.mkdir()
        (self.project / "input.txt").write_text("neutral", encoding="utf-8")
        self.manifest_path = self.project / "tasks.json"
        self.plan_path = self.project / "execution.json"
        self.memory_patch = patch.object(jobs, "memory", return_value={"total_mib": 4096, "available_mib": 3000})
        self.memory_patch.start()
        self.addCleanup(self.memory_patch.stop)

    def task(self, tid="a", deps=None, approved=True):
        return {"id": tid, "depends_on": deps or [], "question": "synthetic check", "model_version": "v1", "method": "Python placeholder", "engine": "python", "engine_version": sys.version.split()[0], "inputs": [{"path": "input.txt", "sha256": job_manifest.sha256(self.project / "input.txt")}], "expected_outputs": ["output.txt"], "resources": {"cpu_threads": 1, "memory_mib": 32, "gpu_count": 0}, "acceptance": "output exists (not scientific)", "approved": approved}

    def prepare(self, tasks, commands=None, previous=None):
        commands, previous = commands or {}, previous or {}
        self.manifest_path.write_text(json.dumps({"schema_version": 1, "tasks": tasks}), encoding="utf-8")
        default = "from pathlib import Path; Path('output.txt').write_text(Path('input.txt').read_text() + '-done')"
        plan = {"schema_version": 1, "manifest_sha256": job_manifest.sha256(self.manifest_path), "limits": {"cpu_threads": 1, "memory_mib": 128, "system_memory_reserve_mib": 64, "disk_reserve_mib": 1, "gpu_ids": []}, "jobs": {t["id"]: {"argv": [sys.executable, "-c", commands.get(t["id"], default)], "gpu_ids": [], **({"previous_run": previous[t["id"]]} if t["id"] in previous else {})} for t in tasks}}
        self.plan_path.write_text(json.dumps(plan), encoding="utf-8")
        return plan

    def execute(self, batch="b1", **kwargs):
        return jobs.run_batch(self.project, self.manifest_path, self.plan_path, batch, confirm=True, poll_seconds=0.02, resource_wait_seconds=0, **kwargs)

    def test_plan_does_not_launch_or_write(self):
        self.prepare([self.task()])
        with patch.object(jobs.subprocess, "Popen", side_effect=AssertionError("execution forbidden")):
            result = jobs.preflight(self.project, self.manifest_path, self.plan_path, "b1")
        self.assertEqual(result["order"], ["a"])
        self.assertFalse((self.project / "03_runs").exists())

    def test_approval_and_confirm(self):
        self.prepare([self.task(approved=False)])
        with self.assertRaisesRegex(ValueError, "unapproved"):
            self.execute()
        self.prepare([self.task()])
        with self.assertRaisesRegex(ValueError, "explicit"):
            jobs.run_batch(self.project, self.manifest_path, self.plan_path, "b1")
        self.assertFalse((self.project / "03_runs").exists())

    def test_manifest_hash_binding(self):
        self.prepare([self.task()])
        with self.manifest_path.open("a", encoding="utf-8") as f:
            f.write("\n")
        with self.assertRaisesRegex(ValueError, "manifest hash"):
            self.execute()

    def test_success_and_dependency_and_auto_archive(self):
        self.prepare([self.task("a"), self.task("b", ["a"])])
        states = self.execute(auto_archive=True)
        for tid in ("a", "b"):
            self.assertEqual(states[tid]["state"], "exited_ok")
            self.assertEqual(states[tid]["scientific_review"], "not_reviewed")
            receipt = archive.verify_archive(self.project / "05_archive/b1" / f"{tid}.zip")
            self.assertTrue(receipt["verified"])
        self.assertLessEqual(states["a"]["ended_at_utc"], states["b"]["started_at_utc"])
        self.assertEqual((self.project / "input.txt").read_text(), "neutral")
        self.assertEqual(len(jobs.inspect_batch(self.project, "b1")["states"]), 2)
        self.assertFalse((self.project / "03_runs/.scheduler-lock").exists())

    def test_failure_blocks_dependent_and_retry_needs_lineage(self):
        self.prepare([self.task("a"), self.task("b", ["a"])], {"a": "raise SystemExit(3)"})
        states = self.execute(auto_archive=True)
        self.assertEqual(states["a"]["returncode"], 3)
        self.assertEqual(states["a"]["state"], "failed")
        self.assertEqual(states["b"]["state"], "deferred")
        self.assertTrue(archive.verify_archive(self.project / "05_archive/b1/a.zip")["verified"])
        self.prepare([self.task("a")])
        with self.assertRaisesRegex(ValueError, "previous_run required"):
            self.execute("b2")
        self.prepare([self.task("a")], previous={"a": "b1/a"})
        self.assertEqual(self.execute("b2")["a"]["state"], "exited_ok")

    def test_exit_zero_without_output_is_failed(self):
        self.prepare([self.task()], {"a": "pass"})
        state = self.execute()["a"]
        self.assertEqual(state["returncode"], 0)
        self.assertEqual(state["state"], "failed")
        self.assertEqual(state["missing_outputs"], ["output.txt"])

    def test_resource_shortage_defers(self):
        self.prepare([self.task()])
        with patch.object(jobs, "memory", return_value={"total_mib": 4096, "available_mib": 1}), patch.object(jobs.subprocess, "Popen", side_effect=AssertionError("must not launch")):
            state = self.execute()["a"]
        self.assertEqual(state["state"], "deferred")

    def test_cpu_and_gpu_reservations(self):
        self.prepare([self.task("a"), self.task("b")])
        prepared = jobs.preflight(self.project, self.manifest_path, self.plan_path, "b1")
        self.assertFalse(jobs.can_start(prepared, "b", {"a": object()}, self.project)[0])
        prepared["limits"]["cpu_threads"] = 2
        prepared["jobs"]["a"]["gpu_ids"] = [0]
        prepared["jobs"]["b"]["gpu_ids"] = [0]
        self.assertEqual(jobs.can_start(prepared, "b", {"a": object()}, self.project)[1], "GPU reservation")

    def test_lock_and_batch_collision(self):
        self.prepare([self.task()])
        lock = self.project / "03_runs/.scheduler-lock"
        lock.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "lock present"):
            self.execute()
        lock.rmdir()
        self.execute()
        with self.assertRaisesRegex(ValueError, "Batch already exists"):
            self.execute()

    def test_archive_explicit_allowlist_and_tamper(self):
        self.prepare([self.task()], {"a": "from pathlib import Path; Path('output.txt').write_text('ok'); Path('other.bin').write_text('extra')"})
        self.execute()
        first = archive.archive_run(self.project, "b1", "a")
        import zipfile
        with zipfile.ZipFile(first["archive"]) as z:
            self.assertNotIn("work/other.bin", z.namelist())
        with self.assertRaisesRegex(ValueError, "already exists"):
            archive.archive_run(self.project, "b1", "a")
        second = archive.archive_run(self.project, "b1", "a", ["other.bin"], "extra")
        with zipfile.ZipFile(second["archive"]) as z:
            self.assertIn("work/other.bin", z.namelist())
        (self.project / "03_runs/b1/a/work/output.txt").write_text("modified")
        with self.assertRaisesRegex(ValueError, "changed since run"):
            archive.archive_run(self.project, "b1", "a", label="changed")

    def test_archive_payload_hash_rejects_rewritten_zip(self):
        import zipfile
        self.prepare([self.task()])
        self.execute()
        original = archive.archive_run(self.project, "b1", "a")["archive"]
        altered = self.project / "altered.zip"
        with zipfile.ZipFile(original) as src, zipfile.ZipFile(altered, "x") as dst:
            for name in src.namelist():
                dst.writestr(name, b"changed" if name == "work/output.txt" else src.read(name))
        with self.assertRaisesRegex(ValueError, "content mismatch"):
            archive.verify_archive(altered)

    def test_path_collision_and_reserved_name(self):
        task = self.task()
        task["expected_outputs"] = ["input.txt"]
        self.prepare([task])
        with self.assertRaisesRegex(ValueError, "colliding"):
            self.execute()
        self.assertFalse(job_manifest.relative_path("CON.txt"))
        self.assertFalse(job_manifest.relative_path("dir/LPT1"))

    def test_current_process_identity(self):
        import os
        state = jobs.process_identity(os.getpid())
        self.assertEqual(state["state"], "live")
        self.assertTrue(state["token"])
        self.assertEqual(jobs.check_identity(os.getpid(), state["token"]), "matching_live")
        self.assertEqual(jobs.check_identity(os.getpid(), "wrong-token"), "pid_reused")

    def test_background_and_graceful_stop(self):
        self.prepare([self.task("a"), self.task("b", ["a"])], {"a": "import time; from pathlib import Path; time.sleep(1.5); Path('output.txt').write_text('ok')"})
        receipt = jobs.start_background(self.project, self.manifest_path, self.plan_path, "background", confirm=True, poll_seconds=0.03, resource_wait_seconds=0)
        self.assertTrue(receipt["scheduler_pid"])
        status_path = self.project / "03_runs/background/a/meta/status.json"
        deadline = time.monotonic() + 10
        requested = False
        while time.monotonic() < deadline:
            try:
                status = jobs.read_json(status_path)
                if status["state"] == "running" and jobs.check_identity(status["pid"], status["process_identity"]["token"]) == "matching_live":
                    jobs.request_stop(self.project, "background", confirm=True)
                    requested = True
                    break
                if status["state"] in jobs.TERMINAL:
                    break
            except (FileNotFoundError, PermissionError):
                pass
            time.sleep(0.03)
        self.assertTrue(requested, "background scheduler did not reach verified running state")
        lock = self.project / "03_runs/.scheduler-lock"
        while lock.exists() and time.monotonic() < deadline:
            time.sleep(0.03)
        self.assertFalse(lock.exists(), "scheduler did not drain")
        states = {s["task_id"]: s["state"] for s in jobs.inspect_batch(self.project, "background")["states"]}
        self.assertEqual(states, {"a": "exited_ok", "b": "deferred"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
