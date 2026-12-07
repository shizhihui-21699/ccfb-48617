"""核心数据结构与换装时间常量。

行当(hangdang)说明:
  老生 / 小生 / 武生  —— 生行
  青衣 / 花旦 / 武旦 / 老旦 —— 旦行
  净(花脸)           —— 花脸, 需勾脸
  丑                 —— 小花脸/三花脸
  武行               —— 龙套、武将、打斗群角

扮相(makeup)决定一个演员赶场时的换装耗时。花脸勾脸最慢,
因此 `face` 的扮装/卸妆时间显著高于其他行当。
"""

from __future__ import annotations

from dataclasses import dataclass, field

# ---- 扮相类型 -----------------------------------------------------------------

MAKEUP_FACE = "face"      # 花脸勾脸(脸谱勾绘, 最费时)
MAKEUP_HEAVY = "heavy"    # 重头旦角妆(贴片子、大头、点翠头面)
MAKEUP_ARMOR = "armor"    # 扎靠/箭衣武扮(穿戴繁复)
MAKEUP_REGULAR = "regular"  # 普通行当妆
MAKEUP_LIGHT = "light"   # 简妆(丑角脸谱点画、丫鬟等)

MAKEUP_LABEL = {
    MAKEUP_FACE: "勾脸",
    MAKEUP_HEAVY: "重头旦妆",
    MAKEUP_ARMOR: "扎靠武扮",
    MAKEUP_REGULAR: "普通妆",
    MAKEUP_LIGHT: "简妆",
}

# 上场前扮装所需分钟数(勾脸一项单独给足)
MAKEUP_MINUTES: dict[str, int] = {
    MAKEUP_FACE: 25,
    MAKEUP_HEAVY: 18,
    MAKEUP_ARMOR: 14,
    MAKEUP_REGULAR: 10,
    MAKEUP_LIGHT: 6,
}

# 下场后卸妆所需分钟数(花脸卸妆也要洗去油彩)
REMOVE_MINUTES: dict[str, int] = {
    MAKEUP_FACE: 12,
    MAKEUP_HEAVY: 8,
    MAKEUP_ARMOR: 6,
    MAKEUP_REGULAR: 5,
    MAKEUP_LIGHT: 3,
}

# 行当 -> 通常扮相(角色未显式指定时使用)
HANGDANG_DEFAULT_MAKEUP: dict[str, str] = {
    "老生": MAKEUP_REGULAR,
    "小生": MAKEUP_REGULAR,
    "武生": MAKEUP_ARMOR,
    "青衣": MAKEUP_HEAVY,
    "花旦": MAKEUP_HEAVY,
    "武旦": MAKEUP_ARMOR,
    "老旦": MAKEUP_REGULAR,
    "净": MAKEUP_FACE,
    "丑": MAKEUP_LIGHT,
    "武行": MAKEUP_ARMOR,
}

# 演员层级(用于主演角色优先派给台柱/主演)
TIER_RANK = {"台柱": 0, "主演": 1, "配角": 2, "武行": 3}

# 时间轴起点(下乡演出一般晚上七点开锣)
DEFAULT_START_CLOCK = "19:00"

# 一晚上默认留给舞台演出(含换装缓冲)的分钟数
DEFAULT_BUDGET_MINUTES = 150


@dataclass(frozen=True)
class RoleSpec:
    """一出戏里的一个角色/行当需求。"""

    key: str            # 戏内唯一角色键, 如 "zhuge"
    character: str      # 角色名, 如 "诸葛亮"
    hangdang: str       # 所需行当
    makeup: str = MAKEUP_REGULAR
    sing: int = 0       # 唱段分量 0(无唱/念白为主) .. 3(重头大段主唱)
    wu: int = 0         # 武打分量 0..3
    lead: bool = False  # 是否该剧头牌主演角色
    note: str = ""      # 备注(如 "铜镜大段西皮")

    @property
    def heavy_singing(self) -> bool:
        """是否构成“重头唱段”(主演连唱禁忌据此判断)。"""
        return self.lead and self.sing >= 3


@dataclass(frozen=True)
class Play:
    """一折折子戏。"""

    id: str
    name: str                       # 通用名, 不含书名号, 如 "空城计"
    kind: str                       # 唱功戏 / 做功戏 / 武戏 / 文武戏
    minutes: int                    # 典型舞台演出时长(分钟)
    roles: tuple[RoleSpec, ...]
    moods: tuple[str, ...] = ()     # 热闹 / 喜庆 / 悲苦 / 英雄 / 爱情 / 公案 ...
    keywords: tuple[str, ...] = ()  # 关键词脚本可命中的词(别名、人物、腔调和看点)
    opener_fit: int = 1             # 适配开锣戏程度 0..3
    yazhou_fit: int = 1             # 适配压轴程度 0..3
    finale_fit: int = 1             # 适配大轴程度 0..3
    blurb: str = ""

    @property
    def aliases(self) -> tuple[str, ...]:
        return self.keywords

    @property
    def sing_load(self) -> int:
        return max((r.sing for r in self.roles), default=0)

    @property
    def wu_load(self) -> int:
        return max((r.wu for r in self.roles), default=0)

    @property
    def heavy_singing_roles(self) -> tuple[RoleSpec, ...]:
        return tuple(r for r in self.roles if r.heavy_singing)

    def role(self, key: str) -> RoleSpec:
        for r in self.roles:
            if r.key == key:
                return r
        raise KeyError(f"{self.id} 无角色 {key}")


@dataclass(frozen=True)
class Actor:
    """剧团演员。"""

    id: str
    name: str
    tier: str                         # 台柱 / 主演 / 配角 / 武行
    hangdangs: tuple[str, ...]        # 能应工的行当
    note: str = ""

    def can_play(self, hangdang: str) -> bool:
        return hangdang in self.hangdangs


@dataclass
class Brief:
    """关键词脚本对演出点大白话要求的解析结果。"""

    text: str
    sing: float = 0.0          # 想听唱功戏的强度 0..3
    wu: float = 0.0            # 想看武打/热闹的强度 0..3
    lively: float = 0.0        # 气氛热闹/喜庆强度 0..3
    comedy: float = 0.0        # 喜剧/轻松强度 0..3
    family: float = 0.0        # 老少同乐/家庭观众强度 0..3
    sad: float = 0.0           # 悲苦/冤案题材强度 0..3
    budget_minutes: int = DEFAULT_BUDGET_MINUTES
    target_count: int | None = None
    tight_time: bool = False
    start_clock: str | None = None   # 原话里提到的开锣时间, 如 "19:30"
    want_hangdang: list[str] = field(default_factory=list)
    featured_actor_ids: list[str] = field(default_factory=list)
    absent_actor_ids: list[str] = field(default_factory=list)
    hits: list[str] = field(default_factory=list)   # 命中的大白话线索(可解释)

    def signal_lines(self) -> list[str]:
        return [
            f"唱功偏好 {self.sing:.1f}/3",
            f"武打偏好 {self.wu:.1f}/3",
            f"热闹偏好 {self.lively:.1f}/3",
            f"喜剧轻松 {self.comedy:.1f}/3",
            f"老少同乐 {self.family:.1f}/3",
            f"悲苦公案 {self.sad:.1f}/3",
            f"时长预算 {self.budget_minutes} 分钟",
        ] + ([f"希望 {self.target_count} 出"] if self.target_count else [])
