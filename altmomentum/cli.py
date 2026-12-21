"""Command line: collect, analyze, paper, backtest, fetch-history, fetch-futures."""

from __future__ import annotations

import argparse
import json
import sys
import time

from altmomentum.analyze import format_analysis, run_analysis
from altmomentum.api_server import serve
from altmomentum.backtest import run_backtest
from altmomentum.collector import run_collect
from altmomentum.config import load_config
from altmomentum.dataset import load_fixture, load_history_dir, load_kline_store
from altmomentum.db import Database
from altmomentum.download import download_klines, load_eligible
from altmomentum.history import export_store_json
from altmomentum.kline_store import KlineStore
from altmomentum.paper import request_resume, run_paper
from altmomentum.strategies import list_strategies
from altmomentum.report import (
    build_report,
    compare_runs,
    format_report,
    render_run_markdown,
    select_run_id,
    write_markdown_file,
    write_report,
)
from altmomentum.timeutil import parse_time


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="altmomentum", description="独立采集行情，并按策略分析或可选纸面交易")
    sub = parser.add_subparsers(dest="command", required=True)

    collect = sub.add_parser("collect", help="独立采集现货 1h K 线和永续合约数据。不跑策略")
    _add_config_args(collect)
    collect.add_argument("--loop", action="store_true", help="一直运行。启动时先立刻采一轮，之后每小时第 5 分钟再采")
    collect.add_argument("--days", type=int, default=7, help="现货向前补多少天，默认 7")
    collect.add_argument("--exchange", default="", help="只拉 binance 或 bitget")
    collect.add_argument("--symbol", action="append", default=[], help="只拉这些币，例如 BTC/USDT。可重复")
    collect.add_argument("--max-assets", type=int, default=0, help="只处理前 N 个资产，0 表示全部")
    collect.add_argument("--spot-only", action="store_true", help="只采现货")
    collect.add_argument("--futures-only", action="store_true", help="只采合约")
    collect.add_argument("--since", default="", help="合约回补起点，YYYY-MM-DD 或 ISO-8601")
    collect.add_argument("--backfill", action="store_true", help="合约忽略已有进度，把接口允许的区间重拉一遍")

    analyze = sub.add_parser("analyze", help="用本地已采集数据做策略分析。不下载，不记纸面仓")
    _add_config_args(analyze)
    analyze.add_argument("--strategy", required=True, help="v1.1 或 high-short")
    analyze.add_argument("--store", action="store_true", help="读本地 K 线库。目前分析只支持这一来源")

    listed = sub.add_parser("strategies", help="列出已登记的策略")

    paper = sub.add_parser("paper", help="可选纸面交易。默认关闭，必须加 --paper 才会记账")
    _add_config_args(paper)
    paper.add_argument("--paper", action="store_true", help="显式打开纸面持仓。不加则直接退出")
    paper.add_argument("--once", action="store_true", help="只跑一轮循环，用于试运行")
    paper.add_argument("--reset-account", action="store_true", help="丢弃已保存的纸面账户，从配置里的初始权益重开")
    paper.add_argument("--run-name", default="paper")
    paper.add_argument("--strategy", default="v1.1", help="目前纸面只支持 v1.1")

    backtest = sub.add_parser("backtest", help="用 1h K 线重放策略")
    _add_config_args(backtest)
    source = backtest.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", help="离线样本 JSON，不访问交易所")
    source.add_argument("--history", help="fetch-history 写出的目录")
    source.add_argument("--store", action="store_true", help="用本地 1h K 线库")
    backtest.add_argument("--run-name", default="")

    fetch = sub.add_parser("fetch-history", help="把 1h K 线补进本地库，只拉缺口")
    _add_config_args(fetch)
    fetch.add_argument("--days", type=int, default=7, help="向前补多少天，默认 7")
    fetch.add_argument("--since", default="", help="开始时间，YYYY-MM-DD 或 ISO-8601。给了就不用 --days")
    fetch.add_argument("--exchange", default="", help="只拉 binance 或 bitget")
    fetch.add_argument("--symbol", action="append", default=[], help="只拉这些币，例如 BTC/USDT。可重复")
    fetch.add_argument("--out", default="", help="同时把 K 线写成 JSON 目录。不写则只进 SQLite")
    fetch.add_argument("--max-assets", type=int, default=0, help="只下载前 N 个资产，0 表示全部")

    futures = sub.add_parser("fetch-futures", help="只把永续合约数据补进 K 线库。完整采集请用 collect")
    _add_config_args(futures)
    futures.add_argument("--exchange", default="", help="只拉 binance 或 bitget")
    futures.add_argument("--symbol", action="append", default=[], help="只拉这些现货代码，例如 PEPE/USDT。可重复")
    futures.add_argument("--max-assets", type=int, default=0, help="只处理前 N 个现货，0 表示全部")
    futures.add_argument("--since", default="", help="回补起点，YYYY-MM-DD 或 ISO-8601。不填则按各接口还能给出的历史")
    futures.add_argument("--backfill", action="store_true", help="忽略已有进度，把接口允许的区间重拉一遍")
    futures.add_argument("--loop", action="store_true", help="一直运行，每小时第 5 分钟再拉一轮。启动时先立刻拉一轮")

    export = sub.add_parser("futures-export", help="按小时导出某个现货的成交额、持仓量和其余合约原始值")
    _add_config_args(export)
    export.add_argument("--symbol", required=True, help="现货代码，例如 PEPE/USDT")
    export.add_argument("--exchange", default="", help="库里同一只币有两家时要写明 binance 或 bitget")
    export.add_argument("--since", default="", help="起点。不填则从 7 天前。日期按 UTC 零点")
    export.add_argument("--until", default="", help="终点，含这一小时。不填则不设上界")
    export.add_argument("--out", default="", help="写出的文件。不填则打到标准输出")
    export.add_argument("--format", choices=("csv", "json"), default="csv")

    serve_parser = sub.add_parser("serve", help="本机 HTTP：触发下载、查进度、看 K 线覆盖")
    _add_config_args(serve_parser)

    compare = sub.add_parser("compare", help="对比回测 run_id")
    _add_config_args(compare)
    compare.add_argument("--run-id", action="append", default=[], help="可重复。省略则对比库里全部回测")
    compare.add_argument("--mode", default="backtest")

    report = sub.add_parser("report", help="读取 SQLite，写成 Markdown 交易报告")
    _add_config_args(report)
    report.add_argument("--run-id", default="", help="省略则优先用纸面账户当前 run，否则用最近一次运行")
    report.add_argument("--out", default="", help="Markdown 文件或目录，默认写到 report_dir/<run_id>.md")
    report.add_argument("--stdout", action="store_true", help="同时把 Markdown 打到标准输出")

    resume = sub.add_parser("resume", help="人工解除 max_drawdown 停开仓")
    _add_config_args(resume)

    sweep = sub.add_parser("sweep", help="用多份配置各跑一遍回测并对比")
    sweep.add_argument("--config", action="append", required=True)
    sweep.add_argument("--set", action="append", default=[])
    source = sweep.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture")
    source.add_argument("--history")

    args = parser.parse_args(argv)
    try:
        if args.command == "sweep":
            return _sweep(args)
        if args.command == "strategies":
            print(json.dumps(list_strategies(), ensure_ascii=False, indent=2))
            return 0
        cfg = load_config(args.config, args.set)
        if args.command == "collect":
            if args.spot_only and args.futures_only:
                raise ValueError("--spot-only 和 --futures-only 不能一起用")
            since_ms = parse_time(args.since) if args.since else None
            return run_collect(
                cfg,
                loop=args.loop,
                days=args.days,
                exchange=args.exchange,
                symbols=args.symbol,
                max_assets=args.max_assets,
                spot=not args.futures_only,
                futures=not args.spot_only,
                backfill=args.backfill,
                since_ms=since_ms,
            )
        if args.command == "analyze":
            report = run_analysis(cfg, args.strategy)
            print(format_analysis(report))
            return 0
        if args.command == "paper":
            if args.strategy not in {"v1.1", "v11"}:
                raise ValueError("纸面交易目前只支持 v1.1")
            return run_paper(
                cfg,
                once=args.once,
                reset_account=args.reset_account,
                name=args.run_name,
                paper_enabled=args.paper,
            )
        if args.command == "backtest":
            return _backtest(cfg, args)
        if args.command == "fetch-history":
            return _fetch(cfg, args)
        if args.command == "fetch-futures":
            return _fetch_futures(cfg, args)
        if args.command == "futures-export":
            return _export_futures(cfg, args)
        if args.command == "serve":
            serve(cfg)
            return 0
        if args.command == "compare":
            db = Database(cfg.runtime.db_path)
            try:
                print(compare_runs(db, args.run_id or None, mode=args.mode))
            finally:
                db.close()
            return 0
        if args.command == "report":
            db = Database(cfg.runtime.db_path)
            try:
                run_id = select_run_id(db, args.run_id or None)
                payload = build_report(db, run_id)
                markdown = render_run_markdown(db, run_id)
            finally:
                db.close()
            json_path = write_report(payload, cfg.runtime.report_dir)
            md_path = write_markdown_file(markdown, args.out or cfg.runtime.report_dir, run_id)
            print(f"报告文件: {md_path}")
            print(f"JSON: {json_path}")
            if args.stdout:
                print(markdown)
            return 0
        if args.command == "resume":
            control = request_resume(cfg)
            print(
                "已写入人工恢复请求 "
                f"epoch={control['epoch']} reset_peak={control['reset_peak']}。"
                "正在运行的纸交易下一轮会解除停开仓；若进程没在跑，下次启动时解除。"
                "进程重启本身不会解除，除非把 drawdown_halt_cleared_by_process_start 设为 true。"
            )
            return 0
    except Exception as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    return 1


def _add_config_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument(
        "--set",
        action="append",
        default=[],
        help="覆盖配置，例如 --set stop_pct=0.2 。可重复。不用改代码。",
    )


def _backtest(cfg, args) -> int:
    hours = (cfg.strategy.tf_exec_hours, cfg.strategy.tf_regime_hours)
    if args.fixture:
        series = load_fixture(args.fixture, *hours)
    elif args.store:
        series = load_kline_store(cfg.runtime.kline_db_path, *hours)
    else:
        series = load_history_dir(args.history, *hours)
    report = run_backtest(cfg, series, name=args.run_name)
    print(format_report(report))
    print(f"报告文件: {report['report_path']}")
    return 0


def _fetch(cfg, args) -> int:
    coins, warning = load_eligible(cfg, with_volume=True)
    if args.exchange:
        coins = [coin for coin in coins if coin.exchange == args.exchange.lower()]
    if args.symbol:
        wanted = set()
        for item in args.symbol:
            text = item.upper().replace("-", "/")
            wanted.add(text if "/" in text else f"{text}/USDT")
            wanted.add(text.split("/")[0])
        coins = [coin for coin in coins if coin.symbol.upper() in wanted or coin.base.upper() in wanted]
    if args.max_assets > 0:
        coins = coins[: args.max_assets]
    since_ms = parse_time(args.since) if args.since else None
    store = KlineStore(cfg.runtime.kline_db_path)
    try:
        stats = download_klines(cfg, store, coins, days=args.days, since_ms=since_ms)
        if args.out:
            export_store_json(store, args.out, coins)
    finally:
        store.close()
    print(
        json.dumps(
            {
                "coins": stats.coins,
                "requests": stats.requests,
                "failed": stats.failed,
                "bars": stats.bars,
                "seconds": round(stats.seconds, 3),
                "failures": stats.failures,
                "warning": warning or stats.warning,
                "db": cfg.runtime.kline_db_path,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 1 if stats.failed and stats.bars == 0 else 0


def _fetch_futures(cfg, args) -> int:
    from altmomentum.futures_collect import collect_futures
    from altmomentum.futures_market import delay_until_next_run
    from altmomentum.futures_store import FuturesStore

    since_ms = parse_time(args.since) if args.since else None
    store = FuturesStore(cfg.runtime.kline_db_path)
    first = True
    try:
        while True:
            try:
                stats = collect_futures(
                    cfg,
                    store,
                    exchange=args.exchange,
                    symbols=args.symbol,
                    max_assets=args.max_assets,
                    backfill=bool(args.backfill and first),
                    since_ms=since_ms,
                )
            except KeyboardInterrupt:
                print("已停止合约采集")
                return 0
            print(
                json.dumps(
                    {
                        "coins": stats.coins,
                        "mapped": stats.mapped,
                        "no_perpetual": stats.no_perpetual,
                        "requests": stats.requests,
                        "failed": stats.failed,
                        "perp_bars": stats.perp_bars,
                        "metrics": stats.metrics,
                        "seconds": round(stats.seconds, 3),
                        "failures": stats.failures,
                        "warning": stats.warning,
                        "db": cfg.runtime.kline_db_path,
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            if not args.loop:
                return 1 if stats.failed and stats.perp_bars == 0 and stats.metrics == 0 else 0
            first = False
            try:
                time.sleep(delay_until_next_run(int(time.time() * 1000)))
            except KeyboardInterrupt:
                print("已停止合约采集")
                return 0
    finally:
        store.close()


def _export_futures(cfg, args) -> int:
    from altmomentum.futures_collect import normalize_symbol
    from altmomentum.futures_store import FuturesStore, write_aligned
    from altmomentum.timeutil import HOUR_MS

    symbol = normalize_symbol(args.symbol)
    store = FuturesStore(cfg.runtime.kline_db_path)
    try:
        found = store.exchanges_for_symbol(symbol)
        if not found:
            print(f"错误: 库里没有 {symbol}。先运行 collect 或 fetch-futures。", file=sys.stderr)
            return 1
        if args.exchange:
            exchange = args.exchange.lower()
            if exchange not in found:
                print(f"错误: {symbol} 在 {exchange} 没有记录。已有: {', '.join(found)}。", file=sys.stderr)
                return 1
        elif len(found) == 1:
            exchange = found[0]
        else:
            print(f"错误: {symbol} 在 {', '.join(found)} 都有记录，请加 --exchange。", file=sys.stderr)
            return 1
        since_ms = parse_time(args.since) if args.since else int(time.time() * 1000) - 7 * 24 * HOUR_MS
        until_ms = parse_time(args.until) if args.until else None
        rows = store.aligned(exchange, symbol, since_ms=since_ms, until_ms=until_ms)
    finally:
        store.close()
    text = write_aligned(rows, args.out or None, args.format)
    if args.out:
        print(f"写出 {len(rows)} 行: {text}")
    else:
        sys.stdout.write(text)
    if not rows:
        print(f"{exchange} {symbol} 在这个区间没有数据。", file=sys.stderr)
    return 0


def _sweep(args) -> int:
    """Run several configs against the same data and print one comparison table."""
    from altmomentum.report import compare_runs

    run_ids = []
    db_path = None
    for config_path in args.config:
        cfg = load_config(config_path, args.set)
        db_path = cfg.runtime.db_path
        if args.fixture:
            series = load_fixture(args.fixture, cfg.strategy.tf_exec_hours, cfg.strategy.tf_regime_hours)
        else:
            series = load_history_dir(args.history, cfg.strategy.tf_exec_hours, cfg.strategy.tf_regime_hours)
        report = run_backtest(cfg, series, name=config_path)
        run_ids.append(report["run_id"])
        print(format_report(report))
        print(f"报告文件: {report['report_path']}")
        print("---")
    db = Database(db_path)
    try:
        print(compare_runs(db, run_ids, mode="backtest"))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
