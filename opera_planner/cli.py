"""命令行入口:

  python -m opera_planner plan "老戏迷多, 想听唱功戏, 两个半钟头"
  python -m opera_planner plan "赶集庙会要热闹, 武戏多来" --json
  python -m opera_planner demo            # 跑四个典型下乡需求
  python -m opera_planner catalog         # 查看二十出戏与花名册
"""

from __future__ import annotations

import argparse
import sys

from .catalog import ACTORS, PLAYS
from .model import DEFAULT_START_CLOCK
from .planner import plan_show
from .render import _pad, dump_json, render_plan

DEMO_REQUESTS: tuple[str, ...] = (
    "今晚来的老戏迷多，就爱听唱功戏，有名的唱段多来几段，"
    "演两个半钟头，张铁山张老板今晚也到场。",
    "明天赶集庙会，人特别多，要热闹火爆的，武戏多上点，"
    "翻跟头、开打那种，再掺一个逗乐的小戏，演两个钟头就行。",
    "今天村里办喜事，老人小孩都来了，既要有热闹武打，也要有好听的唱，"
    "别太长，一个半钟头就散。",
    "老戏迷想听花脸和青衣对唱的大戏，演三个钟头；"
    "沈玉娥老板务必上，周云樵要是感冒来不了，就别派他。",
)


def _cmd_plan(args: argparse.Namespace) -> int:
    request = args.request
    plan = plan_show(
        request=request,
        start_clock=args.start,
        budget_override=args.minutes,
    )
    if args.json:
        output = dump_json(plan, candidate_limit=args.top)
    else:
        output = render_plan(plan, top_candidates=args.top)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(output + "\n")
        print(f"已写入 {args.out}")
    else:
        print(output)
    if not plan.ok and not args.json:
        print("\n[警告] 方案仍有未消除的硬冲突, 请检查上方校验区。", file=sys.stderr)
        return 2
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    for i, req in enumerate(DEMO_REQUESTS, 1):
        plan = plan_show(req, start_clock=args.start)
        print("\n" + "#" * 78)
        print(f"# 演示场景 {i}/{len(DEMO_REQUESTS)}")
        print("#" * 78)
        print(render_plan(plan, top_candidates=8))
    return 0


def _cmd_catalog(_args: argparse.Namespace) -> int:
    print(f"剧目库共 {len(PLAYS)} 出折子戏:\n")
    print("  " + _pad("ID", 18) + _pad("剧目", 20) + _pad("类型", 7)
          + _pad("分", 5) + _pad("开锣", 6) + _pad("压轴", 6) + _pad("大轴", 6) + "角色")
    for p in PLAYS:
        roles = "、".join(f"{r.character}({r.hangdang})" for r in p.roles)
        print("  " + _pad(p.id, 18) + _pad(p.name, 20) + _pad(p.kind, 7)
              + _pad(str(p.minutes), 5) + _pad(str(p.opener_fit), 6)
              + _pad(str(p.yazhou_fit), 6) + _pad(str(p.finale_fit), 6) + roles)
    print(f"\n花名册共 {len(ACTORS)} 人:\n")
    for a in ACTORS:
        print(f"  {a.id} {a.name}（{a.tier}）应工: {'/'.join(a.hangdangs)} —— {a.note}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="opera_planner",
        description="县剧团下乡折子戏排戏助手: 大白话提要求 → 关键词选戏 → 排序/派角/换装核算/砍戏",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="根据一句大白话需求排出戏单")
    p_plan.add_argument("request", help="演出点的原话要求")
    p_plan.add_argument("--start", default=DEFAULT_START_CLOCK, help="开锣时间, 默认 19:00")
    p_plan.add_argument("--minutes", type=int, default=None,
                        help="手动覆盖时长预算(分钟), 一般由原话自动解析")
    p_plan.add_argument("--top", type=int, default=10, help="候选排行显示条数")
    p_plan.add_argument("--json", action="store_true", help="输出 JSON")
    p_plan.add_argument("--out", default=None, help="把结果写入文件")
    p_plan.set_defaults(func=_cmd_plan)

    p_demo = sub.add_parser("demo", help="运行内置的四个典型需求场景")
    p_demo.add_argument("--start", default=DEFAULT_START_CLOCK)
    p_demo.set_defaults(func=_cmd_demo)

    p_cat = sub.add_parser("catalog", help="列出二十出戏与花名册")
    p_cat.set_defaults(func=_cmd_catalog)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
