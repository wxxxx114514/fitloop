"""Offline API regressions. No personal state, remote calls or real model required."""
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import consult
import core
import server

FOOD = dict(kcal=750, lo=700, hi=800, protein_g=35, sodium_mg=1200)
PROFILE = dict(height_cm=175, weight_kg=78, age=21, unit="斤")


class Flow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.enterContext(patch.object(app, "DB", str(root / "state.db")))
        self.enterContext(patch.object(app, "OFFSET_FILE", str(root / ".dayoffset")))
        self.llm = self.enterContext(patch.object(app, "_json_msgs", side_effect=AssertionError))
        self.kb = self.enterContext(patch.object(consult.kb, "search", side_effect=AssertionError))
        self.client = self.enterContext(TestClient(server.api))
        assert self.client.post("/api/profile", json=PROFILE).status_code == 200

    def send(self, kind="consult", text="", code=200, **kwargs):
        r = self.client.post("/api/chat", json=dict(kind=kind, text=text, **kwargs))
        self.assertEqual(r.status_code, code, r.text)
        return r.json()

    def test_crud(self):
        with patch.object(app, "estimate", return_value=FOOD) as estimate:
            item = self.send("eat", "排骨饭", slot="午")["state"]["items"][0]
            updated = self.send("eat", "半份排骨饭", op="amend", id=item["id"])["state"]["items"][0]
            for key in ("id", "at", "slot"):
                self.assertEqual(item[key], updated[key])
            self.assertEqual(estimate.call_count, 2)
        self.assertEqual(app.load()["day"]["sodium"], 1200)
        self.assertIn("半份排骨饭", self.send(text="今天吃了什么？")["reply"])
        self.assertEqual(self.send("eat", op="drop", id=item["id"])["state"]["eaten"], 0)
        self.assertEqual(app.load()["day"]["sodium"], 0)
        self.send("eat", op="drop", id=item["id"], code=404)
        self.assertTrue(self.send("eat", skipped=True, slot="晚")["state"]["items"][0]["skipped"])

    def test_legacy_ids(self):
        st = app.load()
        st["day"]["items"] = [dict(FOOD, desc="a"), dict(FOOD, desc="b")]
        app.save(st)
        items = self.client.get("/api/state").json()["items"]
        self.send("eat", op="drop", id=items[0]["id"])
        self.assertEqual(app.load()["day"]["items"][0]["id"], items[1]["id"])

    def test_validation(self):
        self.assertEqual(self.client.post("/api/profile", json=dict(PROFILE, age=-3)).status_code, 422)
        self.send("eat", op="drop", code=422)
        self.send("consult", "删除", op="drop", id="x", code=422)
        self.send("train", minutes=301, code=422)
        self.send("sleep", "-3", code=422)
        self.send("goal", "我现在78公斤，目标改成70公斤", code=422)

    def test_fixed(self):
        self.assertEqual(self.send("weigh", "156")["state"]["current_kg"], 78)
        self.assertEqual(self.send("goal", "140斤")["state"]["target_kg"], 70)
        self.send("sleep", "6")
        self.send("sleep", "8")
        self.assertEqual(app.load()["sleep"], [8])
        self.assertEqual(self.send("train", minutes=30, rpe=7)["state"]["minutes"], 30)
        self.assertIn("还剩", self.send(text="今天还剩多少大卡？")["reply"])
        self.llm.assert_not_called()

    def test_error_rolls_back(self):
        self.llm.side_effect = [dict(events=[dict(kind="eat", desc="面"), dict(kind="eat", desc="饭")]),
                                FOOD, {"_error": "bad json"}]
        self.send("quick", "面和饭", code=502)
        self.assertEqual(app.load()["messages"], [])
        self.assertEqual(self.send("weigh", "78公斤")["state"]["items"], [])

    def test_clarify(self):
        self.llm.side_effect = [dict(needs_clarify=True, events=[dict(kind="eat", desc="面")]),
                                dict(events=[dict(kind="eat", desc="一碗面")]), FOOD]
        self.send("quick", "面")
        self.assertEqual(self.client.get("/api/state").json()["pending"], ["面"])
        self.assertEqual(self.send("quick", "一碗")["state"]["eaten"], 750)
        self.assertFalse(app.load().get("pending"))
        self.assertIn("面\n补充：一碗", self.llm.call_args_list[1].args[0][-1]["content"])

    def test_clarification_limit_and_cancel(self):
        self.llm.side_effect = None
        self.llm.return_value = dict(needs_clarify=True, events=[dict(kind="eat", desc="面")])
        self.send("quick", "面")
        self.assertEqual(self.send("cancel")["state"]["pending"], [])
        for text in ("面条", "一份", "小份"):
            result = self.send("quick", text)
        self.assertEqual(result["state"]["pending"], [])
        self.assertEqual(result["state"]["items"], [])

    def test_duration_and_goal_use_event_text(self):
        self.llm.side_effect = [dict(events=[dict(kind="sleep", desc="睡了8小时"),
                                             dict(kind="train", desc="跑了30分钟"),
                                             dict(kind="weigh", desc="78公斤"),
                                             dict(kind="goal", desc="目标改成70公斤")])]
        s = self.send("quick", "昨晚睡8小时跑了30分钟，78公斤，目标改成70公斤")["state"]
        self.assertEqual((s["sleep_h"],s["minutes"],s["current_kg"],s["target_kg"]), (8,30,78,70))

    def test_pause_and_rollover(self):
        self.llm.side_effect = [dict(needs_clarify=True, events=[dict(kind="eat", desc="面")])]
        self.send("quick", "面")
        self.assertEqual(self.send("quick", "膝盖疼")["reply"], core.MEDICAL_STOP)
        self.assertEqual(self.send("train", minutes=30)["state"]["minutes"], 0)
        self.assertEqual(self.send(text="还能练吗")["reply"], core.MEDICAL_STOP)
        self.assertFalse(app.load().get("pending"))
        app.set_day_offset(1)
        self.assertFalse(self.send("train", minutes=30)["state"]["paused"])

    def test_streak(self):
        with patch.object(app, "estimate", return_value=FOOD):
            for i, expected in enumerate(["low", "low", "danger"]):
                app.set_day_offset(i)
                self.send("eat", "一份饭", slot="午")
                for _ in range(2):
                    self.assertIn(expected, self.send("end")["reply"])
            app.set_day_offset(3)
            self.assertIn("一份饭", self.send("recall", "昨天")["reply"])
            self.assertEqual([x["bucket"] for x in app.load()["summaries"]], ["low","low","danger"])

    def test_concurrent(self):
        def estimate(desc):
            time.sleep(.04)
            return FOOD
        with patch.object(app, "estimate", side_effect=estimate), ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda text: self.send("eat", text, slot="早"), ["牛奶","面包"]))
        self.assertEqual({it["desc"] for it in app.load()["day"]["items"]}, {"牛奶","面包"})

    def test_read_only_tools_and_citation(self):
        self.kb.side_effect = [dict(results=[dict(text="无关",source="甲",page=1),
                                            dict(text="测试证据",source="乙",page=2)])]
        self.llm.side_effect = [{"calls": [dict(id=str(i), type="function",
                                   function=dict(name=name, arguments='{"days":7}'))
                                   for i, name in enumerate(["weight_trend", "daily_history"])]},
                                dict(reply="回答", sources=[2, 2, 99])]
        result = self.client.post("/api/chat", json={"text":"最近一周记录如何？"}).json()
        self.assertIn("测试证据", self.llm.call_args_list[0].args[0][0]["content"])
        self.assertEqual(result["reply"], "回答\n参考：乙 · 第 2 页")
        self.assertEqual(result["state"]["items"], [])
        trace = result["state"]["messages"][-1]["tools"]
        self.assertEqual([t["tool"] for t in trace], ["search_guideline", "weight_trend", "daily_history"])
        self.assertEqual([m["role"] for m in self.llm.call_args.args[0][-2:]], ["tool","tool"])

    def test_tool_guard(self):
        self.kb.side_effect = [dict(results=[])]
        self.llm.side_effect = [{"calls":[dict(id="x",function=dict(name="drop",arguments='{"days":1}'))]}]
        self.send(text="删除早饭",code=502)
        self.assertEqual(app.load()["messages"], [])

    def test_kb_states(self):
        self.kb.side_effect = [dict(results=[]),dict(results=[],degraded=True),dict(status="blocked")]
        self.llm.side_effect = [dict(reply="回答",sources=[1])]*2
        self.assertIn("未引用", self.send(text="鸡蛋呢")["reply"])
        self.assertIn("不可用", self.send(text="鸡蛋呢")["reply"])
        self.assertTrue(self.send(text="鸡蛋呢")["state"]["paused"])


if __name__ == "__main__":
    unittest.main()
