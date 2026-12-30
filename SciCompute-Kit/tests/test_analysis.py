"""Known-answer tests for small independent analyses."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import analyze_data as a


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def put(self, name, contents):
        p = self.root / name
        p.write_text(contents, encoding="utf-8")
        return p

    def test_signed_energy(self):
        spec = {"unit":"eV", "method":"synthetic", "reference":"combined minus fragments",
                "terms":[{"label":"complex","coefficient":1,"energy":-12,"source":"synthetic"},
                         {"label":"surface","coefficient":-1,"energy":-8,"source":"synthetic"},
                         {"label":"guest","coefficient":-1,"energy":-3,"source":"synthetic"}]}
        result = a.energy(self.put("energy.json", json.dumps(spec)))
        self.assertAlmostEqual(result["difference"]["eV"], -1)
        self.assertAlmostEqual(result["difference"]["kJ/mol"], -a.EV_TO_KJ_MOL)
        spec["terms"][0]["energy"] = "NaN"
        with self.assertRaisesRegex(ValueError, "finite"):
            a.energy(self.put("bad.json", json.dumps(spec)))

    def test_energy_hartree_conversion_and_source(self):
        spec = {"unit":"hartree", "method":"synthetic", "reference":"A-B",
                "terms":[{"label":"A","coefficient":1,"energy":-1.25,"source":"A"},
                         {"label":"B","coefficient":-1,"energy":-1,"source":"B"}]}
        self.assertAlmostEqual(a.energy(self.put("e.json", json.dumps(spec)))["difference"]["hartree"], -0.25)
        spec["terms"][1]["source"] = ""
        with self.assertRaisesRegex(ValueError, "source"):
            a.energy(self.put("bad.json", json.dumps(spec)))

    def test_pair_distance_direct_and_periodic(self):
        p = self.put("atoms.xyz", "2\nframe 1\nH 0 0 0\nH 9 0 0\n2\nframe 2\nH 0 0 0\nH 8 0 0\n")
        direct = a.distance(p, [1,2], "angstrom", direct=True)
        self.assertEqual([r["distance"] for r in direct["frames"]], [9,8])
        periodic = a.distance(p, [1,2], "angstrom", box=[10,10,10])
        self.assertEqual([r["distance"] for r in periodic["frames"]], [1,2])
        self.assertEqual(periodic["statistics"]["mean"], 1.5)

    def test_invalid_xyz_and_indices(self):
        p = self.put("bad.xyz", "2\nframe 1\nH 0 0 0\nH 1 0 0\n2\nframe 2\nO 0 0 0\nH 1 0 0\n")
        with self.assertRaisesRegex(ValueError, "order"):
            a.distance(p, [1,2], "angstrom", direct=True)
        with self.assertRaisesRegex(ValueError, "range"):
            a.distance(p, [1,3], "angstrom", direct=True)
        with self.assertRaisesRegex(ValueError, "boundary"):
            a.distance(p, [1,2], "angstrom")

    def test_series_cutoff(self):
        p = self.put("series.csv", "time_ps,energy\n0,100\n1,2\n2,4\n3,6\n")
        result = a.series(p, "energy", "kJ/mol", "time_ps", "ps", 1)
        self.assertEqual(result["discarded_rows"], 1)
        self.assertEqual(result["selected_time_range"], [1,3])
        self.assertEqual(result["statistics"], {"count":3,"mean":4,"sample_sd":2,"min":2,"max":6})

    def test_series_rejects_bad_time_and_nonfinite(self):
        p = self.put("bad.csv", "t,value\n0,1\n0,2\n")
        with self.assertRaisesRegex(ValueError, "increasing"):
            a.series(p, "value", "nm", "t", "ps")
        p = self.put("bad.csv", "t,value\n0,nan\n")
        with self.assertRaisesRegex(ValueError, "finite"):
            a.series(p, "value", "nm")

    def test_single_sample_has_no_sample_sd(self):
        p = self.put("single.csv", "value\n5\n")
        self.assertIsNone(a.series(p, "value", "nm")["statistics"]["sample_sd"])
