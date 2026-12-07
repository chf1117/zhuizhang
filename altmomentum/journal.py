"""JSONL journal. Every line is one event and uses an Asia/Shanghai timestamp."""

from __future__ import annotations

import json
from pathlib import Path

from altmomentum.timeutil import now_shanghai_iso, to_shanghai_iso


class Journal:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, run_id: str, kind: str, payload: dict) -> dict:
        if "decision_ts" in payload and not isinstance(payload["decision_ts"], str):
            ts = to_shanghai_iso(int(payload["decision_ts"]))
        elif isinstance(payload.get("ts"), str):
            ts = payload["ts"]
        else:
            ts = now_shanghai_iso()
        record = {"ts": ts, "run_id": run_id, "kind": kind, **payload, "logged_at": now_shanghai_iso()}
        line = json.dumps(record, ensure_ascii=False)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        print(line, flush=True)
        return record
