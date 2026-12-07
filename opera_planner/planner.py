"""排戏总编排: 解析要求 → 关键词选候选 → 定锚点 → 排顺序/派演员/算时间
→ 校验 → 凑不齐时按可解释策略砍戏, 直到得到一台全部硬约束通过的戏单。

砍戏策略(用户把“砍哪出”的决定权交给助手, 这里给出明确规则):
  1. 先靠顺序优化和换演员消化冲突, 不轻易砍;
  2. 实在凑不齐时, 优先砍“与演出点原话匹配分最低 + 时长最长 + 同类型重复
     + 占用换装缓冲最多”的非锚点戏;
  3. 开锣/压轴/大轴三个位置尽量保留, 非砍锚点不可时再重选锚点;
  4. 每次砍戏都记录原因, 戏单上向演出点交代明白。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .casting import Assignment, CastingError, cast_program
from .catalog import ACTORS, PLAYS
from .model import (
    DEFAULT_BUDGET_MINUTES,
    DEFAULT_START_CLOCK,
    Actor,
    Brief,
    Play,
)
from .nlu import parse_request
from .scoring import RankedPlay, rank_candidates
from .schedule import Schedule, build_schedule


@dataclass
class CutRecord:
    play_id: str
    name: str
    reason: str
    detail: str = ""


@dataclass
class Evaluation:
    order: list[Play]
    assignments: list[Assignment]
    schedule: Schedule | None = None
    cast_error: CastingError | None = None

    def hard_count(self) -> int:
        if self.cast_error is not None:
            return 1
        assert self.schedule is not None
        return len(self.schedule.errors())

    def objective(self) -> int:
        """顺序搜索的目标: 硬冲突越少越好, 其次总时长越短越好。"""
        if self.cast_error is not None:
            return 10**9
        assert self.schedule is not None
        return self.hard_count() * 100_000 + self.schedule.total_minutes


@dataclass
class Plan:
    request: str
    brief: Brief
    ranked: list[RankedPlay]
    order: list[Play]
    assignments: list[Assignment]
    schedule: Schedule
    cuts: list[CutRecord] = field(default_factory=list)
    start_clock: str = DEFAULT_START_CLOCK
    iterations: int = 0

    @property
    def ok(self) -> bool:
        return not self.schedule.errors()


# ---------------------------------------------------------------------------
# 出数估计
# ---------------------------------------------------------------------------

def infer_desired_count(brief: Brief) -> int:
    if brief.target_count is not None:
        return max(3, min(10, brief.target_count))
    budget = min(brief.budget_minutes, 120) if brief.tight_time else brief.budget_minutes
    # 每出约 22 分钟戏 + 摊薄换装/换场时间, 按 ~26 分钟/出估算并四舍五入
    n = max(3, min(8, round(budget / 26)))
    return n


# ---------------------------------------------------------------------------
# 锚点选择与顺序构造
# ---------------------------------------------------------------------------

def _anchor_utility(rp: RankedPlay, slot_kind: str) -> float:
    """单个戏在某个锚点位置上的适配效用。

    三个位置的讲究不同, 权重也不同:
      开锣: 最看重“短而提神、能聚人”, 位置适配权重高;
      压轴: 是全场口味的集中展示(老戏迷的主菜), 匹配分主导;
      大轴: 要号召力/规模压台, 两者兼顾。
    """
    spec = {
        "opener": ("opener_fit", 0.60, 12.0),
        "yazhou": ("yazhou_fit", 0.90, 6.0),
        "finale": ("finale_fit", 0.80, 8.0),
    }[slot_kind]
    fit_attr, rel_w, fit_w = spec
    return rp.score * rel_w + getattr(rp.play, fit_attr) * fit_w


def _coverage_bonus(triple: tuple[RankedPlay, RankedPlay, RankedPlay], brief: Brief) -> float:
    """三个锚点对演出点主要口味的覆盖奖励, 防止锚点全偏同一类。"""
    plays = [rp.play for rp in triple]
    bonus = 0.0
    if brief.sing >= 1.0 and any(p.sing_load >= 3 for p in plays):
        bonus += 10.0  # 老戏迷要的唱功主菜必须在锚点里
    if brief.wu >= 1.0 and any(p.wu_load >= 2 for p in plays):
        bonus += 10.0  # 武打/热闹要求要有硬武戏压阵
    if brief.comedy >= 1.0 and any(
            any(m in p.moods for m in ("喜剧", "轻松")) for p in plays):
        bonus += 10.0
    if brief.family >= 1.5 and any(
            p.minutes <= 20 and (p.wu_load >= 2 or any(m in p.moods for m in ("喜剧", "喜庆")))
            for p in plays):
        bonus += 6.0   # 老人小孩在场时, 锚点里有短而热闹/逗乐的戏
    return bonus


def _choose_anchors(
    pool: list[RankedPlay],
    rank_pos: dict[str, int],
    brief: Brief | None = None,
) -> tuple[Play, Play, Play]:
    """联合挑选 (开锣, 压轴, 大轴): 枚举前 12 名候选的不重复三位置分配,
    取总效用(含口味覆盖奖励)最高者(12*11*10=1320 种, 确定性)。
    避免贪心逐个挑造成的锁死, 也保证主要口味在锚点中有代表。"""
    candidates = sorted(pool, key=lambda rp: (-rp.score, rp.play.id))[:12]
    best_key: tuple[float, int] | None = None
    best_triple: tuple[RankedPlay, RankedPlay, RankedPlay] | None = None
    for opener_rp in candidates:
        for yazhou_rp in candidates:
            if yazhou_rp.play.id == opener_rp.play.id:
                continue
            for finale_rp in candidates:
                if finale_rp.play.id in (opener_rp.play.id, yazhou_rp.play.id):
                    continue
                triple = (opener_rp, yazhou_rp, finale_rp)
                util = (
                    _anchor_utility(opener_rp, "opener")
                    + _anchor_utility(yazhou_rp, "yazhou")
                    + _anchor_utility(finale_rp, "finale")
                    + (_coverage_bonus(triple, brief) if brief is not None else 0.0)
                )
                rank_sum = (rank_pos[opener_rp.play.id]
                            + rank_pos[yazhou_rp.play.id]
                            + rank_pos[finale_rp.play.id])
                key = (util, -rank_sum)  # 同效用时优先候选排名更靠前的组合
                if best_key is None or key > best_key:
                    best_key = key
                    best_triple = triple
    assert best_triple is not None
    opener_rp, yazhou_rp, finale_rp = best_triple
    return opener_rp.play, yazhou_rp.play, finale_rp.play


def _energy_bucket(play: Play) -> int:
    """0=文戏/轻戏, 1=武打/热闹戏。用于中西交替排列。"""
    if play.wu_load >= 2 or any(m in play.moods for m in ("热闹", "喜庆", "惊险")):
        return 1
    return 0


def order_middles(middles: list[Play], ranked_map: dict[str, RankedPlay]) -> list[Play]:
    """中段戏排序: 高匹配优先, 同时尽量文武交替、避免两出重头唱段相邻。"""
    remaining = list(middles)
    if not remaining:
        return []
    remaining.sort(key=lambda p: (-ranked_map[p.id].score, p.id))
    chosen = [remaining.pop(0)]

    while remaining:
        prev = chosen[-1]
        prev_energy = _energy_bucket(prev)
        prev_heavy_sing = prev.sing_load >= 3
        best_idx = 0
        best_key = None
        for i, p in enumerate(remaining):
            score = ranked_map[p.id].score
            bonus = 0.0
            if _energy_bucket(p) != prev_energy:
                bonus += 8.0  # 文武交替
            if not (p.sing_load >= 3 and prev_heavy_sing):
                bonus += 5.0  # 避免两出重头唱功紧挨着
            key = (score + bonus, -i)  # 同分时取列表靠前者(确定性)
            if best_key is None or key > best_key:
                best_key = key
                best_idx = i
        chosen.append(remaining.pop(best_idx))
    return chosen


def assemble_order(
    ranked: list[RankedPlay],
    remaining_ids: set[str],
    desired: int,
    brief: Brief | None = None,
) -> list[Play]:
    """从候选池中选出一台戏: 先定开锣/压轴/大轴三个锚点, 再补中段并排序。

    brief 用于兑现演出点的明确“配额”要求(如“再掺一个逗乐的小戏”:
    喜剧信号够强时, 中段强制留一个喜剧/轻松小戏的位置)。
    """
    pool = [rp for rp in ranked if rp.play.id in remaining_ids]
    if len(pool) < 3:
        # 极端情况下池子不够, 有多少用多少
        return [rp.play for rp in pool]

    ranked_map = {rp.play.id: rp for rp in pool}
    rank_pos = {rp.play.id: i for i, rp in enumerate(ranked)}

    opener, yazhou, finale = _choose_anchors(pool, rank_pos, brief)

    anchors = {opener.id, yazhou.id, finale.id}
    middles_pool = [rp.play for rp in pool if rp.play.id not in anchors]
    middles_pool.sort(key=lambda p: (-ranked_map[p.id].score, p.id))
    middle_count = max(0, desired - 3)

    # 明确的喜剧配额: 原话有“逗乐/喜剧/轻松”等强信号时, 必进一出喜剧小戏
    forced: list[Play] = []
    if brief is not None and brief.comedy >= 1.0:
        comedies = [p for p in middles_pool
                    if any(m in p.moods for m in ("喜剧", "轻松"))]
        if comedies:
            comedies.sort(key=lambda p: (-ranked_map[p.id].score, p.id))
            forced.append(comedies[0])

    capacity = max(middle_count, len(forced))
    chosen: list[Play] = list(forced)
    for play in middles_pool:
        if len(chosen) >= capacity:
            break
        if any(p.id == play.id for p in chosen):
            continue
        chosen.append(play)

    middles = order_middles(chosen, ranked_map)

    # 结构: 开锣 | 中段... | 压轴 | 大轴
    return [opener, *middles, yazhou, finale]


# ---------------------------------------------------------------------------
# 评估 + 中段顺序局部搜索
# ---------------------------------------------------------------------------

def evaluate_order(
    order: list[Play],
    brief: Brief,
    start_clock: str,
    actors: tuple[Actor, ...] | list[Actor] = ACTORS,
) -> Evaluation:
    try:
        assignments = cast_program(order, brief, actors)
    except CastingError as exc:
        return Evaluation(order=order, assignments=[], cast_error=exc)
    schedule = build_schedule(order, assignments, brief.budget_minutes, start_clock)
    return Evaluation(order=order, assignments=assignments, schedule=schedule)


def optimize_middle_order(
    order: list[Play],
    brief: Brief,
    start_clock: str,
    actors: tuple[Actor, ...] | list[Actor] = ACTORS,
) -> Evaluation:
    """固定三个锚点位置, 对中段做两两交换的爬山搜索, 取目标最优的评估。"""
    n = len(order)
    if n <= 3:
        return evaluate_order(order, brief, start_clock, actors)

    mid_lo, mid_hi = 1, n - 2  # 中段下标 [1, n-2), 即 1..n-3
    base = evaluate_order(order, brief, start_clock, actors)
    best_eval = base
    best_obj = base.objective()

    # 两个初始中段排列: 启发式排列(传入顺序) 与 剧目 id 排序的确定性兜底
    starts: list[list[Play]] = [list(order)]
    rel_sorted_mid = sorted(order[mid_lo:mid_hi], key=lambda p: p.id)
    alt = list(order)
    alt[mid_lo:mid_hi] = rel_sorted_mid
    starts.append(alt)

    for start_order in starts:
        current = list(start_order)
        cur_eval = evaluate_order(current, brief, start_clock, actors)
        cur_obj = cur_eval.objective()
        if cur_obj < best_obj:
            best_obj, best_eval = cur_obj, cur_eval

        improved = True
        guard = 0
        while improved and guard < 30:
            guard += 1
            improved = False
            best_swap = None
            best_swap_obj = cur_obj
            for i in range(mid_lo, mid_hi):
                for j in range(i + 1, mid_hi):
                    candidate = list(current)
                    candidate[i], candidate[j] = candidate[j], candidate[i]
                    ev = evaluate_order(candidate, brief, start_clock, actors)
                    obj = ev.objective()
                    if obj < best_swap_obj:
                        best_swap_obj = obj
                        best_swap = (i, j, ev)
            if best_swap is not None:
                i, j, ev = best_swap
                current[i], current[j] = current[j], current[i]
                cur_eval, cur_obj = ev, best_swap_obj
                if cur_obj < best_obj:
                    best_obj, best_eval = cur_obj, cur_eval
                improved = True

    return best_eval


# ---------------------------------------------------------------------------
# 砍戏决策
# ---------------------------------------------------------------------------

def _heavy_adjacent_pairs(ev: Evaluation) -> list[tuple[Play, Play, str]]:
    """返回 (左戏, 右戏, 演员名) 的主演连唱冲突对。"""
    if ev.schedule is None:
        return []
    by_slot: dict[int, list[Assignment]] = {}
    for a in ev.assignments:
        by_slot.setdefault(a.slot, []).append(a)
    pairs: list[tuple[Play, Play, str]] = []
    order = ev.order
    for b in range(len(order) - 1):
        left = {a.actor_id: a for a in by_slot.get(b, []) if a.heavy_lead}
        right = {a.actor_id: a for a in by_slot.get(b + 1, []) if a.heavy_lead}
        for aid, a1 in left.items():
            a2 = right.get(aid)
            if a2 is not None:
                pairs.append((order[b], order[b + 1], a1.actor_name))
    return pairs


def choose_cut(
    ev: Evaluation,
    brief: Brief,
    ranked_map: dict[str, RankedPlay],
) -> tuple[Play, str, str]:
    """决定砍掉当前戏单里的哪一出, 返回 (戏, 简短原因, 详细说明)。"""
    order = ev.order
    n = len(order)

    # 情况 1: 有角色派不出演员
    if ev.cast_error is not None:
        play = ev.cast_error.play
        role = ev.cast_error.role
        return play, (
            f"《{play.name}》的{role.character}({role.hangdang})今晚花名册里凑不齐人, 先砍此出"
        ), "行当覆盖不足或演员全部缺席, 无法完成分派"

    assert ev.schedule is not None
    codes = {v.code for v in ev.schedule.errors()}

    # 情况 2: 主演连唱无法靠换角/排序消除 —— 砍匹配分较低的那出
    if "lead_double_heavy" in codes:
        pairs = _heavy_adjacent_pairs(ev)
        if pairs:
            left, right, actor = pairs[0]
            victim = min((left, right), key=lambda p: ranked_map[p.id].score)
            other = right if victim.id == left.id else left
            return victim, (
                f"{actor}在《{left.name}》《{right.name}》连扛两出重头唱段, "
                f"排序和换角都错不开, 砍掉匹配分较低的《{victim.name}》"
            ), f"保留《{other.name}》(匹配分更高或锚点更重要), 保护主演嗓子"

    # 情况 3: 超时/换装缓冲挤占预算 —— 综合评分挑最该砍的
    over = "over_budget" in codes
    scored: list[tuple[float, int, Play, list[str]]] = []
    for i, play in enumerate(order):
        rp = ranked_map[play.id]
        is_anchor = i == 0 or i == n - 2 or i == n - 1
        same_kind = sum(1 for q in order if q.id != play.id and q.kind == play.kind)
        slot = ev.schedule.slots[i]
        buffer_burden = slot.buffer_after + (
            ev.schedule.slots[i - 1].buffer_after if i > 0 else 0
        )
        cut_score = (
            (120.0 - rp.score)          # 匹配分越低越该砍
            + play.minutes * (2.0 if over else 1.0)  # 越长越占时间
            + same_kind * 6.0           # 同类型重复度
            + buffer_burden * 0.5       # 赶场缓冲负担
            - (25.0 if is_anchor else 0.0)  # 锚点戏保护性扣分
        )
        why = [
            f"关键词匹配分 {rp.score:.0f}(本场偏低)" if rp.score < 55 else f"匹配分 {rp.score:.0f}",
            f"时长 {play.minutes} 分钟",
        ]
        if same_kind:
            why.append(f"与同台 {same_kind} 出同为{play.kind}")
        if buffer_burden >= 20:
            why.append(f"涉及换装缓冲约 {buffer_burden} 分钟(花脸勾脸等)")
        if is_anchor:
            why.append("虽为锚点戏仍参与取舍")
        scored.append((cut_score, i, play, why))

    scored.sort(key=lambda t: (-t[0], t[1]))
    _, idx, victim, why = scored[0]
    position = ev.schedule.slots[idx].position
    reason = f"砍《{victim.name}》({position}): " + "、".join(why)
    detail = (
        f"当前整台 {ev.schedule.total_minutes} 分钟(含换装缓冲 {ev.schedule.buffers_total} 分钟), "
        f"预算 {brief.budget_minutes} 分钟; 砍此出后重排并重新核算换装"
    )
    return victim, reason, detail


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def plan_show(
    request: str,
    start_clock: str = DEFAULT_START_CLOCK,
    actors: tuple[Actor, ...] | list[Actor] = ACTORS,
    plays: tuple[Play, ...] | list[Play] = PLAYS,
    max_iterations: int = 24,
    budget_override: int | None = None,
) -> Plan:
    brief = parse_request(request, actors)
    if budget_override is not None:
        brief.budget_minutes = budget_override
    # 原话里明确说了开锣时刻就以原话为准, 否则用命令行/默认值
    clock = brief.start_clock or start_clock
    ranked = rank_candidates(brief, plays)
    ranked_map = {rp.play.id: rp for rp in ranked}

    remaining_ids = {p.id for p in plays}
    desired = infer_desired_count(brief)
    cuts: list[CutRecord] = []

    last_eval: Evaluation | None = None
    for iteration in range(1, max_iterations + 1):
        order = assemble_order(ranked, remaining_ids, desired, brief)
        if len(order) < 3:
            # 候选被砍到不足 3 出, 直接用剩余全部(理论上 20 出不会触发)
            order = [rp.play for rp in ranked if rp.play.id in remaining_ids]
        ev = optimize_middle_order(order, brief, clock, actors)
        last_eval = ev

        if ev.cast_error is None and not ev.schedule.errors():
            return Plan(
                request=request, brief=brief, ranked=ranked,
                order=ev.order, assignments=ev.assignments, schedule=ev.schedule,
                cuts=cuts, start_clock=clock, iterations=iteration,
            )

        # 候选已不足 3 出或当前无戏可排: 停止砍戏, 把最后一次评估(含违规)交回上层
        if not ev.order or len(remaining_ids) <= 1:
            break

        # 不满足: 决定砍哪出
        victim, reason, detail = choose_cut(ev, brief, ranked_map)
        if victim.id not in remaining_ids:
            # 防御: 砍的戏必须在池子里
            victim = ev.order[0]
        remaining_ids.discard(victim.id)
        cuts.append(CutRecord(play_id=victim.id, name=victim.name,
                              reason=reason, detail=detail))
        # 砍中段戏时缩小编排规模; 锚点被砍时规模保底下限 3, 由重选锚点补位
        if desired > 3:
            desired -= 1

    # 理论上不可达: 返回最后一次评估(带违规), 便于上层暴露问题
    assert last_eval is not None and last_eval.schedule is not None
    return Plan(
        request=request, brief=brief, ranked=ranked,
        order=last_eval.order, assignments=last_eval.assignments,
        schedule=last_eval.schedule, cuts=cuts, start_clock=clock,
        iterations=max_iterations,
    )
