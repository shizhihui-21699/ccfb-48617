"""大白话需求解析 —— 眼下由一个按关键词挑戏的小脚本扮演“模型”。

输入演出点的原话(如“老戏迷多, 想听唱功戏, 赶庙会人多热闹”),
输出结构化的 Brief: 偏好强度、时长预算、想出几出、点名/缺席的演员、
希望的行当, 以及每条判断命中了哪些词(可向演出点解释)。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .catalog import ACTORS
from .model import Actor, Brief

# 中文数字
_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def parse_cn_number(token: str) -> int | None:
    """解析 '12'、'五'、'十五'、'二十'、'二十三'、'五六'(约数取大)。"""
    token = token.strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if "十" in token:
        left, _, right = token.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    vals = [_CN_DIGITS[c] for c in token if c in _CN_DIGITS]
    return max(vals) if vals else None


# 信号词典: (信号字段, 每次命中加权, 关键词...)
# 权重在累计后统一截断到 0..3
SIGNAL_LEXICON: tuple[tuple[str, float, tuple[str, ...]], ...] = (
    ("sing", 1.1, (
        "唱功戏", "唱功", "唱段", "听唱", "想听唱", "唱戏", "唱腔", "唱得好",
        "老戏迷", "戏迷", "名段", "名曲", "经典唱", "唱工", "文戏", "听头儿",
        "韵味", "流派", "嗓子", "唱个够", "过瘾", "西皮", "二黄", "慢板",
        "流水板", "对唱", "名角唱", "听戏", "会听", "懂戏", "好听", "爱听",
        "来段唱", "几段唱", "唱儿",
    )),
    ("wu", 1.1, (
        "武戏", "武打", "打戏", "打斗", "开打", "打仗", "翻跟头", "翻打",
        "跟头", "武功", "功夫", "武术", "耍枪", "刀枪", "棍", "猴戏",
        "大闹", "武生", "长靠", "短打", "惊险", "开打", "动刀枪", "大打",
    )),
    ("lively", 0.9, (
        "热闹", "火爆", "红火", "喜庆", "喜事", "婚庆", "结婚", "娶媳妇",
        "庙会", "赶集", "集市", "赶会", "开张", "开业", "过年", "春节",
        "元宵", "人多", "气氛", "欢快", "热闹点", "聚人", "招待人",
    )),
    ("comedy", 1.1, (
        "喜剧", "搞笑", "逗乐", "逗笑", "笑话", "轻松", "滑稽", "诙谐",
        "丑角", "小丑", "乐子", "开心", "一笑", "打趣",
    )),
    ("family", 0.9, (
        "小孩", "孩子", "娃娃", "儿童", "老人", "老头", "老太太", "大爷",
        "大妈", "全家", "一家老小", "老少", "老百姓", "村民", "乡亲",
        "大人小孩", "带娃", "村里", "全村",
    )),
    ("sad", 1.1, (
        "苦戏", "苦情", "哭戏", "哭", "悲惨", "可怜", "冤案", "冤情",
        "告状", "报仇", "苦命", "受冤", "沉冤",
    )),
)

# 大白话行当词 -> 具体行当(可映射多个)
HANGDANG_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("花脸", ("净",)),
    ("大花脸", ("净",)),
    ("黑头", ("净",)),
    ("铜锤", ("净",)),
    ("黑脸", ("净",)),
    ("净角", ("净",)),
    ("青衣", ("青衣",)),
    ("正旦", ("青衣",)),
    ("花旦", ("花旦",)),
    ("小旦", ("花旦",)),
    ("老旦", ("老旦",)),
    ("老生", ("老生",)),
    ("须生", ("老生",)),
    ("小生", ("小生",)),
    ("武生", ("武生",)),
    ("武旦", ("武旦", "花旦")),
    ("刀马旦", ("武旦", "花旦")),
    ("丑角", ("丑",)),
    ("小花脸", ("丑",)),
    ("三花脸", ("丑",)),
    ("丑戏", ("丑",)),
    ("旦角", ("青衣", "花旦", "武旦", "老旦")),
    ("旦戏", ("青衣", "花旦", "武旦", "老旦")),
    ("生角", ("老生", "小生", "武生")),
    ("生戏", ("老生", "小生", "武生")),
)

TIGHT_WORDS = ("时间紧", "时间不多", "赶时间", "早点结束", "别太长",
               "短一点", "短些", "紧凑", "别拖", "时间有限")

ABSENCE_WORDS = ("来不了", "来不成", "请假", "生病", "病了", "感冒", "发烧",
                 "有事", "不在", "没来", "不能来", "上不了", "赶不回", "缺席",
                 "来不到", "告假", "崴脚", "受伤", "伤了", "扭伤", "别上",
                 "不上了", "演不了", "唱不了", "闹肚子")

_CLOCK_COLON_RE = re.compile(r"(\d{1,2})[:：](\d{2})")
_CLOCK_DIAN_RE = re.compile(r"([\d一二两三四五六七八九十]{1,3})\s*点(半|钟)?")
_EVENING_WORDS = ("晚上", "今晚", "夜里", "傍晚", "晚间", "天黑")
_AFTERNOON_WORDS = ("下午", "午后")


def _extract_start_clock(text: str) -> str | None:
    """从原话抽取开锣时刻, 返回 HH:MM(24 小时制)。"""
    m = _CLOCK_COLON_RE.search(text)
    if m:
        h, minute = int(m.group(1)), int(m.group(2))
        if 0 <= h <= 23 and 0 <= minute <= 59:
            return f"{h:02d}:{minute:02d}"
    m = _CLOCK_DIAN_RE.search(text)
    if m:
        raw_h = m.group(1)
        h = int(raw_h) if raw_h.isdigit() else parse_cn_number(raw_h)
        if h is None:
            return None
        minute = 30 if m.group(2) == "半" else 0
        if any(w in text for w in _EVENING_WORDS) and h < 12:
            h += 12
        elif any(w in text for w in _AFTERNOON_WORDS) and h < 12:
            h += 12
        if 0 <= h <= 23:
            return f"{h:02d}:{minute:02d}"
    return None

# 时长抽取: 数量词(含“两个半”“十五”“两三”) + 单位
_DURATION_RE = re.compile(
    r"(?P<q>一个半|两个半|三个半|四个半|五个半|六个半|七个半|八个半|九个半|十个半"
    r"|半个|半"
    r"|\d+(?:\.\d+)?"
    r"|[一二两三四五六七八九十]+)"
    r"\s*(?:个)?\s*"
    r"(?P<unit>钟头|小时|分钟|分)"
)
_COUNT_RE = re.compile(r"([\d一二两三四五六七八九十]+)\s*出(?!血)")


def _quantifier_value(q: str) -> float:
    """把数量词片段换算成数值(按单位再解释为小时或分钟)。"""
    if q in ("半个", "半"):
        return 0.5
    if q.endswith("个半"):  # 两个半 / 三个半 ...
        n = parse_cn_number(q[:-2])
        return float(n) + 0.5 if n is not None else 1.5
    if q.replace(".", "").isdigit():
        return float(q)
    n = parse_cn_number(q)
    return float(n) if n is not None else 1.0


def _minutes_floor(x: float) -> int:
    return int(x + 0.5)


def _extract_duration(text: str) -> tuple[int | None, list[str]]:
    """返回(预算分钟, 命中说明)。多个时长取最大值, 避免把节目排超时。"""
    values: list[int] = []
    notes: list[str] = []
    for m in _DURATION_RE.finditer(text):
        q, unit = m.group("q"), m.group("unit")
        value = _quantifier_value(q)
        if unit in ("钟头", "小时"):
            minutes = _minutes_floor(value * 60)
            notes.append(f"时长「{m.group(0)}」≈ {minutes} 分钟")
        else:  # 分钟 / 分
            minutes = _minutes_floor(value)
            notes.append(f"时长「{m.group(0)}」= {minutes} 分钟")
        if minutes > 0:
            values.append(minutes)
    if not values:
        return None, notes
    return max(values), notes


def _extract_count(text: str) -> tuple[int | None, str | None]:
    verbs = ("点", "来", "唱", "演", "听", "看")
    for m in _COUNT_RE.finditer(text):
        raw = m.group(1)
        n = int(raw) if raw.isdigit() else parse_cn_number(raw)
        if n is None:
            continue
        after = text[m.end():m.end() + 1]
        before = text[max(0, m.start() - 1):m.start()]
        # “点一出《空城计》”: 数量词后紧跟书名号 → 点名具体戏, 不是整场出数
        if after == "《":
            continue
        # “来一出空城计”这类无书名号的点戏: 仅当数量是“一”、前有表演动词、
        # 后面紧跟戏名(非标点/空白)时, 才按点名处理
        if raw in ("一", "1") and before in verbs and after and after not in "，。、；;！!？? \n":
            continue
        # “出”前面的数字若大得离谱(如“十出戏”其实合理), 上限交给编排层裁剪
        return max(1, n), f"点名要 {n} 出"
    return None, None


def _find_actor_mentions(text: str, actors: tuple[Actor, ...]) -> tuple[list[str], list[str], list[str]]:
    """识别点名演员与缺席演员。

    返回 (featured_ids, absent_ids, notes)。支持全名与“姓+老板”。
    """
    featured: list[str] = []
    absent: list[str] = []
    notes: list[str] = []

    surname_index: dict[str, Actor] = {}
    for a in actors:
        surname_index.setdefault(a.name[0], a)

    # 把原话按标点切成小句, 缺席词与演员同句才算缺席
    clauses = re.split(r"[，。、；;！!？?\n\r\t ]+", text)

    def reference_actor(segment: str) -> Actor | None:
        for a in actors:
            if a.name in segment:
                return a
        m = re.search(r"([一-鿿])\s*老板", segment)
        if m and m.group(1) in surname_index:
            return surname_index[m.group(1)]
        return None

    for clause in clauses:
        if not clause:
            continue
        actor = reference_actor(clause)
        if actor is None:
            continue
        if any(w in clause for w in ABSENCE_WORDS):
            if actor.id not in absent:
                absent.append(actor.id)
                notes.append(f"「{clause}」→ {actor.name} 今晚缺席")
        else:
            if actor.id not in featured:
                featured.append(actor.id)
                notes.append(f"点名演员: {actor.name}({actor.tier}/{ '/'.join(actor.hangdangs)})")

    # 全文里出现的演员名也算点名(即使所在小句没有明确要求)
    for a in actors:
        if a.name in text and a.id not in featured and a.id not in absent:
            featured.append(a.id)
            notes.append(f"提到演员: {a.name}")
    return featured, absent, notes


def parse_request(text: str, actors: tuple[Actor, ...] = ACTORS) -> Brief:
    """把一段大白话演出要求解析成 Brief。"""
    brief = Brief(text=text.strip())
    raw_hits: list[str] = []

    # 1) 信号词加权
    for field, weight, words in SIGNAL_LEXICON:
        total = 0.0
        matched: list[str] = []
        for w in words:
            if w in text:
                total += weight
                matched.append(w)
        if matched:
            setattr(brief, field, min(3.0, total))
            raw_hits.append(f"{'/'.join(matched[:6])} → {field}={brief.__dict__[field]:.1f}")

    # 2) 行当词
    for word, hangdangs in HANGDANG_WORDS:
        if word in text:
            for h in hangdangs:
                if h not in brief.want_hangdang:
                    brief.want_hangdang.append(h)
            raw_hits.append(f"「{word}」→ 行当 {'/'.join(hangdangs)}")

    # 3) 时长与出数
    budget, dur_notes = _extract_duration(text)
    brief.hits.extend(dur_notes)
    if budget is not None:
        brief.budget_minutes = budget

    count, count_note = _extract_count(text)
    if count is not None:
        brief.target_count = count
        if count_note:
            brief.hits.append(count_note)

    # 4) 时间紧
    if any(w in text for w in TIGHT_WORDS):
        brief.tight_time = True
        brief.hits.append("提到时间紧/要短: 优先短戏")
        if budget is None:
            brief.budget_minutes = 120

    # 4.5) 原话里的开锣时刻
    clock = _extract_start_clock(text)
    if clock:
        brief.start_clock = clock
        brief.hits.append(f"开锣时间 {clock}")

    # 5) 演员点名/缺席
    featured, absent, actor_notes = _find_actor_mentions(text, actors)
    brief.featured_actor_ids = featured
    brief.absent_actor_ids = absent
    brief.hits.extend(actor_notes)

    brief.hits = raw_hits + brief.hits
    return brief


def summarize_brief(brief: Brief) -> str:
    """一行话概括解析结果(供 CLI/戏单使用)。"""
    parts = [f"时长预算 {brief.budget_minutes} 分钟"]
    if brief.target_count:
        parts.append(f"想要 {brief.target_count} 出")
    prefs = []
    for label, val in (("唱功", brief.sing), ("武打", brief.wu), ("热闹", brief.lively),
                       ("喜剧", brief.comedy), ("老少同乐", brief.family), ("悲苦公案", brief.sad)):
        if val > 0:
            prefs.append(f"{label}({val:.1f})")
    if prefs:
        parts.append("偏好: " + "、".join(prefs))
    if brief.want_hangdang:
        parts.append("行当: " + "/".join(brief.want_hangdang))
    if brief.featured_actor_ids:
        parts.append("点名演员 " + ",".join(brief.featured_actor_ids))
    if brief.absent_actor_ids:
        parts.append("缺席演员 " + ",".join(brief.absent_actor_ids))
    return "；".join(parts)
