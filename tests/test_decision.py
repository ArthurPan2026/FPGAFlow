"""The bounded planner must fail closed even if an adapter calls a route a test."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fpga_flow.decision import options
from fpga_flow.decision_run import inspect, _action
from fpga_flow.engine import FlowEngine
from fpga_flow.intake import project_manifest_template
from fpga_flow.iteration import (IterationError, plan_iteration, execute_iteration_plan,
                                 _review_inputs, _state_dir)


class DecisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name).resolve()
        (root/"test.py").write_text("print('ok')")
        (root/"work.sv").write_text("module top; endmodule")
        policy = patch.dict(os.environ, {"FPGA_FLOW_STATE_ROOT":str(root/"state"),
                                        "XDG_STATE_HOME":str(root/"empty")})
        policy.start()
        self.addCleanup(policy.stop)
        conf=project_manifest_template({"project_root":str(root),"summary":{}},project_id="gate")
        commands=[]
        for name,needs in (("smoke",[]),("route",["smoke"])):
            commands.append(f"[workflow.stages.{name}]\nkind='test'\nneeds={json.dumps(needs)}\n"
                            f"inputs=['work.sv','test.py']\noutputs=['build/fpga-flow/{name}.txt']\n"
                            f"command={json.dumps([sys.executable,'test.py',name])}\n")
        conf=conf.replace("[workflow.stages]\n","\n".join(commands))
        conf=conf.replace("[workflow.suites]\n","[workflow.suites]\nall=['smoke','route']\nquick=['smoke']\n")
        path=root/"fpga-project.toml"
        path.write_text(conf)
        self.engine=FlowEngine.from_file(path)
        pin=_review_inputs(self.engine.profile,["smoke","route"])
        from fpga_flow.fingerprint import sha256_file
        self.config={"version":1,"stages":{k:dict(contract=v["contract"],action="ooc" if k=="route" else "host",
                        scripts={"test.py":sha256_file(root/"test.py")},reserve_mib=256) for k,v in pin.items()}}
        self.save()

    def save(self):
        (self.root/"verification.json").write_text(json.dumps(self.config))

    def plan(self,*changes,**limits):
        return plan_iteration(self.engine,changed_paths=["work.sv",*changes],additional_suites=["all"],limits=limits)

    def test_bounded_validate_refuses_before_launch(self):
        from fpga_flow.engine import FlowError
        self.config["dispatch"] = {"guard_stages":["smoke"]}
        self.config["stages"]["smoke"].update(cold_seconds=90, covers=["boot"])
        self.save()
        with patch("fpga_flow.decision_run._one") as launch:
            with self.assertRaises(FlowError):
                self.engine.validate("quick")
            with self.assertRaises(FlowError):
                self.engine.validate("quick", full_reason="  ")
            result = self.engine.validate("quick", budget_id="test", budget_seconds=10)
            self.assertEqual(result["status"], "incomplete")
            self.assertEqual(result["deferred"]["smoke"]["covers"], ["boot"])
            self.assertFalse(result["commands_launched"])
            launch.assert_not_called()
        with patch.object(self.engine, "_execute_schedule", return_value=[]):
            self.assertEqual(self.engine.validate("quick", full_reason="release review")["full_reason"],
                             "release review")

    def test_budget_shared_with_fast_plan_and_no_rationale_reset(self):
        from fpga_flow.decision import prepare
        self.config["dispatch"] = {"guard_stages":["smoke"]}
        self.config["stages"]["smoke"]["cold_seconds"] = 1
        self.save()
        with patch("fpga_flow.decision_run._one",return_value={"status":"passed"}) as launch:
            first = self.engine.validate("quick",budget_id="daily",budget_seconds=10)
            self.assertEqual(first["status"],"passed")
            self.config["stages"]["smoke"]["cold_seconds"] = 11
            self.save()
            other = prepare(self.engine, [], goal="quick-validation", task_id=None,
                            limits={"budget_id":"daily","budget_seconds":300},
                            stages=[], suites=["quick"], rationale="second request")
            second = execute_iteration_plan(self.engine,other["plan_id"])
            self.assertLessEqual(second["remaining_seconds"],10)
            self.assertEqual(second["status"],"incomplete")
            self.assertEqual(launch.call_count,1)

    def test_guarded_fast_execution_requires_shared_account(self):
        from fpga_flow.decision import prepare
        from fpga_flow import knowledge
        self.assertIn("仿真预算", knowledge.query("show", "BUILD-018")["item"]["title"])
        self.config["dispatch"] = {"guard_stages":["smoke"]}
        self.config["stages"]["smoke"]["cold_seconds"] = 1
        self.save()
        plan = prepare(self.engine, [], goal="quick-validation", task_id=None,
                       limits={}, stages=[], suites=["quick"], rationale="check")
        result = execute_iteration_plan(self.engine, plan["plan_id"])
        self.assertFalse(result["commands_launched"])
        self.assertIn("--budget-id", result["reason"])

    def test_estimates_ignore_cache_and_failures(self):
        from fpga_flow.decision import admission_cost
        rows = [dict(status="succeeded",elapsed_seconds=i) for i in range(1,11)]
        rows.extend([dict(status="failed",elapsed_seconds=999),
                     dict(status="succeeded",cache_hit=True,elapsed_seconds=999)])
        self.assertEqual(admission_cost(rows,{}),(9,"p90"))
        self.assertEqual(admission_cost(rows[:2],{}),(2,"observed-max"))
        self.assertEqual(admission_cost([],{"cold_seconds":80}),(80,"cold"))

    def test_requires_every_action_and_every_changed_path(self):
        self.assertIn("implementation-budget",self.plan()["blockers"])
        p=self.plan("unknown.sv",max_implementations=1)
        self.assertIn("unmapped:unknown.sv",p["blockers"])
        self.config["stages"]["route"]["action"]="host"
        self.save()
        self.assertIn("implementation-action:route",self.plan()["blockers"])
        (self.root/"test.py").write_text("print('drift')")
        self.assertIn("adapter-changed:smoke",self.plan()["blockers"])

    def test_duplicate_owner_and_short_failure(self):
        p=self.plan(max_implementations=1)
        self.assertEqual(len(p["nodes"]),2)
        self.assertEqual(p["status"],"ready",p)
        with self.engine._mutation_guard(_action(p)),patch.object(self.engine,"_dispatch") as dispatch:
            result=execute_iteration_plan(self.engine,p["plan_id"])
            self.assertEqual(result["status"],"running")
            dispatch.assert_not_called()
        with patch.object(self.engine,"_execute_schedule",side_effect=ValueError("negative smoke")) as call:
            with self.assertRaisesRegex(ValueError,"negative smoke"):
                execute_iteration_plan(self.engine,p["plan_id"])
            self.assertEqual(call.call_count,1)
            self.assertEqual(call.call_args.args[1],["smoke"])
        self.assertEqual(inspect(self.engine,p["plan_id"])["remaining_implementations"],1)

    def test_budget_consumption_survives_an_exception(self):
        p=self.plan(max_implementations=1)
        def run(engine,node,*args):
            if node["stage"]=="route":
                raise ValueError("implementation failed")
            return {"status":"passed"}
        with patch("fpga_flow.decision_run._one",side_effect=run):
            with self.assertRaisesRegex(ValueError,"implementation failed"):
                execute_iteration_plan(self.engine,p["plan_id"])
            self.assertEqual(inspect(self.engine,p["plan_id"])["remaining_implementations"],0)
            self.assertEqual(execute_iteration_plan(self.engine,p["plan_id"])["status"],"blocked")

    def test_worker_reservation_is_checked_at_runtime(self):
        self.config["stages"]["route"]["workers"]=3
        self.save()
        self.assertIn("worker-budget:route",self.plan(max_implementations=1)["blockers"])
        p=self.plan(max_implementations=1,jobs=4)
        with patch("os.process_cpu_count",return_value=2),self.assertRaisesRegex(IterationError,"capacity"):
            execute_iteration_plan(self.engine,p["plan_id"])

    def test_changed_rationale_cannot_reset_budget(self):
        p=self.plan(max_implementations=1)
        def run(engine,node,*args):
            if node["stage"]=="route":
                raise ValueError("deliberate implementation failure")
            return {"status":"passed"}
        with patch("fpga_flow.decision_run._one",side_effect=run):
            with self.assertRaisesRegex(ValueError,"deliberate"):
                execute_iteration_plan(self.engine,p["plan_id"])
            other=plan_iteration(self.engine,changed_paths=["work.sv"],additional_suites=["all"],
                                limits={"max_implementations":1},rationale="continuation from another agent")
            self.assertNotEqual(other["plan_id"],p["plan_id"])
            self.assertEqual(other["execution_key"],p["execution_key"])
            self.assertEqual(inspect(self.engine,other["plan_id"])["remaining_implementations"],0)
            self.assertEqual(execute_iteration_plan(self.engine,other["plan_id"])["status"],"blocked")

    def test_shared_account_across_distinct_executions(self):
        plan=self.plan(max_implementations=1,budget_id="one-board")
        with patch("fpga_flow.decision_run._one",return_value={"status":"passed"}):
            result = execute_iteration_plan(self.engine,plan["plan_id"])
            self.assertEqual(result["status"],"passed")
            state = inspect(self.engine, plan["plan_id"])
            self.assertEqual(result["account"],state["account"])
            self.assertEqual(result["execution_key"],state["execution_key"])
            (self.root/"work.sv").write_text("module top; wire y; endmodule")
            other=self.plan(max_implementations=1,budget_id="one-board")
            self.assertNotEqual(plan["execution_key"],other["execution_key"])
            self.assertEqual(execute_iteration_plan(self.engine,other["plan_id"])["status"],"blocked")

    @unittest.skipUnless(sys.platform.startswith("linux"),"Linux process group ownership")
    def test_interrupted_owner_while_child_still_alive(self):
        import subprocess, time, socket
        from fpga_flow import execution_book as book
        plan=self.plan(max_implementations=1)
        state=dict(status="running",plan_id=plan["plan_id"],pid=99999999,host=socket.gethostname(),
                   attempt_id="orphan",previous_attempt=None,remaining_seconds=290,remaining_implementations=0,
                   active=["stage/route"],completed=["stage/smoke"],updated=time.time())
        book.save(self.engine,plan,state,initial=True)
        child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(20)"],start_new_session=True)
        try:
            with book.worker(self.engine,"orphan","stage/route"):
                book.started(child.pid,None)
            with self.assertRaisesRegex(IterationError,"Active"):
                book.reconcile(self.engine,plan,"orphan",confirmed=True)
            with patch.object(self.engine,"_dispatch") as dispatch:
                self.assertEqual(execute_iteration_plan(self.engine,plan["plan_id"])["status"],"incomplete")
                dispatch.assert_not_called()
        finally:
            child.terminate()
            child.wait(timeout=5)
        with self.assertRaises(IterationError):
            book.reconcile(self.engine,plan,"other",confirmed=True)
        r=book.reconcile(self.engine,plan,"orphan",confirmed=True)
        self.assertEqual(r["remaining_implementations"],0)
        self.assertEqual(r["completed"],["stage/smoke"])
        with self.assertRaisesRegex(IterationError,"Stale"):
            book.save(self.engine,plan,state)

    def test_strict_paths_require_authorization_even_without_cli(self):
        from fpga_flow.study import study as raw_study
        from fpga_flow.study_review import study
        from fpga_flow.simulation import simulate
        from fpga_flow.transform import transform
        from fpga_flow.timing_recheck import recheck
        from fpga_flow.approvals import issue_plan_approval
        from fpga_flow.authority import check_action
        from dataclasses import replace
        self.engine.profile = replace(self.engine.profile, iteration_policy={"strict_mode":True})
        with \
             patch("subprocess.Popen",side_effect=AssertionError("No tool may start")):
            for call in (lambda: study(self.engine,"missing","verify"),
                         lambda: study(self.engine,"missing","run"),
                         lambda: raw_study(self.engine,"missing","run"),
                         lambda: self.engine.validate("quick"),lambda: check_action(self.engine,"staged-run"),
                         lambda: simulate(self.engine,"run",suite="n"),
                         lambda: transform(self.engine,"run"),
                         lambda: recheck(self.engine,"missing",generate=True)):
                with self.assertRaisesRegex(ValueError,"Strict project"):
                    call()
            plan=self.plan(max_implementations=1)
            pid=plan["plan_id"]
            root=_state_dir(self.engine)
            with self.assertRaisesRegex(ValueError,"approval"):
                execute_iteration_plan(self.engine,pid)
            approved=issue_plan_approval(root,pid,"AUTHORIZE "+pid)
            def approved_call(engine,node,*args):
                check_action(engine,"stage",stage=node["stage"])
                with self.assertRaisesRegex(ValueError,"Strict"):
                    check_action(engine,"stage",stage="other")
                return {"status":"passed"}
            with patch("fpga_flow.decision_run._one",side_effect=approved_call):
                self.assertEqual(execute_iteration_plan(self.engine,pid,approval_id=approved["approval_id"])["status"],"passed")
                with self.assertRaisesRegex(ValueError,"consumed"):
                    execute_iteration_plan(self.engine,pid,approval_id=approved["approval_id"])

    def test_study_grant_expiry_and_replay(self):
        import datetime
        from fpga_flow.authority import study_plan, execute_study, check_action
        from fpga_flow.approvals import issue_plan_approval
        config={"top":"top","properties":"work.sv","constraints":"test.py",
                "reference":"work.sv","variants":{"same":"work.sv"}}
        (self.root/"campaign.json").write_text(json.dumps(config))
        def invoke(engine,path,mode,*args):
            check_action(engine,"study-"+mode,path=path)
            return {"status":"passed"}
        from dataclasses import replace
        self.engine.profile = replace(self.engine.profile, iteration_policy={"strict_mode":True})
        with \
             patch("fpga_flow.proof.tools",return_value={}), \
             patch("fpga_flow.study_review.study",side_effect=invoke) as dispatch:
            plan=study_plan(self.engine,"campaign.json")
            pid=plan["plan_id"]
            ticket=issue_plan_approval(_state_dir(self.engine),pid,"AUTHORIZE "+pid)["approval_id"]
            with self.assertRaisesRegex(ValueError,"scope"):
                execute_study(self.engine,pid,ticket,expected={"intent":"run"})
            with patch("fpga_flow.approvals._utc_now",return_value=datetime.datetime.now(datetime.timezone.utc)
                       +datetime.timedelta(hours=2)), self.assertRaisesRegex(ValueError,"expired"):
                execute_study(self.engine,pid,ticket)
            dispatch.assert_not_called()
            self.assertEqual(execute_study(self.engine,pid,ticket)["status"],"passed")
            with self.assertRaisesRegex(ValueError,"consumed"):
                execute_study(self.engine,pid,ticket)
            self.assertEqual(dispatch.call_count,1)

    def test_immutable_plan_and_limits(self):
        for opts in ({"jobs":True},{"fake":True},{"budget_seconds":0},{"memory_mib":1}):
            with self.assertRaises(IterationError):
                options(opts)
        p=self.plan(max_implementations=1)
        p["limits"]["max_implementations"]=5
        path=_state_dir(self.engine)/"plans"/(p["plan_id"]+".json")
        path.write_text(json.dumps(p))
        with self.assertRaisesRegex(IterationError,"decisions"):
            inspect(self.engine,p["plan_id"])
