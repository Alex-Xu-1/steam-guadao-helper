"""命令行入口：python3 -m guadao <命令>"""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__, ledger, ui, wizard
from .net import FetchError
from .paths import load_config


def cmd_scan(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.max_ratio:
        cfg["max_ratio"] = args.max_ratio
    good = wizard.scan(cfg, limit=args.limit, quiet=args.json)
    if args.json:
        json.dump(good, sys.stdout, ensure_ascii=False, indent=2)
        print()
    else:
        wizard.print_candidates(good, top=args.top)
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    """给定时任务用：扫描一次，最好的比例低于阈值就发系统通知。"""
    cfg = load_config()
    good = wizard.scan(cfg, limit=args.limit, quiet=True)
    if not good:
        return 0
    best = good[0]
    print(f"{ledger.now()}  最低比例 {best['verified_ratio']:.3f}  {best['name_zh']}  样本 {len(good)}")
    if best["verified_ratio"] is not None and best["verified_ratio"] <= args.below:
        ui.notify("挂刀助手：比例到价",
                  f"{best['name_zh']} 比例 {best['verified_ratio']:.3f}，低于你设的 {args.below:.2f}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="guadao",
        description="挂刀助手：半自动地把现金折价换成 Steam 余额。不带参数运行会打开图形界面；下面的子命令是备用的命令行方式。",
    )
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("gui", help="打开图形界面（不带任何参数时的默认行为）")
    sub.add_parser("init", help="首次准备：逐项检查账号设置、填写个人资料链接、设置选饰品条件")

    b = sub.add_parser("batch", help="开始新的一批，或从断点继续当前这批（主命令）")
    b.add_argument("--engine", choices=["default", "hangdao"], default="default",
                   help="选饰品引擎：default=SkinPan+Steam 复核；hangdao=调用开源 steam-hangdao-calc")

    s = sub.add_parser("scan", help="只看行情：列出现在比例好的饰品")
    s.add_argument("--top", type=int, default=15)
    s.add_argument("--limit", type=int, default=25, help="最多复核多少件（每件约 3.5 秒）")
    s.add_argument("--max-ratio", type=float)
    s.add_argument("--json", action="store_true")

    w = sub.add_parser("watch", help="定时任务用：比例低于阈值时发系统通知")
    w.add_argument("--below", type=float, default=0.78)
    w.add_argument("--limit", type=int, default=15)

    sub.add_parser("status", help="查看各批次进度和保护期倒计时")
    sub.add_parser("report", help="累计统计、市场比例记录，并导出 CSV 账本")
    sub.add_parser("export", help="导出 CSV 账本到 data/exports/")
    sub.add_parser("links", help="列出常用链接")

    args = p.parse_args(argv)
    try:
        if args.cmd == "init":
            wizard.run_init()
        elif args.cmd == "batch":
            wizard.run_batch(engine=args.engine)
        elif args.cmd == "scan":
            return cmd_scan(args)
        elif args.cmd == "watch":
            return cmd_watch(args)
        elif args.cmd == "status":
            wizard.show_status()
        elif args.cmd == "report":
            wizard.show_report()
        elif args.cmd == "export":
            con = ledger.connect()
            print(ledger.export_csv(con))
            print(ledger.export_batches_csv(con))
            print(ledger.export_xlsx(con))
        elif args.cmd == "links":
            wizard.show_links()
        elif args.cmd == "gui" or args.cmd is None:
            from .app import main as app_main
            return app_main([])
    except ui.Quit:
        print(ui.dim("\n已退出。"))
    except FetchError as exc:
        ui.warn(str(exc))
        return 2
    except KeyboardInterrupt:
        print(ui.dim("\n已中断，进度已保存。"))
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
