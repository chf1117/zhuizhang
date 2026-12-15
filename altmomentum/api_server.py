"""本机 HTTP：触发下载、看进度、看每只币的 K 线覆盖。没有网页。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from altmomentum.config import AppConfig
from altmomentum.download import download_klines, job_shell, load_eligible
from altmomentum.kline_store import KlineStore
from altmomentum.timeutil import now_shanghai_iso

_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


def _read_json(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    data = json.loads(raw.decode("utf-8") or "{}")
    if not isinstance(data, dict):
        raise ValueError("请求体必须是 JSON 对象")
    return data


def _send(handler: BaseHTTPRequestHandler, status: int, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _select_coins(cfg: AppConfig, body: dict):
    coins, warning = load_eligible(cfg, with_volume=True)
    exchange = str(body.get("exchange") or "").strip().lower()
    if exchange:
        coins = [coin for coin in coins if coin.exchange == exchange]
    symbols = body.get("symbols") or []
    if isinstance(symbols, str):
        symbols = [part.strip() for part in symbols.split(",") if part.strip()]
    if symbols:
        wanted = {item.upper().replace("-", "/") for item in symbols}
        wanted |= {item if "/" in item else f"{item}/USDT" for item in wanted}
        coins = [coin for coin in coins if coin.symbol.upper() in wanted or coin.base.upper() in wanted]
    return coins, warning


def _run_job(cfg: AppConfig, job: dict, coins, days: int, since_ms: int | None) -> None:
    store = KlineStore(cfg.runtime.kline_db_path)
    try:
        job["status"] = "running"
        job["started_at"] = now_shanghai_iso()
        job["total"] = len(coins)
        store.save_job(job)

        def progress(done, total, _coin, stats):
            job["done_count"] = done
            job["total"] = total
            job["failed"] = stats.failed
            job["requests"] = stats.requests
            job["message"] = f"{done}/{total}"
            store.save_job(job)

        stats = download_klines(cfg, store, coins, days=days, since_ms=since_ms, on_progress=progress)
        job["status"] = "done"
        job["finished_at"] = now_shanghai_iso()
        job["failed"] = stats.failed
        job["requests"] = stats.requests
        job["message"] = f"请求 {stats.requests} 次，失败 {stats.failed} 只，写入 {stats.bars} 根，用时 {stats.seconds:.1f}s"
        if stats.warning:
            job["message"] += "；" + stats.warning
        store.save_job(job)
    except Exception as exc:
        job["status"] = "error"
        job["finished_at"] = now_shanghai_iso()
        job["message"] = str(exc)
        store.save_job(job)
    finally:
        store.close()


def make_handler(cfg: AppConfig):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/v1/coverage":
                query = parse_qs(parsed.query)
                store = KlineStore(cfg.runtime.kline_db_path)
                try:
                    rows = store.coverage(
                        (query.get("exchange") or [None])[0],
                        (query.get("symbol") or [None])[0],
                    )
                finally:
                    store.close()
                _send(self, 200, {"symbols": rows, "count": len(rows)})
                return
            if parsed.path.startswith("/v1/downloads/"):
                job_id = parsed.path.rsplit("/", 1)[-1]
                with _LOCK:
                    job = _JOBS.get(job_id)
                if job is None:
                    store = KlineStore(cfg.runtime.kline_db_path)
                    try:
                        job = store.job(job_id)
                    finally:
                        store.close()
                if job is None:
                    _send(self, 404, {"message": "没有这个任务"})
                    return
                _send(self, 200, job)
                return
            _send(self, 404, {"message": "未知路径"})

        def do_POST(self) -> None:
            if urlparse(self.path).path != "/v1/downloads":
                _send(self, 404, {"message": "未知路径"})
                return
            try:
                body = _read_json(self)
                coins, warning = _select_coins(cfg, body)
            except Exception as exc:
                _send(self, 400, {"message": str(exc)})
                return
            days = int(body.get("days") or 7)
            since_ms = body.get("since_ms")
            job = job_shell(
                {
                    "days": days,
                    "exchange": body.get("exchange"),
                    "symbols": body.get("symbols") or [],
                    "coins": len(coins),
                }
            )
            if warning:
                job["message"] = warning
            with _LOCK:
                _JOBS[job["id"]] = job
            threading.Thread(
                target=_run_job,
                args=(cfg, job, coins, days, int(since_ms) if since_ms else None),
                daemon=True,
            ).start()
            _send(self, 202, job)

    return Handler


def serve(cfg: AppConfig) -> None:
    host = cfg.runtime.api_host or "127.0.0.1"
    port = int(cfg.runtime.api_port)
    server = ThreadingHTTPServer((host, port), make_handler(cfg))
    print(json.dumps({"ts": now_shanghai_iso(), "kind": "api", "message": f"监听 http://{host}:{port}"}, ensure_ascii=False), flush=True)
    server.serve_forever()
