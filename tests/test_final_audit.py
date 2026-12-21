"""Independent failure boundaries for hardware import and user-facing diagnostics."""
import json
import os
import unittest
from unittest.mock import patch

import test_project
from test_timing_recheck import BASE
from fpga_flow.advisor import timing_summary
from fpga_flow.engine import FlowEngine, _stage_input_hashes
from fpga_flow.fingerprint import sha256_file
from fpga_flow.migration import migrate_hardware
from fpga_flow.proof_outcome import classify_proof
from fpga_flow.design_review import review
from fpga_flow.optimization import _accept


class Migration(unittest.TestCase):
    def setUp(self):
        fixture=test_project.ProjectInventoryTests("test_board_profile_loads_with_external_state_and_argv_tools")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root=fixture.root
        override=self.root/"empty.toml"
        override.write_text("")
        self.enterContext(patch.dict(os.environ,FPGA_FLOW_STATE_ROOT=str(self.root/"state"),
                                    FPGA_FLOW_LOCAL_CONFIG=str(override)))
        self.engine=FlowEngine.from_file(self.root/"fpga-project.toml")
        p=self.engine.profile
        stage=p.stages["hardware"]
        self.gate="passed=1\nwns_ns=0.5\nwhs_ns=0.3\ntns_ns=0\nths_ns=0\ndrc_errors=0\ncritical_warnings=0\n"
        self.summary=BASE
        self.drc="Checks found: 1\n| EX-1 | Warning | Pipeline | 1 |\n"
        self.versions={n:"verified" for n in stage.toolchains}
        self.inputs=_stage_input_hashes(p,stage)
        self.old=self.root/"old.json"
        self.proof=self.root/"proof.json"
        self.mutate=lambda:None
        self.duplicate=False

    def execute(self):
        outputs,source_map={},{}
        p=self.engine.profile
        for i,logical in enumerate(p.stages["hardware"].outputs):
            f=self.root/f"old-{i}"
            f.write_text(self.gate if logical.endswith("qor_gate.tsv") else
                         self.summary if logical.endswith("timing_summary.rpt") else
                         self.drc if logical.endswith("drc.rpt") else "hardware")
            outputs[f.name]=sha256_file(f)
            source_map[logical]=f.name
        if self.duplicate:
            a,b=list(source_map)[:2]
            source_map[b]=source_map[a]
        self.old.write_text(json.dumps(dict(stage="hardware",status="succeeded",target=p.default_target,
            inputs=self.inputs,tool_versions=self.versions,outputs=outputs,evidence=outputs)))
        self.proof.write_text(json.dumps(dict(review="checked",hardware_configuration_equivalent=True,
            legacy_record_sha256=sha256_file(self.old),outputs=source_map)))
        def probe(*args):
            self.mutate()
            return self.versions,{}
        with patch.object(self.engine,"_probe_stage_toolchains",side_effect=probe):
            return migrate_hardware(self.engine,self.old,self.proof)

    def test_verified(self):
        record=self.execute()
        self.assertEqual(record["status"],"succeeded")
        self.assertEqual(len(record["outputs"]),6)

    def test_duplicate_mapping(self):
        self.duplicate=True
        with self.assertRaisesRegex(ValueError,"Duplicate migration output"):
            self.execute()

    def test_stale_input(self):
        self.mutate=lambda:(self.root/"src/top.sv").write_text("module changed; endmodule")
        with self.assertRaisesRegex(ValueError,"changed during"):
            self.execute()
        self.assertFalse(self.engine.store.stage_record(self.engine.store.load(),"hardware"))

    def test_conflicting_gates(self):
        valid=self.gate
        for gate in ("passed=0\n"+valid,valid.replace("0.5","inf"),valid.replace("0.5","0.6"),
                     valid+"pulse_failing=2\n",valid.replace("drc_errors=0","drc_errors=1")):
            self.gate=gate
            with self.subTest(gate=gate),self.assertRaises(ValueError):
                self.execute()

    def test_raw_pulse_failure(self):
        self.summary=BASE.replace("0.430 0.000 0 1","-0.430 -0.430 1 1")
        with self.assertRaisesRegex(ValueError,"Legacy timing"):
            self.execute()

    def test_raw_drc(self):
        for drc in ("",self.drc.replace("1\n","2\n"),self.drc.replace("Warning","Critical Warning")):
            self.drc=drc
            with self.subTest(drc=drc),self.assertRaisesRegex(ValueError,"DRC"):
                self.execute()


class EvidenceBoundaries(unittest.TestCase):
    def test_global_json_survives_subparser_defaults(self):
        from fpga_flow.cli import build_parser
        parser = build_parser()
        for cmd in ("verify-optimization missing --receipt-sha256 no", "inspect missing",
                    "manifest-preview --project-root . --manifest missing",
                    "manifest-apply --project-root . --manifest missing", "migrate-config --source missing",
                    "amd-doc-search timing", "vivado-diagnose"):
            with self.subTest(cmd=cmd):
                self.assertTrue(parser.parse_args(["--json", *cmd.split()]).json_output)
                self.assertTrue(parser.parse_args([*cmd.split(), "--json"]).json_output)
                self.assertFalse(parser.parse_args(cmd.split()).json_output)

    def test_contradictory_timing(self):
        for row in ("0.500 -0.4 0 1","0.500 0 1 1","-0.1 0 0 1"):
            with self.assertRaises(ValueError):
                timing_summary(BASE.replace("0.500 0.000 0 1",row).splitlines())

    def test_invalid_metrics(self):
        base=dict(lut=60,ff=20,dsp=0,bram=2,wns_ns=.2,whs_ns=.1,wpws_ns=.5,
                  setup_failing=0,hold_failing=0,pulse_failing=0)
        goal=dict(priority=["lut"],minimum_gain=1,limits={})
        for delta in (dict(lut=-1),dict(tns_ns=-.1),dict(tpws_ns=float("inf"))):
            self.assertFalse(_accept(base,dict(base,lut=55)|delta,goal))

    def test_first_problem(self):
        a=dict(valid=True,ready=True,payload="a")
        b=dict(a,payload="b")
        row=review("stream",dict(reference=[a],candidate=[b,dict(a,ready=False),b]))
        self.assertEqual((row["reason"],row["transaction"]),("payload",0))

    def test_malformed_proof(self):
        for obj in (None,dict(steps=None),dict(steps=[{}]),dict(steps=[None])):
            self.assertEqual(classify_proof(".",obj)["status"],"conflict")
