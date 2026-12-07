"""排戏助手测试套件(标准库 unittest, 无第三方依赖)。

运行:
    python3 -m unittest discover -s tests -v
或:
    python3 tests/test_planner.py
"""

from __future__ import annotations

import json
import os
import sys
import unittest
import contextlib
import io

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from opera_planner.catalog import ACTORS, PLAYS
from opera_planner.casting import Assignment, cast_program
from opera_planner.cli import DEMO_REQUESTS, main as cli_main
from opera_planner.model import (
    MAKEUP_FACE,
    MAKEUP_REGULAR,
    Brief,
    Play,
    RoleSpec,
)
from opera_planner.nlu import parse_request
from opera_planner.planner import plan_show
from opera_planner.render import dump_json, render_plan
from opera_planner.scoring import rank_candidates
from opera_planner.schedule import build_schedule

VALID_HANGDANGS = {"老生", "小生", "武生", "青衣", "花旦", "武旦", "老旦", "净", "丑", "武行"}
VALID_MAKEUP = {"face", "heavy", "armor", "regular", "light"}


def _fake_assignment(slot: int, actor_id: str, actor_name: str, *,
                     makeup: str = MAKEUP_REGULAR, lead: bool = False,
                     sing: int = 0, play_name: str = "测试戏",
                     character: str = "角色", hangdang: str = "老生") -> Assignment:
    return Assignment(
        slot=slot, play_id=f"p{slot}", play_name=play_name, role_key="r",
        character=character, hangdang=hangdang, makeup=makeup, sing=sing, wu=0,
        lead=lead, actor_id=actor_id, actor_name=actor_name, actor_tier="主演",
    )


class CatalogTests(unittest.TestCase):
    def test_exactly_twenty_plays(self):
        self.assertEqual(len(PLAYS), 20, "题目要求剧目编二十出")
        ids = [p.id for p in PLAYS]
        names = [p.name for p in PLAYS]
        self.assertEqual(len(set(ids)), 20)
        self.assertEqual(len(set(names)), 20)

    def test_roles_and_makeup_valid(self):
        for play in PLAYS:
            self.assertGreater(play.minutes, 0)
            self.assertLessEqual(play.minutes, 40)
            self.assertTrue(play.roles, f"{play.name} 没有角色")
            leads = [r for r in play.roles if r.lead]
            self.assertTrue(leads, f"《{play.name}》缺少主演角色")
            for role in play.roles:
                self.assertIn(role.hangdang, VALID_HANGDANGS, f"{play.name}/{role}")
                self.assertIn(role.makeup, VALID_MAKEUP, f"{play.name}/{role}")
                self.assertIn(role.sing, (0, 1, 2, 3))
                self.assertIn(role.wu, (0, 1, 2, 3))
                for fit in (play.opener_fit, play.yazhou_fit, play.finale_fit):
                    self.assertIn(fit, (0, 1, 2, 3))

    def test_roster_covers_every_hangdang(self):
        self.assertGreaterEqual(len(ACTORS), 15)
        by_hangdang: dict[str, int] = {}
        for actor in ACTORS:
            for h in actor.hangdangs:
                by_hangdang[h] = by_hangdang.get(h, 0) + 1
        needed = {r.hangdang for p in PLAYS for r in p.roles}
        for h in needed:
            self.assertGreaterEqual(by_hangdang.get(h, 0), 1, f"行当 {h} 无演员")
        # 同台需要两副花脸的戏(辕门斩子/群英会)必须有足够净角
        jing_actors = [a for a in ACTORS if "净" in a.hangdangs]
        self.assertGreaterEqual(len(jing_actors), 4)


class NluTests(unittest.TestCase):
    def test_sing_fans_request(self):
        brief = parse_request("老戏迷多，就爱听唱功戏，有名的唱段多来几段")
        self.assertGreaterEqual(brief.sing, 2.0)
        self.assertTrue(any("唱功" in h for h in brief.hits))

    def test_duration_chinese(self):
        cases = {
            "演两个半钟头": 150,
            "一个半钟头就散": 90,
            "两个钟头就行": 120,
            "三个小时": 180,
            "就演40分钟": 40,
            "半个钟头": 30,
        }
        for text, minutes in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_request(text).budget_minutes, minutes)

    def test_count_vs_named_play(self):
        self.assertEqual(parse_request("今晚来六出").target_count, 6)
        self.assertEqual(parse_request("来五六出").target_count, 6)
        # “点一出《空城计》”是点名戏码, 不是整场只要 1 出
        self.assertIsNone(parse_request("我们点一出《空城计》").target_count)

    def test_actor_featured_and_absent(self):
        brief = parse_request("张铁山张老板今晚到场；周云樵感冒来不了就别派")
        self.assertIn("B01", brief.featured_actor_ids)
        self.assertIn("A01", brief.absent_actor_ids)

    def test_hangdang_words(self):
        brief = parse_request("想听花脸和老旦的戏")
        self.assertIn("净", brief.want_hangdang)
        self.assertIn("老旦", brief.want_hangdang)


class ScoringTests(unittest.TestCase):
    def test_sing_request_ranks_singing_plays_first(self):
        brief = parse_request("老戏迷想听重头唱功戏，越经典越好")
        ranked = rank_candidates(brief)
        top5_ids = {rp.play.id for rp in ranked[:5]}
        singing_heavy = {"kongchengji", "ergongjin", "zuogong", "guifeizuijiu",
                         "suolinang", "yutangchun"}
        self.assertTrue(top5_ids & singing_heavy, f"Top5={top5_ids} 未含唱功名折")
        # 每个候选都带可读理由或基础说明
        self.assertTrue(all(rp.reasons for rp in ranked))

    def test_direct_play_mention_hits(self):
        brief = parse_request("今晚就想听《空城计》这出")
        ranked = rank_candidates(brief)
        self.assertEqual(ranked[0].play.id, "kongchengji")
        self.assertTrue(any("空城计" in h for h in ranked[0].keyword_hits))

    def test_wu_request_ranks_martial(self):
        brief = parse_request("赶集庙会要热闹，武戏开打翻跟头")
        ranked = rank_candidates(brief)
        top6 = [rp.play.id for rp in ranked[:6]]
        martial = {"sanchakou", "naotiangong", "tiaohuache", "linchongyeben"}
        self.assertTrue(set(top6) & martial)


class ScheduleRuleTests(unittest.TestCase):
    def test_face_change_requires_37_minutes_and_buffer(self):
        play_a = Play(id="a", name="甲戏", kind="唱功戏", minutes=20, roles=())
        play_b = Play(id="b", name="乙戏", kind="武戏", minutes=20, roles=())
        assignments = [
            _fake_assignment(0, "B01", "张铁山", makeup=MAKEUP_FACE,
                            lead=True, sing=3, play_name="甲戏", character="包拯", hangdang="净"),
            _fake_assignment(1, "B01", "张铁山", makeup=MAKEUP_FACE,
                            lead=True, sing=3, play_name="乙戏", character="项羽", hangdang="净"),
        ]
        sched = build_schedule([play_a, play_b], assignments, budget_minutes=200)
        self.assertEqual(len(sched.transitions), 1)
        t = sched.transitions[0]
        self.assertEqual(t.required_minutes, 25 + 12)  # 勾脸扮装 25 + 卸妆 12
        self.assertGreaterEqual(sched.slots[0].buffer_after, 37)
        self.assertTrue(t.ok)
        self.assertFalse([v for v in sched.violations if v.code == "change_time"])

    def test_heavy_lead_adjacency_detected(self):
        play_a = Play(id="a", name="甲戏", kind="唱功戏", minutes=20, roles=())
        play_b = Play(id="b", name="乙戏", kind="唱功戏", minutes=20, roles=())
        assignments = [
            _fake_assignment(0, "A01", "周云樵", lead=True, sing=3,
                            play_name="甲戏", character="诸葛亮"),
            _fake_assignment(1, "A01", "周云樵", lead=True, sing=3,
                            play_name="乙戏", character="杨波"),
        ]
        sched = build_schedule([play_a, play_b], assignments, budget_minutes=200)
        codes = {v.code for v in sched.violations}
        self.assertIn("lead_double_heavy", codes)

    def test_skip_gap_deficit_gets_buffer(self):
        # 演员第 0 场勾脸, 第 2 场又勾脸; 中间只有一出 16 分钟的戏, 不够 37
        p0 = Play(id="p0", name="零", kind="武戏", minutes=10, roles=())
        p1 = Play(id="p1", name="一", kind="文戏", minutes=16, roles=())
        p2 = Play(id="p2", name="二", kind="武戏", minutes=10, roles=())
        assignments = [
            _fake_assignment(0, "B01", "张铁山", makeup=MAKEUP_FACE, play_name="零"),
            _fake_assignment(2, "B01", "张铁山", makeup=MAKEUP_FACE, play_name="二"),
        ]
        sched = build_schedule([p0, p1, p2], assignments, budget_minutes=200)
        t = sched.transitions[0]
        self.assertTrue(t.ok, f"gap={t.gap_minutes} need={t.required_minutes}")
        self.assertGreater(sched.buffers_total, 0)


class EndToEndPlanTests(unittest.TestCase):
    REQUESTS = list(DEMO_REQUESTS) + [
        "今晚时间紧，就演75分钟，老戏迷想听唱功。",
        "我们点一出《空城计》，再随便配几出热闹的，两个小时。",
        "你们看着排，今晚都来，三个小时。",
        "要个逗乐的小戏，再要武戏，一个半小时。",
        "今天村里办喜事，老人小孩都来了，要有热闹武打也要好听的唱，一个半钟头。",
    ]

    def _assert_valid_plan(self, plan):
        sched = plan.schedule
        self.assertFalse(
            [v for v in sched.violations if v.severity == "error"],
            msg="\n".join(f"{v.code}: {v.message}" for v in sched.violations),
        )
        self.assertGreaterEqual(len(plan.order), 3)
        # 位置标签
        self.assertEqual(sched.slots[0].position, "开锣戏")
        self.assertEqual(sched.slots[-1].position, "大轴")
        self.assertEqual(sched.slots[-2].position, "压轴")
        # 预算
        self.assertLessEqual(sched.total_minutes, plan.brief.budget_minutes)
        # 每条赶场核对都满足
        for t in sched.transitions:
            self.assertTrue(t.ok, f"{t.actor_name} {t.from_play}->{t.to_play} "
                                 f"gap={t.gap_minutes} need={t.required_minutes}")
        # 无主演连唱重头
        self.assertFalse([v for v in sched.violations if v.code == "lead_double_heavy"])
        # 分派合法性
        actor_ids = {a.id for a in ACTORS}
        for a in plan.assignments:
            self.assertIn(a.actor_id, actor_ids)
            actor = next(x for x in ACTORS if x.id == a.actor_id)
            self.assertIn(a.hangdang, actor.hangdangs)
        # 同一出戏里一个演员不兼两个角色
        for slot in range(len(plan.order)):
            ids = [a.actor_id for a in plan.assignments if a.slot == slot]
            self.assertEqual(len(ids), len(set(ids)))
        # 缺席演员不上场
        for aid in plan.brief.absent_actor_ids:
            self.assertNotIn(aid, {a.actor_id for a in plan.assignments})
        # 砍戏记录都有理由
        for cut in plan.cuts:
            self.assertTrue(cut.reason and cut.name)
        # 渲染与 JSON 可用
        text = render_plan(plan, top_candidates=8)
        self.assertIn("戏单", text)
        data = json.loads(dump_json(plan))
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["program"]), len(plan.order))

    def test_all_requests_produce_valid_plans(self):
        for i, req in enumerate(self.REQUESTS, 1):
            with self.subTest(request=i, text=req[:30]):
                plan = plan_show(req)
                self._assert_valid_plan(plan)

    def test_deterministic(self):
        req = self.REQUESTS[0]
        p1 = plan_show(req)
        p2 = plan_show(req)
        self.assertEqual(dump_json(p1), dump_json(p2))

    def test_face_makeup_pressure_present_and_satisfied(self):
        # 唱功+点名花脸场景里, 应出现 37 分钟级别的勾脸赶场核算且全部满足
        plan = plan_show(DEMO_REQUESTS[0])
        face_rows = [t for t in plan.schedule.transitions
                     if t.required_minutes >= 37 and (t.from_makeup == MAKEUP_FACE
                                                      or t.to_makeup == MAKEUP_FACE)]
        self.assertTrue(face_rows, "未出现花脸勾脸赶场核算")
        self.assertTrue(all(t.ok for t in face_rows))

    def test_tight_budget_triggers_cuts_or_fits(self):
        plan = plan_show("今晚场子小，时间紧，总共75分钟，热闹点")
        self._assert_valid_plan(plan)
        self.assertLessEqual(plan.schedule.total_minutes, 75)


class CliTests(unittest.TestCase):
    def test_cli_plan_json(self):
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = cli_main(["plan", "老戏迷想听唱功戏，两个小时", "--json", "--top", "5"])
            output = buf.getvalue()
        self.assertEqual(rc, 0)
        data = json.loads(output)
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["candidates"]), 5)

    def test_cli_catalog(self):
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = cli_main(["catalog"])
        self.assertEqual(rc, 0)
        self.assertIn("三岔口", buf.getvalue())
        self.assertIn("张铁山", buf.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
