"""候选戏码挑选 —— 关键词脚本扮演的“模型”。

对二十出戏逐出打分, 分数由两部分组成:
  1. 原话与剧目关键词/人名/唱段名的直接命中(最硬的线索);
  2. 解析出的偏好信号 × 该剧的唱/武/气氛/行当属性。
打分同时保留可读理由, 方便戏单上向演出点交代“为什么挑这出”。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .catalog import ACTOR_BY_ID, PLAYS
from .model import Brief, Play


@dataclass
class RankedPlay:
    play: Play
    score: float
    reasons: list[str] = field(default_factory=list)
    keyword_hits: list[str] = field(default_factory=list)

    @property
    def match_summary(self) -> str:
        return "；".join(self.reasons[:3]) if self.reasons else "综合适配"


def _mood_has(play: Play, *words: str) -> bool:
    return any(w in play.moods for w in words)


def score_play(play: Play, brief: Brief) -> RankedPlay:
    text = brief.text
    score = 5.0  # 基础分, 保证每出戏都有排名
    reasons: list[str] = []
    hits: list[str] = []

    # ---- 1) 关键词直接命中 -------------------------------------------------
    for kw in play.keywords:
        if len(kw) >= 2 and kw in text:
            hits.append(kw)
    # 剧目主名(去掉“·折名”后缀)单独再核一次
    main_name = play.name.split("·")[0]
    if main_name in text and main_name not in hits:
        hits.append(main_name)

    if hits:
        uniq_hits = list(dict.fromkeys(hits))
        score += 16.0 * len(uniq_hits)
        reasons.append("原话命中「" + "、".join(uniq_hits[:5]) + "」")

    # ---- 2) 偏好信号 × 剧目属性 -------------------------------------------
    # 唱功
    if brief.sing > 0:
        affinity = brief.sing / 3.0 * (play.sing_load / 3.0)
        gain = 26.0 * affinity
        score += gain
        if play.sing_load >= 3 and brief.sing >= 1.5:
            reasons.append(f"重头唱功戏(唱段分量{play.sing_load}/3), 合老戏迷口味")
        elif play.sing_load >= 2:
            reasons.append("有分量唱段")

    # 武打
    if brief.wu > 0:
        affinity = brief.wu / 3.0 * (play.wu_load / 3.0)
        score += 26.0 * affinity
        if play.wu_load >= 3 and brief.wu >= 1.5:
            reasons.append(f"重头武戏(武打分量{play.wu_load}/3), 火爆提神")
        elif play.wu_load >= 2:
            reasons.append("含武打场面")

    # 热闹/喜庆
    if brief.lively > 0:
        energy = min(1.0, (play.wu_load + (2 if _mood_has(play, "热闹", "喜庆") else 0)) / 4.0)
        score += 18.0 * (brief.lively / 3.0) * energy
        if _mood_has(play, "热闹", "喜庆"):
            reasons.append("气氛热闹喜庆")

    # 喜剧轻松
    if brief.comedy > 0:
        if _mood_has(play, "喜剧", "轻松") or play.kind == "做功戏" and _mood_has(play, "喜剧"):
            score += 24.0 * (brief.comedy / 3.0)
            reasons.append("轻喜剧/做功小戏, 逗乐")
        elif any(r.hangdang == "丑" for r in play.roles):
            score += 8.0 * (brief.comedy / 3.0)

    # 老少同乐
    if brief.family > 0:
        family_fit = 0.4
        if play.minutes <= 20:
            family_fit += 0.2
        if play.wu_load >= 2 or _mood_has(play, "热闹", "喜剧", "喜庆"):
            family_fit += 0.3
        if play.sing_load >= 3 and play.wu_load == 0:
            family_fit -= 0.15  # 纯长唱段对小孩不友好
        score += 14.0 * (brief.family / 3.0) * max(0.0, family_fit)
        if play.minutes <= 20 and play.wu_load >= 2:
            reasons.append("短而热闹, 老人小孩都坐得住")

    # 悲苦/公案
    if brief.sad > 0:
        if _mood_has(play, "悲苦", "冤情", "公案"):
            score += 24.0 * (brief.sad / 3.0)
            reasons.append("悲苦/公案题材")

    # ---- 3) 行当偏好 -------------------------------------------------------
    matched_hangdangs = []
    for h in brief.want_hangdang:
        if any(r.hangdang == h for r in play.roles):
            score += 9.0
            matched_hangdangs.append(h)
    if matched_hangdangs:
        reasons.append("含想要的行当: " + "/".join(dict.fromkeys(matched_hangdangs)))

    # ---- 3.5) 场合基调: 热闹喜事场多给喜庆热闹戏, 压低太悲的戏 ------------
    if brief.lively >= 1.0 and _mood_has(play, "喜庆", "热闹", "喜剧"):
        score += 5.0 * (brief.lively / 3.0)
    if (brief.lively >= 1.5
            and _mood_has(play, "悲苦", "悲怆", "冤情", "幽怨")
            and not _mood_has(play, "热闹", "喜庆", "喜剧")):
        score -= 8.0
        reasons.append("题材偏悲, 与热闹场合基调略有冲突")

    # ---- 4) 点名演员 ------------------------------------------------------
    for aid in brief.featured_actor_ids:
        actor = ACTOR_BY_ID.get(aid)
        if actor is None:
            continue
        lead_roles = [r for r in play.roles if r.lead and actor.can_play(r.hangdang)]
        any_roles = [r for r in play.roles if actor.can_play(r.hangdang)]
        if lead_roles:
            score += 14.0
            reasons.append(f"点名的{actor.name}可主演{ '、'.join(r.character for r in lead_roles) }")
        elif any_roles:
            score += 5.0
            reasons.append(f"{actor.name}可应工{'、'.join(r.character for r in any_roles[:2])}")

    # ---- 5) 时长适配(时间紧/短预算时偏好短戏) -----------------------------
    if brief.tight_time or brief.budget_minutes <= 120:
        short_bonus = max(0.0, 22 - play.minutes) * 0.9
        score += short_bonus
        if play.minutes <= 18:
            reasons.append(f"仅 {play.minutes} 分钟, 短场子合适")

    if not reasons:
        reasons.append(f"通用候选：{play.kind}，{play.minutes} 分钟，可作搭配")

    return RankedPlay(play=play, score=round(score, 2), reasons=reasons,
                      keyword_hits=list(dict.fromkeys(hits)))


def rank_candidates(brief: Brief, plays: tuple[Play, ...] | list[Play] = PLAYS) -> list[RankedPlay]:
    """返回按匹配分降序的候选戏码(分数相同按剧目 id 保证确定性)。"""
    ranked = [score_play(p, brief) for p in plays]
    ranked.sort(key=lambda rp: (-rp.score, rp.play.id))
    return ranked


def top_candidates(brief: Brief, limit: int = 10) -> list[RankedPlay]:
    return rank_candidates(brief)[:limit]
