"""Read-only workload replay and synthetic policy checks."""
import csv
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = spec_from_file_location("iteration_audit",ROOT/"scripts/audit_iterations.py")
AUDIT = module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


class AuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.csv = self.root/"history.csv"
        self.runs = self.root/"runs.jsonl"
        self.logs = self.root/"markers.jsonl"
        self.sample = ["project", "20260101T000000Z-1111111111", 10, "succeeded", "review"]
        self.write_csv([self.sample])

    def write_csv(self,rows):
        with self.csv.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(AUDIT.COLUMNS)
            writer.writerows(rows)

    @staticmethod
    def lines(path, rows):
        path.write_text("".join(json.dumps(r)+"\n" for r in rows),encoding="utf-8")

    def test_anonymous_cases(self):
        example = ROOT/"examples/iteration-audit.json"
        result = AUDIT.fixtures(example)
        self.assertTrue(result["passed"])
        self.assertGreaterEqual(result["count"], 8)
        cases = json.loads(example.read_text(encoding="utf-8"))
        cases[0]["evidence"]["subject"] = "changed"
        path = self.root/"cases.json"
        path.write_text(json.dumps(cases),encoding="utf-8")
        self.assertFalse(AUDIT.fixtures(path)["passed"])

    def test_no_double_count_or_label_leakage(self):
        self.write_csv([self.sample,self.sample,["other",*self.sample[1:]]])
        out = AUDIT.audit(self.csv,max_implementations=1)
        self.assertEqual(out["stages"]["stage_seconds"],20)
        self.assertEqual(out["deduplicated_rows"],1)
        self.assertIsNone(out["actual_savings_seconds"])
        self.assertIsNone(out["avoided_seconds"])
        self.assertEqual(out["policy_scenario"]["unknown"],2)
        self.write_csv([[*self.sample[:-1],"repeated"],["other",*self.sample[1:]]])
        revised = AUDIT.audit(self.csv,max_implementations=1)
        self.assertEqual(out["records"],revised["records"])
        self.assertEqual(out["findings"],revised["findings"])

    def test_counts_only_explicit_attempts(self):
        route = "route_design completed successfully"
        place = "place_design completed successfully"
        events = [place,route,route,"# log_step "+AUDIT.RETRY]
        self.assertEqual(AUDIT.markers(events)["implementation_lower_bound"],1)
        self.assertEqual(AUDIT.markers(events+[AUDIT.RETRY])["implementation_lower_bound"],1)
        self.lines(self.logs,[[*self.sample[:2],events+[AUDIT.RETRY,place,route]]])
        report = AUDIT.audit(self.csv,logs=self.logs,max_implementations=1)
        self.assertEqual(report["policy_scenario"]["would_exceed"],1)
        self.assertEqual(report["stages"]["stage_seconds"],10)
        self.assertIsNone(report["actual_savings_seconds"])
        self.assertEqual(report["policy_scenario"]["historical_authorization"],"unknown")

    def test_future_foreign_or_cached_results_cannot_establish_reuse(self):
        def run(project,uid,begin,end,hit,fp="fp"):
            return [project,uid,"build","hardware",f"2026-01-01T00:00:{begin:02}Z",
                    f"2026-01-01T00:00:{end:02}Z",10,"succeeded",hit,fp,""]
        self.lines(self.runs,[run(*self.sample[:2],1,11,False),run("project","early",2,4,True),
                              run("project","early-again",5,7,True),run("other","foreign",20,21,True),
                              run("project","after",20,21,True),run("project","other",22,23,True,"new")])
        hits = AUDIT.audit(self.csv,runs=self.runs)["cache_hits"]
        self.assertEqual(hits["count"],5)
        self.assertEqual(hits["prior_matches"],1)
        self.assertEqual(hits["eligibility"],"unknown")
        self.assertIsNone(hits["wrong_reuse_count"])

    def test_conflict_and_nonfinite_cost_rejected(self):
        self.write_csv([self.sample,[*self.sample[:2],11,*self.sample[3:]]])
        with self.assertRaises(ValueError):
            AUDIT.audit(self.csv)
        self.write_csv([[*self.sample[:2],"nan",*self.sample[3:]]])
        with self.assertRaises(ValueError):
            AUDIT.audit(self.csv)

    def test_checklist_anchors_are_not_passing_tests(self):
        refs = self.root/"cases.csv"
        refs.write_text("ID,依据或夹具\nA01,"+self.sample[1]+"\nA02,fixture\n",encoding="utf-8")
        result = AUDIT.audit(self.csv,acceptance=refs)
        self.assertEqual(result["checklist"]["linked"],["A01"])
        self.assertEqual(result["checklist"]["unlinked"],["A02"])
        self.assertFalse(result["checklist"]["links_are_tests"])
