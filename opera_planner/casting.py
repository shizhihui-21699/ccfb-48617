"""演员分派(两阶段贪心 + 全局可见的赶场代价)。

第一阶段先派所有“主演角色”(lead), 保证台柱和演出点点名的演员优先拿到
头牌, 而不是在开场戏里被某个小角色占住; 第二阶段再派配角。

派每个角色时综合代价:
  * 行当匹配(硬性资格)、同出不兼角(硬性);
  * 主演角色优先台柱/主演(层级代价);
  * 与该演员“上一次/下一次出场”之间的换装赤字(卸妆+扮装 − 中间戏时长,
    花脸勾脸组合最吃时间), 赤字最终由时间线缓冲补齐, 这里只作软代价;
  * 同一演员在相邻两出都扛重头唱段 → 十万分硬罚(等同禁忌);
  * 戏份均衡、点名演员优先。

编排层随后对顺序做局部搜索, 调度层再独立复核全部硬约束。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .catalog import ACTORS
from .model import (
    Actor,
    Brief,
    MAKEUP_MINUTES,
    REMOVE_MINUTES,
    Play,
    RoleSpec,
    TIER_RANK,
)


class CastingError(Exception):
    """某出戏的某个角色在花名册里找不到可派演员。"""

    def __init__(self, play: Play, role: RoleSpec):
        self.play = play
        self.role = role
        super().__init__(f"《{play.name}》角色 {role.character}({role.hangdang}) 无可用演员")


@dataclass(frozen=True)
class Assignment:
    slot: int
    play_id: str
    play_name: str
    role_key: str
    character: str
    hangdang: str
    makeup: str
    sing: int
    wu: int
    lead: bool
    actor_id: str
    actor_name: str
    actor_tier: str

    @property
    def heavy_lead(self) -> bool:
        return self.lead and self.sing >= 3


def _transition_deficit(
    prev_makeup: str,
    next_makeup: str,
    prev_slot: int,
    next_slot: int,
    order: list[Play],
) -> int:
    """两次出场之间, 自然时间(中间各出时长)不够换装的分钟数。"""
    required = REMOVE_MINUTES[prev_makeup] + MAKEUP_MINUTES[next_makeup]
    natural_window = sum(p.minutes for p in order[prev_slot + 1:next_slot])
    return max(0, required - natural_window)


def _role_sort_key(role: RoleSpec) -> tuple:
    return (not role.lead, -role.sing, -role.wu, role.key)


def cast_program(
    order: list[Play],
    brief: Brief,
    actors: tuple[Actor, ...] | list[Actor] = ACTORS,
) -> list[Assignment]:
    """按顺序为整台戏分派全部角色, 返回扁平的 Assignment 列表。"""
    absent = set(brief.absent_actor_ids)
    available = [a for a in actors if a.id not in absent]
    if not available:
        raise CastingError(order[0], order[0].roles[0])

    assignments: list[Assignment] = []
    used_in_slot: dict[int, set[str]] = defaultdict(set)

    def _actor_assignments(actor_id: str) -> list[Assignment]:
        return [a for a in assignments if a.actor_id == actor_id]

    def _cost(actor: Actor, role: RoleSpec, slot: int) -> int:
        cost = 0
        tier_rank = TIER_RANK[actor.tier]
        cost += tier_rank * (10 if role.lead else 1)
        # 本行当演员(花名册中第一个应工行当即其本行)给专业加成
        if actor.hangdangs and actor.hangdangs[0] == role.hangdang:
            cost -= 3

        mine = _actor_assignments(actor.id)

        # 换装时间压力: 看最近的上一场与最近的下一场
        prior = max((a for a in mine if a.slot < slot),
                    key=lambda a: a.slot, default=None)
        nxt = min((a for a in mine if a.slot > slot),
                  key=lambda a: a.slot, default=None)
        deficit = 0
        if prior is not None:
            deficit += _transition_deficit(
                prior.makeup, role.makeup, prior.slot, slot, order)
        if nxt is not None:
            deficit += _transition_deficit(
                role.makeup, nxt.makeup, slot, nxt.slot, order)
        cost += deficit // 2  # 软代价: 缓冲可补, 不应压过行当/层级匹配

        # 主演连唱两出重头唱段 —— 硬禁忌
        if role.heavy_singing:
            for a in mine:
                if a.slot == slot - 1 and a.heavy_lead:
                    cost += 100_000
                if a.slot == slot + 1 and a.heavy_lead:
                    cost += 100_000

        # 戏份均衡
        cost += len(mine) * 2

        # 演出点点名的演员优先
        if actor.id in brief.featured_actor_ids:
            cost -= 25 if role.lead else 4

        return cost

    def _assign(slot: int, role: RoleSpec) -> Assignment:
        best_actor: Actor | None = None
        best_cost: int | None = None
        for actor in available:  # 花名册顺序即平局裁决顺序, 保证确定性
            if not actor.can_play(role.hangdang):
                continue
            if actor.id in used_in_slot[slot]:
                continue
            cost = _cost(actor, role, slot)
            if best_cost is None or cost < best_cost:
                best_cost = cost
                best_actor = actor
        if best_actor is None or best_cost is None:
            raise CastingError(order[slot], role)

        ass = Assignment(
            slot=slot,
            play_id=order[slot].id,
            play_name=order[slot].name,
            role_key=role.key,
            character=role.character,
            hangdang=role.hangdang,
            makeup=role.makeup,
            sing=role.sing,
            wu=role.wu,
            lead=role.lead,
            actor_id=best_actor.id,
            actor_name=best_actor.name,
            actor_tier=best_actor.tier,
        )
        assignments.append(ass)
        used_in_slot[slot].add(best_actor.id)
        return ass

    # 第一阶段: 全部主演角色(按场次推进, 场内重头/难派角色先派)
    for slot, play in enumerate(order):
        lead_roles = sorted((r for r in play.roles if r.lead), key=_role_sort_key)
        for role in lead_roles:
            _assign(slot, role)

    # 第二阶段: 配角
    for slot, play in enumerate(order):
        support_roles = sorted((r for r in play.roles if not r.lead), key=_role_sort_key)
        for role in support_roles:
            _assign(slot, role)

    return assignments


def assignments_by_slot(assignments: list[Assignment]) -> dict[int, list[Assignment]]:
    grouped: dict[int, list[Assignment]] = {}
    for a in assignments:
        grouped.setdefault(a.slot, []).append(a)
    return grouped
