"""出场顺序时间线与硬规则校验。

时间轴以开锣时刻为 0 分钟。每出戏占用其 minutes; 相邻两出之间可以插入
“换装缓冲”。缓冲下限按跨场同一演员的卸妆 + 下一场扮装时间取最大值
(花脸勾脸 25 分 + 卸妆 12 分, 是最吃时间的组合)。

校验内容:
  * 每个演员相邻两次出场之间的真实间隔 >= 换装所需;
  * 同一主演不得在相邻两出都扛重头唱段;
  * 总时长(含缓冲) <= 演出点给的预算;
  * 戏单至少 3 出, 且首/次末/末分别对应开锣/压轴/大轴位置。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .casting import Assignment, assignments_by_slot
from .model import (
    DEFAULT_START_CLOCK,
    MAKEUP_LABEL,
    MAKEUP_MINUTES,
    REMOVE_MINUTES,
    Play,
)


@dataclass
class BufferNote:
    boundary: int          # 第 boundary 出与第 boundary+1 出之间
    minutes: int           # 该边界插入的缓冲
    reasons: list[str] = field(default_factory=list)


@dataclass
class SlotPlan:
    slot: int
    position: str          # 开锣戏 / 中场 / 压轴 / 大轴
    play: Play
    start_min: int
    end_min: int
    buffer_after: int     # 演完本出后插入的缓冲(最后一行为 0)
    buffer_reasons: list[str] = field(default_factory=list)


@dataclass
class TransitionCheck:
    actor_id: str
    actor_name: str
    from_slot: int
    from_play: str
    from_role: str
    from_makeup: str
    to_slot: int
    to_play: str
    to_role: str
    to_makeup: str
    gap_minutes: int
    required_minutes: int

    @property
    def ok(self) -> bool:
        return self.gap_minutes >= self.required_minutes

    @property
    def slack(self) -> int:
        return self.gap_minutes - self.required_minutes


@dataclass
class Violation:
    code: str
    message: str
    severity: str = "error"   # error / warning


@dataclass
class Schedule:
    slots: list[SlotPlan]
    transitions: list[TransitionCheck]
    violations: list[Violation]
    total_minutes: int
    buffers_total: int
    start_clock: str

    def errors(self) -> list[Violation]:
        return [v for v in self.violations if v.severity == "error"]


def parse_clock(clock: str) -> int:
    h, m = clock.split(":")
    return int(h) * 60 + int(m)


def format_clock(offset_min: int, start_clock: str = DEFAULT_START_CLOCK) -> str:
    """把相对开锣的分钟偏移加成墙钟时间(支持跨小时)。"""
    base = parse_clock(start_clock)
    total = base + offset_min
    h = (total // 60) % 24
    m = total % 60
    return f"{h:02d}:{m:02d}"


def position_label(slot: int, n: int) -> str:
    if n <= 1:
        return "独戏"
    if slot == 0:
        return "开锣戏"
    if slot == n - 1:
        return "大轴"
    if slot == n - 2:
        return "压轴"
    return f"中场第{slot}出"


def _cumulative(order: list[Play], buffers: list[int]) -> tuple[list[int], list[int]]:
    starts: list[int] = []
    ends: list[int] = []
    t = 0
    for i, play in enumerate(order):
        starts.append(t)
        t += play.minutes
        ends.append(t)
        if i < len(buffers):
            t += buffers[i]
    return starts, ends


def build_schedule(
    order: list[Play],
    assignments: list[Assignment],
    budget_minutes: int,
    start_clock: str = DEFAULT_START_CLOCK,
) -> Schedule:
    n = len(order)
    by_slot = assignments_by_slot(assignments)

    buffers = [0] * max(0, n - 1)
    reasons: list[list[str]] = [[] for _ in range(max(0, n - 1))]

    # 1) 相邻两场直接赶场: 同一演员跨边界 -> 缓冲至少满足卸妆+扮装
    for b in range(n - 1):
        cur = {a.actor_id: a for a in by_slot.get(b, [])}
        nxt = {a.actor_id: a for a in by_slot.get(b + 1, [])}
        for aid, a1 in cur.items():
            a2 = nxt.get(aid)
            if a2 is None:
                continue
            required = REMOVE_MINUTES[a1.makeup] + MAKEUP_MINUTES[a2.makeup]
            if required > buffers[b]:
                buffers[b] = required
            reasons[b].append(
                f"{a1.actor_name} 赶场: 《{a1.play_name}》{a1.character}"
                f"({MAKEUP_LABEL[a1.makeup]}) → 《{a2.play_name}》{a2.character}"
                f"({MAKEUP_LABEL[a2.makeup]}), 需 {required} 分钟"
            )

    # 2) 跨场(中间夹着别的戏)的连续出场: 用真实间隔复核, 不足就在前一场后补缓冲
    for _ in range(200):
        starts, ends = _cumulative(order, buffers)
        violated = False
        appearances: dict[str, list[Assignment]] = {}
        for a in assignments:
            appearances.setdefault(a.actor_id, []).append(a)
        for aid, apps in appearances.items():
            apps.sort(key=lambda a: a.slot)
            for prev, nxt in zip(apps, apps[1:]):
                gap = starts[nxt.slot] - ends[prev.slot]
                required = REMOVE_MINUTES[prev.makeup] + MAKEUP_MINUTES[nxt.makeup]
                if gap < required:
                    deficit = required - gap
                    buffers[prev.slot] += deficit
                    reasons[prev.slot].append(
                        f"{prev.actor_name} 跨场赶《{nxt.play_name}》: "
                        f"间隔仅 {gap} 分钟, 还差 {deficit} 分钟换装"
                    )
                    violated = True
                    break
        if not violated:
            break

    starts, ends = _cumulative(order, buffers)

    # 3) 逐演员相邻出场的换装核对表
    transitions: list[TransitionCheck] = []
    appearances: dict[str, list[Assignment]] = {}
    for a in assignments:
        appearances.setdefault(a.actor_id, []).append(a)
    for aid, apps in appearances.items():
        apps.sort(key=lambda a: a.slot)
        for prev, nxt in zip(apps, apps[1:]):
            gap = starts[nxt.slot] - ends[prev.slot]
            required = REMOVE_MINUTES[prev.makeup] + MAKEUP_MINUTES[nxt.makeup]
            transitions.append(TransitionCheck(
                actor_id=aid, actor_name=prev.actor_name,
                from_slot=prev.slot, from_play=prev.play_name, from_role=prev.character,
                from_makeup=prev.makeup,
                to_slot=nxt.slot, to_play=nxt.play_name, to_role=nxt.character,
                to_makeup=nxt.makeup, gap_minutes=gap, required_minutes=required,
            ))
    transitions.sort(key=lambda t: (t.from_slot, t.actor_id))

    # 4) 组装 SlotPlan
    slots: list[SlotPlan] = []
    for i, play in enumerate(order):
        slots.append(SlotPlan(
            slot=i,
            position=position_label(i, n),
            play=play,
            start_min=starts[i],
            end_min=ends[i],
            buffer_after=buffers[i] if i < n - 1 else 0,
            buffer_reasons=reasons[i] if i < n - 1 else [],
        ))

    total = ends[-1] if n else 0
    buffers_total = sum(buffers)
    violations: list[Violation] = []

    # 5) 规则校验
    if n < 3:
        violations.append(Violation("too_few_plays", f"整台只有 {n} 出, 撑不起开锣/压轴/大轴格局"))

    for t in transitions:
        if not t.ok:
            violations.append(Violation(
                "change_time",
                f"{t.actor_name}《{t.from_play}》→《{t.to_play}》换装间隔 {t.gap_minutes} 分"
                f" < 所需 {t.required_minutes} 分",
            ))

    for b in range(n - 1):
        cur_heavy = {a.actor_id: a for a in by_slot.get(b, []) if a.heavy_lead}
        nxt_heavy = {a.actor_id: a for a in by_slot.get(b + 1, []) if a.heavy_lead}
        for aid, a1 in cur_heavy.items():
            a2 = nxt_heavy.get(aid)
            if a2 is not None:
                violations.append(Violation(
                    "lead_double_heavy",
                    f"{a1.actor_name} 在相邻两出《{a1.play_name}》({a1.character})与"
                    f"《{a2.play_name}》({a2.character})都唱重头唱段, 违反主演不连唱",
                ))

    if total > budget_minutes:
        violations.append(Violation(
            "over_budget",
            f"整台含换装缓冲共 {total} 分钟, 超出演出点预算 {budget_minutes} 分钟"
            f"({total - budget_minutes} 分钟)",
        ))

    # 注: 开锣/压轴/大轴的适配度由 planner 的需求感知联合分配负责,
    # 这里不再把“适配分不高”当作告警——关键词脚本在特定口味下有意选位。

    return Schedule(
        slots=slots,
        transitions=transitions,
        violations=violations,
        total_minutes=total,
        buffers_total=buffers_total,
        start_clock=start_clock,
    )
