"""Stage boundaries, denial paths and receipt corruption without external tools."""
from contextlib import nullcontext
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fpga_flow import staged
from fpga_flow.fingerprint import sha256_file,sha256_json


class StagedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root/"gate.v").write_text("module gate; endmodule")
        (self.root/"timing.xdc").write_text("create_clock -name clk -period 10.000 [get_ports clk]\n")
        self.engine = SimpleNamespace(
            profile=SimpleNamespace(root=self.root,project_id="p",iteration_policy={},release_policy={}),
            store=SimpleNamespace(_safe_output_path=lambda *s:self.root.joinpath("out",*s)),
            _mutation_guard=lambda *_:nullcontext())
        self.runs = []
        self.limit = 0
        self.refuse = self.fault = None
        self.environment = {"version":"2025.2.1","threads":4,"init_paths":[]}
        for obj,name,fn in ((staged,"_snapshot",self.snapshot),(staged.sessions,"_supervise",self.supervise),
                            (staged,"metrics",self.metric),
                            (staged.sessions,"environment",lambda tool: dict(self.environment))):
            p = patch.object(obj,name,side_effect=fn)
            p.start()
            self.addCleanup(p.stop)

    def snapshot(self, engine, campaign, variant, place, route, report_paths):
        rtl = sha256_file(self.root/"gate.v")
        context = dict(version=1,top="gate",part="xc7z020clg400-1",script=sha256_file(staged.TCL),
                       xdc=sha256_file(self.root/"timing.xdc"),tool={"path":"vivado"})
        options = dict(synth="Default",opt="Default",place=place,route=route,report=str(report_paths))
        return dict(variant=variant, context=context, design_id=rtl, context_id=sha256_json([context,options]),
                    rtl_sha256=rtl,proof_id="p",source="gate.v",constraints="timing.xdc",
                    options=options,limits={"wns_ns":{"min":self.limit}})

    def metric(self, directory):
        self.assertEqual((directory/"timing.rpt").read_text(),"report")
        return {"setup_failing":0,"hold_failing":0,"pulse_failing":0,"wns_ns":.5}

    def supervise(self, work, command, phases, environment, deadline, session, result, publish, validate):
        self.assertNotIn("launch_runs"," ".join(command))
        self.assertEqual((work/"parent.dcp").exists(),phases[0]!="synth")
        result["commands_launched"] = True
        result["vivado_invocations"] += 1
        for stage in phases:
            result["launched_stages"].append(stage)
            self.runs.append(stage)
            if self.refuse == stage or self.fault=="pre-write" and stage=="route":
                raise ValueError("Injected")
            out = work/stage
            out.mkdir()
            if self.fault=="mid-write" and stage=="route":
                (out/"stage.dcp").write_bytes(b"partial")
                raise ValueError("Injected")
            self.artifacts(out,stage)
            if self.fault=="pre-receipt" and stage=="route":
                raise ValueError("Injected")
            validate()
            publish(stage,f"STAGED_BEGIN {stage}\nSTAGED_PASS {stage} 2025.2.1\n",
                    dict(phase=stage, first=phases[0], elapsed_seconds=1,observed=environment))
            if self.fault=="post-receipt" and stage=="route":
                raise ValueError("Injected")

    def artifacts(self, cwd, stage):
        if stage == "report":
            for name in staged.REPORTS:
                (cwd/name).write_text("report")
            labels = ("no_clock constant_clock pulse_width_clock unconstrained_internal_endpoints "
                      "multiple_clock generated_clocks loops latch_loops partial_input_delay "
                      "partial_output_delay no_input_delay no_output_delay").split()
            (cwd/"checks.rpt").write_text("\n".join(f"{i}. checking {v} (0)" for i,v in enumerate(labels)))
        else:
            with ZipFile(cwd/"stage.dcp","w") as archive:
                archive.writestr("dcp.xml",'<Checkpoint><PRODUCT Name="Vivado v2025.2.1"/>'
                                 '<Part Name="xc7z020clg400-1"/><Top Name="gate"/></Checkpoint>')
                archive.writestr("phase",stage)

    def request(self, **opts):
        return staged.staged(self.engine,"campaign.json","test",**opts)

    def execute(self, **opts):
        cfg = {"max_implementations":1, **opts}
        p = self.request(**cfg)
        self.assertEqual(p["status"],"planned",p)
        return self.request(**cfg,mode="run",plan_id=p["plan_id"])

    def test_resume_and_rescore(self):
        first = self.execute(stop="place")
        self.assertEqual(first["status"],"passed",first)
        self.assertEqual(self.runs,["synth","opt","place"])
        second = self.execute(start="route")
        self.assertEqual(second["status"],"passed",second)
        self.assertEqual(second["launched_stages"],["route","report"])
        self.assertEqual(second["metrics"]["seconds"],5)
        self.runs.clear()
        self.assertTrue(self.execute(max_implementations=0)["cache_hit"])
        self.limit = 1
        rejected = self.execute(max_implementations=0)
        self.assertEqual(rejected["measured_status"],"rejected")
        self.assertEqual(rejected["evidence_id"],second["evidence_id"])
        self.assertEqual(self.runs,[])
        self.limit = 0
        report = self.execute(start="report",report_paths=2,max_implementations=0)
        self.assertEqual(report["implementations"],0)
        self.assertEqual(self.runs,["report"])
        self.assertNotEqual(second["evidence_id"],report["evidence_id"])

    def test_plan_bounds(self):
        for opts in ({},{"start":"opt","max_implementations":1},{"max_implementations":True},
                     {"report_paths":0},{"budget_seconds":0},{"start":"report","stop":"synth"},
                     {"mode":"run","max_implementations":1}):
            self.assertEqual(self.request(**opts)["status"],"blocked")
        p = self.request(max_implementations=1)
        (self.root/"gate.v").write_text("changed")
        self.assertEqual(self.request(mode="run",max_implementations=1,plan_id=p["plan_id"])["status"],"blocked")
        self.assertEqual(self.runs,[])

    def test_corrupt_dcp(self):
        p = self.execute(stop="place")
        path = self.root/p["steps"][1]["path"]
        (path/"stage.dcp").write_bytes(b"stale")
        self.assertEqual(self.request(start="route",max_implementations=1)["status"],"blocked")
        self.assertEqual(self.runs,["synth","opt","place"])

    def test_interrupted_route_never_falls_back(self):
        self.refuse="route"
        self.assertEqual(self.execute()["status"],"failed")
        self.assertEqual(self.runs,["synth","opt","place","route"])
        self.assertEqual(self.request(start="report")["status"],"blocked")
        self.refuse=None
        self.assertEqual(self.execute(start="route")["status"],"passed")
        self.assertEqual(self.runs[-2:],["route","report"])

    def test_recipe_change_and_unsafe_constraints(self):
        self.assertEqual(self.execute()["status"],"passed")
        self.assertEqual(self.request(route="Explore",max_implementations=1)["needs"],["route","report"])
        self.assertEqual(self.request(place="Explore",max_implementations=1)["needs"],["place","route","report"])
        xdc = self.root/"timing.xdc"
        xdc.write_text("create_clock -name clk -period 8 [get_ports clk]\n")
        self.assertEqual(self.request(start="place",max_implementations=1)["status"],"blocked")
        xdc.write_text("source extra.tcl")
        with self.assertRaises(ValueError):
            staged._xdc(xdc)

    def test_no_clock_fails_even_when_slack_passes(self):
        p = self.execute()
        directory = self.root / p["steps"][-1]["path"]
        checks = directory/"checks.rpt"
        checks.write_text(checks.read_text().replace("no_clock (0)","no_clock (1)"))
        with self.assertRaisesRegex(ValueError,"internal timing coverage"):
            staged._coverage(directory)

    def test_fault_boundaries(self):
        for index, point in enumerate(("pre-write","mid-write","pre-receipt","post-receipt","report-failed")):
            with self.subTest(point=point):
                self.environment["case"] = index
                self.runs.clear()
                self.fault = point
                self.refuse = "report" if point=="report-failed" else None
                failed = self.execute(session="fused")
                self.assertEqual(failed["status"],"failed",failed)
                self.fault = self.refuse = None
                self.runs.clear()
                resume = self.execute(session="fused")
                self.assertEqual(resume["status"],"passed",resume)
                self.assertEqual(self.runs,["report"] if index>=3 else ["route","report"])

    def test_fusion_and_reopen(self):
        first = self.execute(session="fused",split_after=["place"])
        self.assertEqual(first["vivado_invocations"],2)
        self.assertEqual(first["session_plan"],[["synth","opt","place"],["route","report"]])
        self.assertEqual(self.request(session="separate")["status"],"blocked")
        reopened = self.execute(session="fused",split_after=["place"],start="report",
                                max_implementations=0,audit_reopen=True)
        self.assertEqual(reopened["launched_stages"],["report"])
        self.assertEqual(reopened["audit"]["status"],"passed")
        self.assertEqual(first["steps"][-2],dict(reopened["steps"][-2],cache_hit=False))
        self.assertNotEqual(first["evidence_id"],reopened["evidence_id"])
        self.assertEqual(self.request(session="fused",split_after=["place"])["evidence_id"],first["evidence_id"])

    def test_environment_drift_and_archive(self):
        first = self.execute()
        self.environment["init_input"]="other"
        self.assertEqual(self.request()["status"],"blocked")
        self.assertEqual(self.request(session="archive",mode="run",plan_id=first["plan_id"])["status"],"blocked")
        self.assertEqual(self.request(placed_sha256="a"*64,start="synth")["status"],"blocked")
        self.assertEqual(self.request(placed_sha256="a"*64,start="route",max_implementations=1)["status"],"blocked")
        self.assertEqual(self.request(session="fused",audit_reopen=True,max_implementations=1)["status"],"blocked")

    def test_unknown_initializers(self):
        init = self.root/"init.tcl"
        init.write_text("source $runtime/changing.tcl")
        with self.assertRaises(ValueError):
            staged.sessions._initializers([init])
        with self.assertRaises(ValueError):
            staged.sessions._observed("Sourcing tcl script 'unknown'\n",self.environment)

    def test_report_disagreement_cannot_pass_an_audit(self):
        self.execute(session="fused")
        produce = self.artifacts
        def changed(out,stage):
            produce(out,stage)
            if stage=="report":
                (out/"routing.rpt").write_text("changed route information")
        self.artifacts = changed
        checked = self.execute(session="fused",start="report",max_implementations=0,audit_reopen=True)
        self.assertEqual(checked["status"],"failed")
        self.assertEqual([r["file"] for r in checked["audit"]["reports"] if not r["identical"]],["routing.rpt"])
        self.assertEqual(self.request(session="fused",start="report",audit_reopen=True)["status"],"blocked")
