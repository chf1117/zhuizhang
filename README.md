# 山寨币行情采集与策略分析

后端程序。默认工作方式是：**独立采集一直跑，策略只读云服务器上已经落下的数据做分析和回测**。纸面持仓默认关闭。不下真单，也不需要 API key。没有网页、没有前端。

日志时间一律是 **Asia/Shanghai**。Ubuntu VPS 的系统时区可以是 Asia/Jakarta，程序不读系统本地时区来记账。

两个策略：

- [docs/strategy_v1.1.md](docs/strategy_v1.1.md)：低位放量做多。实现细节仍见 [docs/strategy_rules.md](docs/strategy_rules.md)
- [docs/strategy_high_short.md](docs/strategy_high_short.md)：4 小时涨幅榜前 10 之后的高位做空

合约表和导出见 [docs/futures_data.md](docs/futures_data.md)。

2026-12-07 的旧突破策略还在仓库里：

- 代码：`altmomentum/legacy_breakout.py`
- 规则：[docs/legacy_breakout_rules.md](docs/legacy_breakout_rules.md)
- 参数：`config/legacy/breakout.yaml`

## 在 Ubuntu 上安装

在仓库根目录执行。

不用 Docker、直接跑 Python 时（Ubuntu 22.04 / 24.04，需要 Python 3.10 或更新）：

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip ca-certificates
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

采集、分析和纸面都不需要 API key、token 或交易所凭证。不要把密钥写进配置、Docker、日志、样本或仓库。

## 独立采集

采集是单独进程，负责合格的币安 + Bitget 现货 1h K 线，以及永续 K 线、合约指标和合约对照。停掉策略或纸面交易，采集不停。策略不再负责下载行情。

```bash
git fetch origin
git checkout main
git pull origin main
. .venv/bin/activate
python -m pip install -e .
mkdir -p logs data
```

先跑一轮，把缺口补上：

```bash
python -m altmomentum collect --config config/default.yaml --days 7
```

然后长驻：

```bash
nohup python -m altmomentum collect --config config/default.yaml --loop >> logs/collect.out 2>&1 &
```

`--loop` 启动后马上采一轮，之后在每个整点过 5 分钟再采。现货和合约写同一个 `data/klines.sqlite`。两个进程同时写这个库时使用 WAL 和 30 秒忙等。

只采现货或只采合约：

```bash
python -m altmomentum collect --config config/default.yaml --spot-only
python -m altmomentum collect --config config/default.yaml --futures-only
```

旧命令还在：`fetch-history` 只补现货，`fetch-futures` 只补合约。日常请用 `collect`，这样停掉纸面也不会停现货更新。

本机下载接口仍默认只听 `127.0.0.1:8765`：

```bash
nohup python -m altmomentum serve --config config/default.yaml >> logs/api.out 2>&1 &
```

## 策略分析

分析只读本地库，不下载，不记纸面仓。不限制同时持仓只数。同一币上一笔未平仓时不再开；平仓后可以再开。已平仓和未平仓分开报告，未平仓按最后收盘计价。

```bash
python -m altmomentum strategies
python -m altmomentum analyze --config config/default.yaml --strategy v1.1 --store
python -m altmomentum analyze --config config/default.yaml --strategy high-short --store
```

以后加策略：实现分析函数，并在 `altmomentum/strategies/__init__.py` 登记。采集进程不用改。

旧的账户回测还在，v1.1 仍按最多 5 只、纸面权益计算：

```bash
python -m altmomentum backtest --config config/default.yaml --store
python -m altmomentum backtest --config config/default.yaml --fixture tests/fixtures/sample_1h.json
```

## 可选纸面交易

纸面持仓默认关闭。v1.1 要记账时显式加 `--paper`。打开后仍是单笔 5%、最多 5 只，除非配置另有规定。纸面循环只读 `data/klines.sqlite`，采集必须已经在跑。

```bash
nohup python -m altmomentum paper --config config/default.yaml --paper >> logs/paper.out 2>&1 &
```

不加 `--paper` 时命令直接退出。高位做空目前只有分析，没有纸面模式。

只跑一轮：

```bash
python -m altmomentum paper --config config/default.yaml --paper --once
```

重启进程 **不会** 解除回撤停开仓，也 **不会** 清掉「卖出后不买回」。要恢复新开仓：

```bash
python -m altmomentum resume --config config/default.yaml
```

清空纸面账户：

```bash
python -m altmomentum paper --config config/default.yaml --paper --reset-account
```

这台服务器没有 Docker。不要用 `docker compose`。仓库里的 `docker-compose.yml` 默认改为长驻 `collect --loop`；纸面放在 `paper` profile 里，并且带了 `--paper`。

## 状态和日志文件

这些路径都在 `config/default.yaml` 的 `runtime` 段，相对仓库根目录。

| 路径 | 内容 |
|---|---|
| `logs/altmomentum.jsonl` | 每一行一个 JSON 事件。`ts` 是上海时间。 |
| `logs/collect.out`、`logs/paper.out`、`logs/api.out` | `nohup` 的标准输出。 |
| `data/altmomentum.sqlite` | 运行、事件、成交、权益曲线，以及纸面账户。分析模式不写纸面账户。 |
| `data/klines.sqlite` | 现货 1h K 线，以及合约 `perp_bars`、`futures_metrics`、`contract_map`。 |
| `reports/analysis-*.json` | 策略分析报告。 |
| `reports/<run_id>.md` 和 `reports/<run_id>.json` | 旧的 `report` 或账户回测摘要。 |

已有的 `bars`、纸面成交和合约表都继续可读。采集只追加或按主键更新，不删历史。

## 测试

```bash
python -m pytest
```
