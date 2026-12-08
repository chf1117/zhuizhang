# 山寨币短线突破（纸交易与回测）

后端程序。只做纸面撮合：拉 Binance、Bitget 现货 USDT 的公开行情，按规则模拟成交，不下真单，也不需要 API key。没有网页、没有前端。

日志时间一律是 **Asia/Shanghai**。Ubuntu VPS 的系统时区可以是 Asia/Jakarta，程序不读系统本地时区来记账。

策略以 [docs/strategy_rules.md](docs/strategy_rules.md) 为准。所有可调阈值都在 `config/default.yaml`，默认值与规则文件一致。改数字不用改代码。

## 在 Ubuntu 上安装

在仓库根目录执行。路径都是 Linux 相对路径。

只跑 Docker 时，装 Docker 即可，不必再装 Python：

```bash
sudo apt update
sudo apt install -y ca-certificates docker.io docker-compose-v2
sudo usermod -aG docker "$USER"
```

`usermod` 之后重新登录，`docker` 组才生效。若软件源里没有 `docker-compose-v2`，可以改用发行版提供的 Compose 插件，命令仍然是 `docker compose`。

不用 Docker、直接跑 Python 时（Ubuntu 22.04 / 24.04，需要 Python 3.10 或更新）：

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip ca-certificates
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

纸交易和回测不需要 API key、token 或交易所凭证。不要把密钥写进配置、Docker、日志、样本或仓库。`config/default.yaml` 里没有密钥字段；CoinGecko 与两家交易所都走公开接口。

## 纸交易

在仓库根目录：

```bash
python -m altmomentum paper --config config/default.yaml
```

这是长驻进程。默认各交易所 1000 USDT 纸面权益，合计 2000。成交写进 `logs/altmomentum.jsonl` 和 `data/altmomentum.sqlite`。只跑一轮用来检查公共行情是否通：

```bash
python -m altmomentum paper --config config/default.yaml --once
```

重启进程 **不会** 解除回撤停开仓。要恢复新开仓：

```bash
python -m altmomentum resume --config config/default.yaml
```

正在跑的进程下一轮会读到这个请求。若你希望“重启进程即恢复”，把 `runtime.drawdown_halt_cleared_by_process_start` 改成 `true`。

清空纸面账户并按配置里的初始权益重来：

```bash
python -m altmomentum paper --config config/default.yaml --reset-account
```

Docker Compose（纸交易在后台）：

```bash
docker compose up -d --build
docker compose logs -f paper
```

容器环境变量 `TZ=Asia/Jakarta` 只影响系统时区。日志里的 `ts` 仍然是 `+08:00`。

## 回测

样本不访问交易所：

```bash
python -m altmomentum backtest --config config/default.yaml --fixture tests/fixtures/sample_1h.json
```

或：

```bash
docker compose --profile backtest run --rm backtest
```

标准输出里有 `run_id`、笔数、胜率、最大回撤、期末权益。完整权益曲线在 `reports/<run_id>.json`。

样本里 GOOD 在突破前高后的 6 根 1 小时内跌回前高下方，按突破失败卖出。4 小时状态由 1 小时 K 线拼出来。

用真历史：

```bash
python -m altmomentum fetch-history --config config/default.yaml --since 2025-11-01 --out data/history
python -m altmomentum backtest --config config/default.yaml --history data/history
```

`fetch-history` 先用公开接口做宇宙（市值前 200、合约或 CoinGecko id、排除稳定币/包装/杠杆/股票代币），再拉 1h K 线。

- Binance：`GET https://api.binance.com/api/v3/klines?interval=1h`
- Bitget：`GET https://api.bitget.com/api/v2/spot/market/candles?granularity=1h`

ccxt 调的就是这两个公开端点，不发送 API key。结果缓存在 `--out` 目录：`universe.json` 以及 `<交易所>/<SYMBOL_USDT>.json`。试下载可以加 `--max-assets 5`。

## 改参数并对比

所有策略数字在 `config/default.yaml` 的 `strategy` 段。也可以只覆盖一项：

```bash
python -m altmomentum backtest --config config/default.yaml --fixture tests/fixtures/sample_1h.json --set stop_pct=0.05 --run-name tight
python -m altmomentum backtest --config config/default.yaml --fixture tests/fixtures/sample_1h.json --set stop_pct=0.12 --run-name wide
python -m altmomentum compare --config config/default.yaml
```

一份只改几个字段的配置可以 `extends`：

```bash
python -m altmomentum sweep \
  --fixture tests/fixtures/sample_1h.json \
  --config config/default.yaml \
  --config config/variants/stop_only.yaml \
  --config config/variants/wider_stop.yaml
```

对比表带 `run_id` 和参数哈希。哈希相同就是同一套策略参数。指定几次运行：

```bash
python -m altmomentum compare --config config/default.yaml --run-id <run_id> --run-id <另一个>
```

列表型参数（黑名单）请改 YAML，`--set` 只覆盖字符串、数字和布尔值。

## 交易报告

从 SQLite 里已经记下的成交、权益曲线和纸面账户状态写一份 Markdown，供人工核对。不重新撮合，也不补造成交。省略 `--run-id` 时，优先用纸面账户当前的 run；没有纸面账户就用最近一次运行。

```bash
python -m altmomentum report --config config/default.yaml
python -m altmomentum report --config config/default.yaml --run-id <run_id>
python -m altmomentum report --config config/default.yaml --stdout
```

默认文件是 `reports/<run_id>.md`，`--out` 可以改成别的文件或目录。同一目录仍会更新 `<run_id>.json`。正文时间都是 Asia/Shanghai，形如 `2026-12-08 13:00 +08`，不写裸的 UTC。

报告分三段：运行摘要（起始权益、最新权益、峰值权益、最大回撤、已平仓笔数、胜率、盈利因子、平均盈利与平均亏损、已实现盈亏、出场原因笔数、平均持仓小时、未平仓笔数和未实现盈亏）、已平仓表、未平仓表。未实现盈亏只用纸面账户里记下的最新价；没有最新价就留空为 `N/A`。

## 日志和数据库

每条日志是一行 JSON，`ts` 为上海时间。同时写入 SQLite，便于事后查询。

```bash
sqlite3 data/altmomentum.sqlite "SELECT run_id, mode, config_hash, status FROM runs;"
sqlite3 data/altmomentum.sqlite "SELECT ts, kind, payload_json FROM events WHERE run_id='<run_id>' ORDER BY id;"
sqlite3 data/altmomentum.sqlite "SELECT symbol, exchange, entry_price, exit_price, pnl, exit_reason FROM trades WHERE run_id='<run_id>';"
```

事件种类包括：`universe`、`pool`、`state`、`signal`、`order`、`fill`、`trade_open`、`trade_closed`、`equity`、`error`。`fill` 里有价格、数量、滑点、手续费。卖出的 `slippage_pct` 为 0。

通知钩子在 `altmomentum/notify.py`，当前是空函数。

## 测试

```bash
python -m pytest
```

覆盖 4h 拼接、身份（含 RAIN 简称冲突）、状态机、买入滑点、卖出必成、仓位和回撤停开仓、样本回测，以及交易报告的摘要、时区和 Markdown。

## 规则上的歧义

见 [docs/strategy_rules.md](docs/strategy_rules.md)。当前参数以规则正文为准，例如 `stop_pct` 20%、`max_positions` 3、`position_pct` 约 5%、`risk_pct` 1%、`slippage_pct` 2%（只限制买入）。没有固定止盈。出场是突破失败、固定止损、时间止损、两段移动止盈、跌破。回撤到 15% 后必须 `resume`，重启进程默认不恢复。
