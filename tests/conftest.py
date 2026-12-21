from __future__ import annotations

from pathlib import Path

import pytest

from altmomentum.config import load_config

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def strategy():
    return load_config(ROOT / "config" / "default.yaml").strategy


@pytest.fixture
def app_config(tmp_path):
    return load_config(
        ROOT / "config" / "default.yaml",
        [
            f"db_path={tmp_path / 'test.sqlite'}",
            f"log_path={tmp_path / 'test.jsonl'}",
            f"report_dir={tmp_path / 'reports'}",
            f"cache_dir={tmp_path / 'cache'}",
            f"history_dir={tmp_path / 'history'}",
            f"kline_db_path={tmp_path / 'klines.sqlite'}",
        ],
    )
