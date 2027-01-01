"""Pure tests of prompt draft and rendering semantics, without database, network or model."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"services"/"api"/"app"))
import prompt_entry as contract


def draft(system="", user="示例", fields=()):
    return {"messages": {"system":system, "user":user, "变更说明":"调整"},
            "variable_schema":[{"名称":name, "必填":True} for name in fields]}


class PromptEntry(unittest.TestCase):
    def test_legacy(self):
        for shape in ([], [{"role":"user","content":"a"}], {"user":23}, None):
            result=contract.inspect_draft({"messages":shape},for_version=False)
            self.assertFalse(result["行"])

    def test_unicode(self):
        self.assertFalse(contract.inspect_draft(draft(user="{{花色}}"))["行"])
        self.assertFalse(contract.inspect_draft(draft(user="{{不拦}}"))["行"])
        row=draft("选择{{ 花色 }}", "{{花色}}换{{尺寸}}", ["花色","尺寸"])
        self.assertTrue(contract.inspect_draft(row)["行"])
        self.assertEqual(contract.render(row,{"花色":"淡蓝","尺寸":"M"}),("选择淡蓝","淡蓝换M"))

    def test_no_second_substitution(self):
        row=draft("{{tag}}", "{{ tag }} & {{count}}",["tag","count"])
        for vals in ({"count":0,"tag":"{{count}}"},{"tag":"{{count}}","count":0}):
            self.assertEqual(contract.render(row,vals),("{{count}}","{{count}} & 0"))

    def test_role_boundary(self):
        self.assertFalse(contract.inspect_draft(draft("{{ta","g}}",["tag"]))["行"])
        self.assertEqual(contract.render(draft("单条{{ tag }}","",["tag"]),{"tag":"消息"}),(None,"单条消息"))

    def test_schema(self):
        for fields in (["a","a"], ["a "], [""], [" "], [4]):
            self.assertFalse(contract.inspect_draft(draft(fields=fields))["行"])
        self.assertTrue(contract.inspect_draft({**draft(),"variable_schema":{}})["行"])

    def test_required(self):
        schema=draft(fields=["v"])["variable_schema"]
        for value in (None,"","   ","\n"):
            self.assertEqual(contract.required_missing(schema,{"v":value}),["v"])
        for value in (False,0,"0",[],{}):
            self.assertEqual(contract.required_missing(schema,{"v":value}),[])

    def test_structured_and_optional(self):
        row=draft(user="{{record}} {{empty}} {{size}}",fields=["record","empty","size"])
        row["variable_schema"][-1].update(必填=False,默认值="S")
        row["variable_schema"][1].update(必填=False)
        self.assertEqual(contract.render(row,{"record":{"色":"蓝"}}),(None,'{"色": "蓝"}  S'))

    def test_change_note_required_only_for_version(self):
        item=draft()
        item["messages"].pop("变更说明")
        self.assertFalse(contract.inspect_draft(item)["行"])
        self.assertTrue(contract.inspect_draft(item,for_version=False)["行"])


if __name__=="__main__":
    unittest.main()
