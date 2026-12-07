"""把 Plan 渲染成可读的中文戏单文本, 以及机器可读的 JSON 结构。"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import asdict
from typing import Any

from .casting import Assignment
from .model import MAKEUP_LABEL
from .planner import Plan
from .schedule import format_clock


def _dwidth(text: str) -> int:
    """字符串在等宽终端里的显示宽度(中日韩全角字符按 2 列)。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    """按显示宽度右侧补空格到 width。"""
    return text + " " * max(0, width - _dwidth(text))


def _trunc(text: str, max_width: int) -> str:
    """按显示宽度截断并加省略号。"""
    if _dwidth(text) <= max_width:
        return text
    out = ""
    width = 0
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if width + w > max_width - 1:
            return out + "…"
        out += ch
        width += w
    return out


def _bar(title: str, width: int = 72) -> str:
    return "=" * width + f"\n{title}\n" + "=" * width


def _group_assignments(plan: Plan) -> dict[int, list[Assignment]]:
    grouped: dict[int, list[Assignment]] = {}
    for a in plan.assignments:
        grouped.setdefault(a.slot, []).append(a)
    return grouped


def render_plan(plan: Plan, top_candidates: int = 10) -> str:
    b = plan.brief
    sched = plan.schedule
    lines: list[str] = []

    lines.append(_bar("县剧团下乡演出 · 折子戏排戏助手 —— 今晚戏单方案"))
    lines.append("")
    lines.append("【一、演出点的大白话要求】")
    lines.append(f"  原话：{plan.request}")
    lines.append(f"  解析：{_brief_summary(b)}")
    if b.hits:
        lines.append("  关键词线索：")
        for h in b.hits:
            lines.append(f"    · {h}")
    lines.append("")

    # 候选
    lines.append(f"【二、关键词选戏脚本(扮演模型) · 候选排行 Top {min(top_candidates, len(plan.ranked))}】")
    lines.append("  " + _pad("排名", 5) + _pad("戏码", 18) + _pad("类型", 8)
                 + _pad("时长", 7) + _pad("得分", 7) + "入选理由")
    selected_ids = {p.id for p in plan.order}
    for i, rp in enumerate(plan.ranked[:top_candidates], 1):
        mark = "★" if rp.play.id in selected_ids else " "
        name = f"{mark}《{rp.play.name.split('·')[0]}》"
        reason = _trunc(rp.match_summary, 52)
        lines.append(
            "  " + _pad(str(i), 5) + _pad(name, 18) + _pad(rp.play.kind, 8)
            + _pad(f"{rp.play.minutes}分", 7) + _pad(f"{rp.score:.1f}", 7) + reason
        )
    lines.append("  (★ 为本台最终入选; 完整 20 出评分见 --json)")
    lines.append("")

    # 戏单总览
    lines.append("【三、最终戏单 · 出场顺序】")
    start = plan.start_clock
    end_clock = format_clock(sched.slots[-1].end_min, start) if sched.slots else start
    lines.append(
        f"  开锣 {start} ｜ 预计散戏 {end_clock} ｜ "
        f"演出+换装缓冲共 {sched.total_minutes} 分钟(预算 {b.budget_minutes}) ｜ "
        f"共 {len(plan.order)} 出, 其中换装缓冲合计 {sched.buffers_total} 分钟"
    )
    lines.append("")
    lines.append("  " + _pad("次序", 6) + _pad("位置", 9) + _pad("剧目", 22)
                 + _pad("类型", 8) + _pad("时长", 7) + "时间")
    for slot in sched.slots:
        name = f"《{slot.play.name}》"
        time_range = f"{format_clock(slot.start_min, start)}-{format_clock(slot.end_min, start)}"
        lines.append(
            "  " + _pad(f"第{slot.slot + 1}出", 6) + _pad(slot.position, 9)
            + _pad(name, 22) + _pad(slot.play.kind, 8)
            + _pad(f"{slot.play.minutes}分", 7) + time_range
        )
    lines.append("")

    # 逐出分派
    lines.append("【四、逐出演员分派】")
    grouped = _group_assignments(plan)
    for slot in sched.slots:
        p = slot.play
        tr = f"{format_clock(slot.start_min, start)}–{format_clock(slot.end_min, start)}"
        lines.append("-" * 72)
        lines.append(
            f"  第{slot.slot + 1}出 【{slot.position}】《{p.name}》"
            f"（{p.kind}，{p.minutes} 分钟，{tr}）"
        )
        if p.blurb:
            lines.append(f"    看点：{p.blurb}")
        for a in grouped.get(slot.slot, []):
            tags = []
            if a.lead:
                tags.append("主演")
            if a.sing >= 3:
                tags.append("重头唱段")
            elif a.sing >= 2:
                tags.append("有唱")
            if a.wu >= 2:
                tags.append("重头武打")
            makeup = MAKEUP_LABEL.get(a.makeup, a.makeup)
            tag_str = f"〔{a.hangdang}·{makeup}"
            if tags:
                tag_str += "·" + "/".join(tags)
            tag_str += "〕"
            lines.append(
                f"    · {a.actor_name}（{a.actor_tier}）饰 {a.character} {tag_str}"
            )
        if slot.buffer_after > 0:
            buf_start = format_clock(slot.end_min, start)
            buf_end = format_clock(slot.end_min + slot.buffer_after, start)
            lines.append(f"    ⏱ 换场换装缓冲 {slot.buffer_after} 分钟（{buf_start}–{buf_end}）")
            for r in slot.buffer_reasons:
                lines.append(f"        - {r}")
    lines.append("-" * 72)
    lines.append("")

    # 赶场换装核对
    lines.append("【五、演员赶场换装核对】（间隔 = 下一场开演 − 上一场演完）")
    if not sched.transitions:
        lines.append("  无演员跨场。")
    for t in sched.transitions:
        mark = "✓" if t.ok else "✗"
        lines.append(
            f"  {mark} {t.actor_name}：《{t.from_play}》{t.from_role}"
            f"({MAKEUP_LABEL.get(t.from_makeup, t.from_makeup)}) → "
            f"《{t.to_play}》{t.to_role}({MAKEUP_LABEL.get(t.to_makeup, t.to_makeup)})"
            f"  间隔 {t.gap_minutes:>2} 分 / 需 {t.required_minutes:>2} 分"
            + ("" if t.ok else "  ← 时间不足!")
        )
    lines.append("")

    # 规矩核对
    lines.append("【六、戏班规矩核对】")
    n = len(sched.slots)
    if n >= 3:
        op, yz, dz = sched.slots[0], sched.slots[n - 2], sched.slots[n - 1]
        lines.append(
            f"  ✓ 开锣戏：《{op.play.name}》—— 适配度 {op.play.opener_fit}/3，"
            f"短而提神，负责开场聚人"
        )
        lines.append(
            f"  ✓ 压轴：《{yz.play.name}》—— 适配度 {yz.play.yazhou_fit}/3，"
            f"唱做重头，押在大轴前"
        )
        lines.append(
            f"  ✓ 大轴：《{dz.play.name}》—— 适配度 {dz.play.finale_fit}/3，"
            f"看家大戏，压台收场"
        )
    double = [v for v in sched.violations if v.code == "lead_double_heavy"]
    if double:
        for v in double:
            lines.append(f"  ✗ 主演连唱：{v.message}")
    else:
        lines.append("  ✓ 主演不连唱两出重头唱段（相邻重头已用换角/交错排开）")
    change_bad = [v for v in sched.violations if v.code == "change_time"]
    lines.append(f"  {'✓' if not change_bad else '✗'} 全部赶场换装时间留足"
                 f"（花脸勾脸按 25 分钟扮装 + 12 分钟卸妆核算）")
    over = [v for v in sched.violations if v.code == "over_budget"]
    if over:
        lines.append(f"  ✗ 时长预算：{over[0].message}")
    else:
        lines.append(f"  ✓ 总时长 {sched.total_minutes} 分钟 ≤ 预算 {b.budget_minutes} 分钟"
                     f"（余 {b.budget_minutes - sched.total_minutes} 分钟机动）")
    warns = [v for v in sched.violations if v.severity == "warning"]
    for w in warns:
        lines.append(f"  ! {w.message}")
    lines.append("")

    # 砍戏记录
    lines.append("【七、砍戏记录】")
    if not plan.cuts:
        lines.append("  候选戏码一次排下, 无需砍戏。")
    else:
        lines.append(f"  共砍掉 {len(plan.cuts)} 出（编排迭代 {plan.iterations} 轮）：")
        for i, c in enumerate(plan.cuts, 1):
            lines.append(f"  ✂ 第{i}刀 《{c.name}》")
            lines.append(f"      取舍理由：{c.reason}")
            if c.detail:
                lines.append(f"      当时情况：{c.detail}")
    lines.append("")
    lines.append("（本方案由 opera_planner 自动编排；关键词脚本扮演选戏模型，"
                 "可改 `opera_planner/catalog.py` 调整剧目与花名册。）")
    return "\n".join(lines)


def _brief_summary(b) -> str:
    parts = [f"时长预算 {b.budget_minutes} 分钟"]
    if b.target_count:
        parts.append(f"点名 {b.target_count} 出")
    prefs = []
    for label, val in (("唱功", b.sing), ("武打", b.wu), ("热闹", b.lively),
                       ("喜剧", b.comedy), ("老少同乐", b.family), ("悲苦公案", b.sad)):
        if val > 0:
            prefs.append(f"{label}{val:.1f}")
    if prefs:
        parts.append("偏好(" + "、".join(prefs) + ")")
    if b.want_hangdang:
        parts.append("行当=" + "/".join(b.want_hangdang))
    if b.featured_actor_ids:
        parts.append("点名演员=" + ",".join(b.featured_actor_ids))
    if b.absent_actor_ids:
        parts.append("缺席演员=" + ",".join(b.absent_actor_ids))
    if b.tight_time:
        parts.append("时间紧")
    return "；".join(parts)


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def _assignment_dict(a: Assignment) -> dict[str, Any]:
    return asdict(a)


def plan_to_dict(plan: Plan, candidate_limit: int = 20) -> dict[str, Any]:
    sched = plan.schedule
    return {
        "request": plan.request,
        "brief": {
            "text": plan.brief.text,
            "preferences": {
                "sing": plan.brief.sing, "wu": plan.brief.wu,
                "lively": plan.brief.lively, "comedy": plan.brief.comedy,
                "family": plan.brief.family, "sad": plan.brief.sad,
            },
            "budget_minutes": plan.brief.budget_minutes,
            "target_count": plan.brief.target_count,
            "tight_time": plan.brief.tight_time,
            "want_hangdang": plan.brief.want_hangdang,
            "featured_actor_ids": plan.brief.featured_actor_ids,
            "absent_actor_ids": plan.brief.absent_actor_ids,
            "hits": plan.brief.hits,
        },
        "start_clock": plan.start_clock,
        "total_minutes": sched.total_minutes,
        "buffers_total": sched.buffers_total,
        "end_clock": format_clock(sched.slots[-1].end_min, plan.start_clock) if sched.slots else None,
        "iterations": plan.iterations,
        "candidates": [
            {
                "rank": i + 1,
                "id": rp.play.id,
                "name": rp.play.name,
                "kind": rp.play.kind,
                "minutes": rp.play.minutes,
                "score": rp.score,
                "reasons": rp.reasons,
                "selected": rp.play.id in {p.id for p in plan.order},
            }
            for i, rp in enumerate(plan.ranked[:candidate_limit])
        ],
        "program": [
            {
                "slot": s.slot + 1,
                "position": s.position,
                "play_id": s.play.id,
                "name": s.play.name,
                "kind": s.play.kind,
                "minutes": s.play.minutes,
                "start": format_clock(s.start_min, plan.start_clock),
                "end": format_clock(s.end_min, plan.start_clock),
                "buffer_after_minutes": s.buffer_after,
                "buffer_reasons": s.buffer_reasons,
                "cast": [_assignment_dict(a) for a in plan.assignments if a.slot == s.slot],
            }
            for s in sched.slots
        ],
        "transitions": [asdict(t) for t in sched.transitions],
        "violations": [asdict(v) for v in sched.violations],
        "cuts": [asdict(c) for c in plan.cuts],
        "ok": plan.ok,
    }


def dump_json(plan: Plan, candidate_limit: int = 20) -> str:
    return json.dumps(plan_to_dict(plan, candidate_limit), ensure_ascii=False, indent=2)
