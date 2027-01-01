"""离线回归。复用脚本模型与模拟桥，在动作账本、后继调用和运行状态三处独立判定。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_agent_resume as t
import test_agent_approval as approval
import test_agent_step_runner as embedded
import runner as rn
import workflows_api as wa


def approve(call, digest):
    return {"参数摘要": digest, "批准人": "测试审批人", "过期了吗": False}


def timeout(args):
    raise TimeoutError("synthetic timeout")


class UncertainWrite(unittest.TestCase):
    def test_bridge_resume(self):
        for code in ("IN_DOUBT", "BRIDGE_CRASHED", "NEEDS_VERIFICATION", "TOOL_ERROR", None, ["bad"]):
            for mode in ("same_turn", "retry", "finish"):
                with self.subTest(code=code, mode=mode):
                    ledger = t.G.内存账本()
                    call = t.调("fixture1", "派回访任务", {"客户": "SYNTH-CUST"})
                    second = {**call, "id": "fixture2"}
                    turns = [{"tool_calls": [call, second] if mode == "same_turn" else [call]}]
                    if mode == "retry":
                        turns.append({"tool_calls": [second]})
                    model = t.脚本模型(turns + [t.交卷])
                    first, _, _ = t.跑(model, 账本=ledger, 批准=approve)
                    self.assertEqual(first["execution_status"], "waiting_external")
                    receipt = {"失败": {"code": code, "消息": "fixture-private-text"}}
                    result, events, bridge = t.跑(model, 账本=ledger, 批准=approve,
                                                  恢复={"检查点": t.存取(first), "结果": receipt})
                    self.assertEqual(result["execution_status"], "reconciling")
                    self.assertEqual(result["completion_reason"], "needs_verification")
                    self.assertIsNone(result["output"])
                    self.assertEqual([entry["状态"] for entry in ledger.条目.values()], ["needs_verification"])
                    self.assertEqual((model.被调, bridge.交过), (1, []))
                    self.assertNotIn("fixture-private-text", str(events))
                    self.assertIn("tool.needs_verification", [name for name, _ in events])

    def test_direct_exception_and_approved_exception(self):
        ledger = t.G.内存账本()
        model = t.脚本模型([approval.调("id", "SYNTH"), t.交卷])
        result, _, _ = t.跑(model, 账本=ledger, 批准=approve, b=timeout)
        self.assertEqual((result["execution_status"], model.被调), ("reconciling", 1))

        ledger = t.G.内存账本()
        model = t.脚本模型([approval.调("id", "SYNTH"), approval.交卷])
        first, _, _ = approval.跑(model, 账本=ledger, b=timeout)
        self.assertEqual(first["execution_status"], "waiting_approval")
        result, _, _ = approval.跑(model, 账本=ledger, b=timeout, 恢复={
            "检查点": approval.存(first), "结果": {"决定": "approve", "处理人": "reviewer"}})
        self.assertEqual((result["execution_status"], model.被调), ("reconciling", 1))
        self.assertEqual([entry["状态"] for entry in ledger.条目.values()], ["needs_verification"])

    def test_read_error_keeps_existing_policy(self):
        model = t.脚本模型([{"tool_calls": [t.调("read", "补货预警", {"sku": "SYNTH"})]}, t.交卷])
        first, _, _ = t.跑(model)
        result, _, _ = t.跑(model, 恢复={"检查点": t.存取(first), "结果": {"失败": {"code": "BRIDGE_CRASHED"}}})
        self.assertEqual((result["execution_status"], model.被调), ("succeeded", 2))
        self.assertEqual(result["账本条目"], [])

    def test_agent_step(self):
        def unresolved(config, args):
            raise rn.节点失败("AGENT_NEEDS_VERIFICATION", "fixture-private-text", "test")
        graph = wa.CP.编译(embedded.图, 依赖存在=lambda kind, ref: True)
        result = rn.跑一张图(graph, {"顾问": "tester"}, 适配器={"agent": unresolved}, run_id="offline")
        self.assertEqual(result["执行状态"], "reconciling")
        self.assertNotIn("fixture-private-text", str(result["步骤"]))
        self.assertEqual(result["跳过的节点"], [])

    def test_workflow_failure_branch(self):
        template = wa._订单风险({"assign_task": "dispatch", "订单交付风险": "read", "处理要求": "test"})
        for node in template["nodes"]:
            if node["type"] == "llm":
                node["config"]["connection_version_id"] = "fixture"
            if node["id"] == "task":
                node["config"]["failure_policy"] = "branch"
        template["edges"].append({"source": "task", "target": "no_track", "port": "error"})
        graph = wa.CP.编译(template, 依赖存在=lambda kind, ref: True)

        def tool(config, args):
            if config["tool_version_id"] == "read":
                return {"数据": {"风险": "合成风险", "要跟踪吗": True}, "指纹": "snapshot1", "结果": "合成"}
            raise rn.需要等待("external", {"工具": "assign_task", "参数": args})

        def execute(prior=None, answer=None):
            return rn.跑一张图(graph, {"order_id": "SYNTH-ORDER"}, run_id="case1",
                             适配器={"llm": lambda cfg, args: {"建议": "offline", "需要核实": []}, "tool": tool},
                             恢复={**prior["检查点"], "结果": answer} if prior else None)

        for code in ("IN_DOUBT", "BRIDGE_CRASHED", "TOOL_REFUSED", None, ["bad"]):
            with self.subTest(code=code):
                first = execute()
                self.assertEqual(first["执行状态"], "waiting_approval")
                second = execute(first, {"决定": "approve", "处理人": "tester", "定稿": "offline",
                                         "跟踪负责人": "test-owner", "跟踪截止": "2027-01-08"})
                self.assertEqual(second["执行状态"], "waiting_external")
                last = execute(second, {"失败": {"code": code, "消息": "fixture"}})
                if code == "TOOL_REFUSED":
                    self.assertEqual(last["执行状态"], "succeeded")
                    self.assertIn("no_track", last["走过的路径"])
                else:
                    self.assertEqual(last["执行状态"], "reconciling")
                    self.assertEqual(last["完成原因"], "needs_verification")
                    self.assertNotIn("no_track", last["走过的路径"])
                    self.assertEqual(last["步骤"][-1]["status"], "reconciling")


if __name__ == "__main__":
    unittest.main()
