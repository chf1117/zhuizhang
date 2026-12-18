# 山寨币短线追涨 v1.1（纸交易与回测）

后端程序。只做纸面撮合：拉 Binance、Bitget 现货 USDT 的公开行情，按 v1.1 模拟成交，不下真单，也不需要 API key。没有网页、没有前端。

日志时间一律是 **Asia/Shanghai**。Ubuntu VPS 的系统时区可以是 Asia/Jakarta，程序不读系统本地时区来记账。

当前策略以 [docs/strategy_rules.md](docs/strategy_rules.md) 为准。可调阈值在 `config/default.yaml`（`strategy_id: v1.1`）。

2026-12-07 的旧突破策略还在仓库里，纸交易不再跑它：

- 代码：`altmomentum/legacy_breakout.py`
- 规则：[docs/legacy_breakout_rules.md](docs/legacy_breakout_rules.md)
- 参数：`config/legacy/breakout.yaml`
- 只改旧参数的对照配置：`config/variants/stop_only.yaml`、`config/variants/wider_stop.yaml`（都 `extends` 上面那份旧配置）

## v1.1 在做什么

全部判断用 **1 小时收盘**。

- **买**：全市场合格的现货 USDT 每小时都扫，不看涨幅榜。盘整最短 12 根、最长回看 7 天；横盘振幅不超过 8%，微涨振幅不超过 20%。取最早一次放量（成交额至少是盘整段均量的 2 倍）。放量根或其后 12 根内收盘突破盘整最高收盘就买。离起点超过 +25%、买入根涨幅 ≥ 15%、放量后先跌 8%、先大跌再拉起、退市或停牌、币安 Monitoring、Bitget 小写开头的股票代币，不买。
- **卖**：收盘跌破买入价 12% 止损。最高浮盈到过 +20% 后，止损改到买入价。第一次到 +40% 卖一半。其余仓位从买入以来最高收盘回撤 20% 卖出；最高浮盈到过 +50% 后，回撤改成 15%。买入满 120 小时，剩下的按那根收盘全部卖掉。同一根里止损优先。卖完不买回。
- **仓位**：该交易所纸面权益的 5% 一笔，最多同时 5 只。

成交价就是信号那根的收盘。默认买入滑点是 0。`taker_fee_pct`（0.1%）只记账。

## 在 Ubuntu 上安装

在仓库根目录执行。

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

## 在云服务器上部署并启动

这台服务器没有 Docker。在仓库根目录用已经装好的 `.venv`，自己执行下面的命令。合并进 `main` 之后，把 `git checkout` 换成 `git checkout main && git pull origin main`。

```bash
git fetch origin
git checkout cursor/v11-paper-strategy-7a8b
git pull origin cursor/v11-paper-strategy-7a8b
. .venv/bin/activate
python -m pip install -e .
mkdir -p logs data
```

先把合格币最近 7 天的 1 小时 K 线补进本地库。只拉库里缺的部分，中断后重跑会接着补。纸交易每小时只再拉每只币最近 3 根，所以这一步要先做，否则盘整长度不够，不会开仓。

```bash
python -m altmomentum fetch-history --config config/default.yaml --days 7
```

只补一只或一家交易所：

```bash
python -m altmomentum fetch-history --config config/default.yaml --days 7 --exchange binance --symbol BTC/USDT
```

纸交易（长驻，上海时间记账，不下真单）：

```bash
nohup python -m altmomentum paper --config config/default.yaml >> logs/paper.out 2>&1 &
```

本机下载接口，默认只听 `127.0.0.1:8765`：

```bash
nohup python -m altmomentum serve --config config/default.yaml >> logs/api.out 2>&1 &
```

```bash
curl -s http://127.0.0.1:8765/v1/coverage
curl -s -X POST http://127.0.0.1:8765/v1/downloads \
  -H 'Content-Type: application/json' \
  -d '{"days":7}'
curl -s http://127.0.0.1:8765/v1/downloads/<任务id>
```

POST 的 JSON 还可以加 `"exchange":"binance"` 和 `"symbols":["BTC/USDT"]`。`GET /v1/coverage` 列出每只币的第一根、最后一根和根数。

停掉进程用 `kill` 对应的 pid。不要用 `docker compose`，这台机器上没有 Docker 守护进程。仓库里的 `docker-compose.yml` 只留给以后有 Docker 的环境。

只跑一轮，检查公共行情是否通（会写下面的状态文件，但进程马上退出）：

```bash
python -m altmomentum paper --config config/default.yaml --once
```

停下 Docker 里的纸交易：

```bash
docker compose stop paper
```

重启进程 **不会** 解除回撤停开仓，也 **不会** 清掉「卖出后不买回」。要恢复新开仓：

```bash
python -m altmomentum resume --config config/default.yaml
```

正在跑的进程下一轮会读到这个请求。若你希望「重启进程即恢复回撤刹车」，把 `runtime.drawdown_halt_cleared_by_process_start` 改成 `true`。这不会清空已平仓名单。

清空纸面账户并按配置里的初始权益重来（同时丢掉不买回名单）：

```bash
python -m altmomentum paper --config config/default.yaml --reset-account
```

## 状态和日志文件

这些路径都在 `config/default.yaml` 的 `runtime` 段，相对仓库根目录。Docker 把 `./data`、`./logs`、`./reports` 挂进容器，所以宿主机上就是这些文件。

| 路径 | 内容 |
|---|---|
| `logs/altmomentum.jsonl` | 每一行一个 JSON 事件。`ts` 是上海时间。每小时有一条 `cycle`：扫了多少只、请求多少次、失败多少、用了多少秒。 |
| `logs/paper.out`、`logs/api.out` | `nohup` 的标准输出，不是策略账本。 |
| `data/altmomentum.sqlite` | 运行、事件、成交、权益曲线，以及纸面账户（含持仓和 `closed_asset_ids`）。 |
| `data/klines.sqlite` | 1 小时现货 K 线，外加合约采集写入的 `contract_map`、`perp_bars`、`futures_metrics`。见 [docs/futures_data.md](docs/futures_data.md)。 |
| `data/cache/universe.json` | 旧的 CoinGecko 缓存。v1.1 选币不再读它。 |
| `reports/<run_id>.md` 和 `reports/<run_id>.json` | `report` 或回测写出的摘要。 |

分批卖出写事件 `trade_partial`（原因 `分批+40%`）。整笔结束写 `trade_closed`，`pnl_pct` 是含分批的加权收益，`qty` 是原始数量，`exit_reason` 是剩余仓位的最终原因。卖完之后该 `asset_id` 记在纸面账户的 `closed_asset_ids`，同一账户不再买回。

```bash
sqlite3 data/altmomentum.sqlite "SELECT run_id, mode, config_hash, status FROM runs;"
sqlite3 data/altmomentum.sqlite "SELECT ts, kind, payload_json FROM events WHERE run_id='<run_id>' ORDER BY id;"
sqlite3 data/altmomentum.sqlite "SELECT symbol, exchange, entry_price, exit_price, pnl, exit_reason FROM trades WHERE run_id='<run_id>';"
```

事件种类包括：`universe`、`signal`、`order`、`fill`、`trade_open`、`trade_partial`、`trade_closed`、`equity`、`error`。`fill` 里有价格、数量、滑点、手续费。卖出的 `slippage_pct` 为 0。

从 SQLite 写一份 Markdown，不重新撮合：

```bash
python -m altmomentum report --config config/default.yaml
python -m altmomentum report --config config/default.yaml --run-id <run_id>
python -m altmomentum report --config config/default.yaml --stdout
```

默认文件是 `reports/<run_id>.md`。正文时间都是 Asia/Shanghai，形如 `2026-12-08 13:00 +08`。

通知钩子在 `altmomentum/notify.py`，当前是空函数。

## 合约数据

现货 K 线旁边记永续合约的成交额、持仓量、基差或溢价、资金费率、多空比。和模拟盘是两个进程，买卖规则不动。表结构、单位、能回补多久，写在 [docs/futures_data.md](docs/futures_data.md)。

第一次会把接口还留着的历史补进 `data/klines.sqlite`。之后每小时只补新的。

```bash
python -m altmomentum fetch-futures --config config/default.yaml
nohup python -m altmomentum fetch-futures --config config/default.yaml --loop >> logs/futures.out 2>&1 &
python -m altmomentum futures-export --config config/default.yaml --symbol PEPE/USDT --since 2026-11-18 --out data/export/PEPE_USDT.csv
```

`--loop` 启动后先跑一轮，再在每小时第 5 分钟跑。不要加 `--backfill`，否则每小时都把历史重拉一遍。

## 回测

样本不访问交易所。`tests/fixtures/sample_1h.json` 没有 v1.1 要的放量，所以这笔样本不会开仓，只用来确认回测进程和上海时间日志：

```bash
python -m altmomentum backtest --config config/default.yaml --fixture tests/fixtures/sample_1h.json
```

或：

```bash
docker compose --profile backtest run --rm backtest
```

标准输出里有 `run_id`、笔数、胜率、最大回撤、期末权益。完整权益曲线在 `reports/<run_id>.json`。

用真历史：

```bash
python -m altmomentum fetch-history --config config/default.yaml --since 2025-11-01 --out data/history
python -m altmomentum backtest --config config/default.yaml --history data/history
```

`fetch-history` 先用公开接口做宇宙（市值前 200、合约或 CoinGecko id、排除稳定币/包装/杠杆/股票代币/ETF），再拉 1h K 线。

- Binance：`GET https://api.binance.com/api/v3/klines?interval=1h`
- Bitget：`GET https://api.bitget.com/api/v2/spot/market/candles?granularity=1h`

ccxt 调的就是这两个公开端点，不发送 API key。结果缓存在 `--out` 目录：`universe.json` 以及 `<交易所>/<SYMBOL_USDT>.json`。试下载可以加 `--max-assets 5`。

回测可以直接读 K 线库：

```bash
python -m altmomentum backtest --config config/default.yaml --store
```

纸交易每小时扫全部合格币，不是涨幅榜前 `scan_top_n`。这个字段还在配置里，只是不再用来选币。

## 改参数

v1.1 的数字在 `config/default.yaml` 的 `strategy` 段。覆盖一项：

```bash
python -m altmomentum backtest --config config/default.yaml --fixture tests/fixtures/sample_1h.json --set stop_pct=0.10 --run-name tight
```

`position_pct` 不会跟着 `stop_pct` 改。要改仓位大小，直接 `--set position_pct=0.05`。

对照旧突破策略时，显式把配置指到备份，不要改 `config/default.yaml`：

```bash
python -m altmomentum backtest --config config/legacy/breakout.yaml --fixture tests/fixtures/sample_1h.json --run-name legacy
python -m altmomentum sweep \
  --fixture tests/fixtures/sample_1h.json \
  --config config/legacy/breakout.yaml \
  --config config/variants/stop_only.yaml \
  --config config/variants/wider_stop.yaml
```

旧配置里 `position_pct` 仍按 `risk_pct / stop_pct` 重算。

## 测试

```bash
python -m pytest
```

`tests/test_v11_strategy.py` 覆盖 v1.1：第一次放量、2 倍量、大倍数、+25% 和单根 15% 过滤、退市/股票/ETF、12% 止损、+20% 后保本、+40% 卖一半、20% 回撤、+50% 后 15% 回撤、满 120 小时、同一根止损优先、卖出后不买回、5% 仓位和最多 5 只。

`tests/test_rules_machine.py` 仍对 `config/legacy/breakout.yaml` 跑旧突破状态机，确认备份还能复现。
