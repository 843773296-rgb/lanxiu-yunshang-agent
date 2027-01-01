"""Local-only read tests for the channel labels."""
from pathlib import Path
import importlib.util
import json
import unittest

src = Path(__file__).resolve().parents[2] / "services/api/app/release_channels.py"
spec = importlib.util.spec_from_file_location("release_channels", src)
channels = importlib.util.module_from_spec(spec)
spec.loader.exec_module(channels)


class ReleaseChannels(unittest.TestCase):
    def test_empty_read(self):
        self.assertEqual(channels.connection_types(None, "fixture", []), {})
        self.assertEqual(channels.summary([{"type":"tool"}],{},{}), {"通道":[],"子流程数":0})

    def test_project_scoped_lookup(self):
        class Conn:
            def execute(own, query, args):
                self.assertEqual(args, {"p":"fixture", "ids":["a","b"]})
                self.assertIn("m.project_id=v.project_id",str(query))
                self.assertIn("v.project_id=:p",str(query))
                self.assertNotIn("secret",str(query))
                self.assertNotIn("endpoint",str(query))
                return [("a","generate","anthropic-messages"), ("b","workflow_codex","codex-workflow-stdio")]
        data = channels.connection_types(Conn(),"fixture",{"a","b"})
        self.assertEqual(channels.channel(data["b"]), "Codex · 工作区配置")
        self.assertEqual(channels.channel(data["a"]), "Anthropic Messages")

    def test_count_nodes_not_connections(self):
        rows = [{"type": k, "config":{"connection_version_id": "one"}}
                for k in ("llm","classifier","extractor")]
        rows += [{"type":"agent", "config":{"agent_version_id":"v"}}, {"type":"subworkflow"}]
        data = channels.summary(rows, {"v":"one"}, {"one":("generate","anthropic-messages")})
        self.assertEqual(data,{"通道":[{"类型":"Anthropic Messages","节点数":4}],"子流程数":1})

    def test_missing_and_unknown(self):
        rows = [{"type":"agent"},{"type":"llm","config":{"connection_version_id":"a"}}]
        data = channels.summary(rows, {}, {"a":("custom","internal-adapter")})
        self.assertEqual(data["通道"], [{"类型":"通道待核对","节点数":2}])
        self.assertNotIn("internal-adapter",json.dumps(data))

    def test_isolated_business_and_mismatch(self):
        self.assertIn("仅合成",channels.channel(("workflow_generate","deepseek-flash-messages")))
        self.assertIn("业务",channels.channel(("workflow_business","deepseek-business-messages")))
        self.assertEqual("通道待核对",channels.channel(("workflow_generate","deepseek-business-messages")))


if __name__ == "__main__":
    unittest.main()
