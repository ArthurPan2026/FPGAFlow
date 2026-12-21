"""Snapshot drift, explicit diagnostics and conservative resource gates."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from importlib.util import find_spec
from unittest.mock import patch

from fpga_flow.decision import capability_draft, options, prepare, validate_plan
from fpga_flow.engine import FlowEngine
from fpga_flow.fingerprint import FingerprintError, request_snapshot, sha256_file
from fpga_flow.intake import project_manifest_template
from fpga_flow.iteration import _review_inputs, _state_dir, IterationError


class Workspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root/"work.sv"
        self.source.write_bytes(b"module demo; endmodule\n")


class TestReadSnapshot(Workspace):
    def test_same_request_only_and_nested_boundaries(self):
        sha = sha256_file(self.source)
        with patch("fpga_flow.fingerprint._trusted_devices",return_value={self.source.stat().st_dev}):
            with request_snapshot() as first:
                self.assertEqual(sha,sha256_file(self.source))
                watched = first.files[self.source][2]
                with request_snapshot() as separate:
                    self.assertEqual(sha,sha256_file(self.source))
                self.assertEqual(sha,sha256_file(self.source))
            self.assertEqual(first.stats()["calls"],2)
            self.assertEqual(first.stats()["hits"],int(watched))
            self.assertEqual(first.stats()["hash_reads"],1 if watched else 3)
            self.assertEqual(separate.stats()["hits"],0)
            self.source.write_bytes(b"module next; endmodule\n")
            with request_snapshot() as second:
                self.assertNotEqual(sha,sha256_file(self.source))
            self.assertEqual(second.stats()["hits"],0)

    def test_mutate_restore_mtime_and_rename(self):
        for op in ("restore","rename","remove"):
            self.source.write_bytes(b"1111")
            info = self.source.stat()
            with self.subTest(op=op), self.assertRaises(FingerprintError):
                with request_snapshot():
                    sha256_file(self.source)
                    if op == "restore":
                        self.source.write_bytes(b"2222")
                        os.utime(self.source,ns=(info.st_atime_ns, info.st_mtime_ns))
                    elif op == "rename":
                        alt = self.root/"replacement"
                        alt.write_bytes(b"1111")
                        alt.replace(self.source)
                    else:
                        self.source.unlink()

    def test_untrusted_and_aliased_storage(self):
        with patch("fpga_flow.fingerprint._trusted_devices",return_value=set()):
            with request_snapshot() as report:
                sha256_file(self.source)
                sha256_file(self.source)
            self.assertEqual(report.stats()["hits"],0)
            self.assertEqual(report.stats()["hash_reads"],3)
            # Model a remote attribute cache returning stale stat data.
            with patch("fpga_flow.fingerprint._signature", return_value=(1,2,1,4,5,6)):
                with self.assertRaisesRegex(FingerprintError,"contents changed"):
                    with request_snapshot():
                        sha256_file(self.source)
                        self.source.write_bytes(b"module typo; endmodule\n")
                        sha256_file(self.source)

    def test_restored_attributes_cannot_hide_a_write(self):
        from fpga_flow.fingerprint import _signature
        sig = _signature(self.source.stat())
        with patch("fpga_flow.fingerprint._signature", return_value=sig), self.assertRaises(FingerprintError):
            with request_snapshot():
                sha256_file(self.source)
                self.source.write_bytes(b"module next; endmodule\n")
                sha256_file(self.source)

    def test_hard_links_are_rechecked(self):
        alias = self.root/"alias"
        try:
            os.link(self.source,alias)
        except OSError as exc:
            self.skipTest(str(exc))
        with request_snapshot() as report:
            sha256_file(alias)
            sha256_file(alias)
        self.assertFalse(report.stats()["hits"])
        with self.assertRaises(FingerprintError):
            with request_snapshot():
                sha256_file(alias)
                self.source.write_bytes(b"alias drift")

    def test_first_read_detects_mutation(self):
        real = os.fstat
        def changed(fd):
            result = real(fd)
            if result.st_ino == self.source.stat().st_ino:
                with self.source.open("ab") as stream:
                    stream.write(b"!")
            return result
        with self.assertRaises(FingerprintError):
            with request_snapshot(),patch("fpga_flow.fingerprint.os.fstat",side_effect=changed):
                sha256_file(self.source)


@unittest.skipUnless(find_spec("jsonschema"),"requires simulation validation")
class TestPlanningView(Workspace):
    def setUp(self):
        super().setUp()
        root = self.root
        policy = patch.dict(os.environ, {"FPGA_FLOW_STATE_ROOT":str(root/"state"),
                                        "XDG_STATE_HOME":str(root/"empty")})
        policy.start()
        self.addCleanup(policy.stop)
        resolve = patch("shutil.which",return_value=sys.executable)
        resolve.start()
        self.addCleanup(resolve.stop)
        (root/"test.py").write_text("print('ok')")
        command = json.dumps([sys.executable,"test.py","--jobs=2"])
        conf = project_manifest_template({"project_root":str(root),"summary":{}},project_id="plan")
        conf = conf.replace("[workflow.stages]\n",
                "[workflow.stages.checked]\nkind='test'\ninputs=['test.py','work.sv']\n"
                "outputs=['build/fpga-flow/checked.txt']\ncommand="+command+"\n")
        conf = conf.replace("[workflow.suites]\n","[workflow.suites]\nrequired=['checked']\n")
        path = root/"fpga-project.toml"
        path.write_text(conf,encoding="utf-8")
        self.engine = FlowEngine.from_file(path)
        pin = _review_inputs(self.engine.profile,["checked"])["checked"]
        self.spec = {"version":1,"stages":{"checked":{"action":"xsim","contract":pin["contract"],
            "reserve_mib":512,"workers":2,"scripts":{"test.py":sha256_file(root/"test.py")}}}}
        self.save()
        (root/"simulation.json").write_text(json.dumps({"version":1,"suites":{"probe":{
            "top":"demo","sources":["work.sv"],"pass":"SIM_PASS","backends":["iverilog"],
            "four_state":False,"vendor":False}}}))

    def save(self):
        (self.root/"verification.json").write_text(json.dumps(self.spec))

    def plan(self, *, persist=False, **limits):
        return prepare(self.engine,["work.sv"],goal="quick-validation",limits=limits,
                       stages=[],suites=["required"],rationale="test",task_id=None,persist=persist)

    def test_diagnostic_retains_coverage(self):
        full = self.plan()
        self.assertEqual(full["minimum_budget"]["jobs"],2)
        self.assertEqual(full["status"],"blocked")
        partial = self.plan(diagnostic_only=True)
        self.assertEqual(partial["status"],"ready")
        self.assertEqual(partial["required"], full["required"])
        self.assertEqual(partial["remaining"],["stage/checked"])
        self.assertEqual([r["id"] for r in partial["nodes"]],["sim/probe"])
        self.assertEqual(self.plan(jobs=2)["status"],"ready")
        with self.assertRaises(IterationError):
            options({"diagnostic_only":"yes"})

    def test_drift_blocks_and_draft_never_authorizes(self):
        (self.root/"test.py").write_text("print('changed')")
        data = self.plan(jobs=2)
        self.assertIn("adapter-changed:checked", data["blockers"])
        draft=capability_draft(self.engine,["checked"])
        self.assertFalse(draft["authorized"])
        self.assertEqual(draft["draft"]["checked"]["observed_workers_option"],2)
        self.assertEqual(self.plan(jobs=2)["status"],"blocked")
        self.assertEqual(self.plan(jobs=2,diagnostic_only=True)["status"],"ready")

    def test_stable_approval_without_cost_fields(self):
        first = self.plan(jobs=2,persist=True)
        second = self.plan(jobs=2)
        self.assertEqual(first["plan_id"],second["plan_id"])
        different = self.plan(jobs=2,budget_id="new")
        self.assertNotEqual(first["plan_id"],different["plan_id"])
        self.assertEqual(first["execution_key"],different["execution_key"])
        saved = json.loads((_state_dir(self.engine)/"plans"/(first["plan_id"]+".json")).read_text())
        self.assertNotIn("timing",saved)
        self.assertNotIn("telemetry",saved)
        self.assertIn("snapshot",first["timing"])
        validate_plan(self.engine,saved)
        with self.assertRaises(IterationError):
            options({"budget_id":"../escape"})

    def test_proof_reservation_and_checked_cache(self):
        (self.root/"campaign.json").write_text('{"variants":{"one":"work.sv"},"top":"demo",'
                                                '"reference":"work.sv","properties":"work.sv"}')
        proof = dict(proof_campaign="campaign.json",proof_variant="one",jobs=2)
        with patch("fpga_flow.decision.proof_identity",return_value={"test":1}), \
             patch("fpga_flow.decision._proof_ready",return_value=False) as cached:
            for seconds in (299,359,360):
                cold = self.plan(**proof,budget_seconds=seconds)
                self.assertIn("proof-time-budget",cold["blockers"])
                self.assertEqual(cold["minimum_budget"]["proof_command_seconds"],360)
            self.assertEqual(self.plan(**proof,budget_seconds=361)["status"],"ready")
            cached.return_value=True
            hot = self.plan(**proof,budget_seconds=299)
            self.assertEqual(hot["status"],"ready")
            self.assertEqual(hot["minimum_budget"]["proof_command_seconds"],0)
            cached.return_value=False
            with self.assertRaisesRegex(IterationError,"receipt"):
                validate_plan(self.engine,hot)
