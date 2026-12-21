# 策略一：v1.1 低位放量做多

整理日期：2026-12-21（上海时间）。规则以当前代码为准，参数在 `config/default.yaml`，`strategy_id: v1.1`。更细的实现说明仍见 [strategy_rules.md](strategy_rules.md)。

所有判断一律按 **1 小时收盘价**。时间均为 Asia/Shanghai。

## 参数

| 项 | 值 |
|---|---|
| 盘整长度 | 最短 12 根 1h，最长回看 7 天（168 根） |
| 横盘 | 收盘振幅 `(最高-最低)/中位数 ≤ 8%`，且净变化绝对值 `≤ 3%` |
| 微涨 | 振幅 `≤ 20%`，且净涨在 `+3%` 到 `+18%` |
| 放量 | 放量根成交额 / 紧挨着的盘整段平均成交额 `≥ 2`。没有上限。取最早一次合格放量 |
| 买入 | 放量根或其后 12 根内，收盘突破盘整段最高收盘。按该根 1h 收盘买入 |
| 不买 | 放量后、破高前收盘跌到放量收盘的 8% 以下；买入价离起点超过约 `+25%`（刚好 25% 仍买）；买入根相对上一根收盘涨幅 `≥ 15%`；先大跌再拉起（`prior_dump`）；退市、停牌、Monitoring、代币化股票和 ETF |
| 起点 | 横盘用盘整中位收盘，微涨用盘整最低收盘 |
| 初始止损 | 收盘跌破买入价 `12%` |
| 保本 | 最高浮盈到过 `+20%` 后，止损改到买入价 |
| 分批 | 浮盈第一次到 `+40%`，卖出一半 |
| 回撤止盈 | 从持仓以来最高收盘回撤 `20%`，卖出剩余；最高浮盈到过 `+50%` 后收紧到 `15%` |
| 时间出场 | 买入后满 `120` 小时，剩余仓位按当时收盘卖出 |
| 同一根 | 止损（含保本）优先 |
| 手续费 | 每边 `0.1%` |
| 滑点 | `0`。买入价等于信号根收盘 |

纸面模式另外限制：单笔 `5%`，最多同时 `5` 只。分析模式不用这两条。

## 分析模式在算什么

分析模式读本地已采集的现货 1h K 线，不下载行情，不记纸面仓。

- 不限制同时持有多少只币。每个合格信号都开一笔。
- 同一币上一笔还没平仓时，不再开新仓。平仓后可以再开。
- 已平仓和未平仓分开报告。未平仓按该币最后一根收盘计价。
- 这是在衡量信号本身，不是账户权益。

纸面模式仍按原来的 v1.1：同一账户完整卖出后不买回，最多 5 只，单笔 5%。分析模式为了让同一币后续信号也能被统计，平仓后允许再开。这是分析口径，不是改了买卖规则。

## 怎么跑

先保证独立采集在写 `data/klines.sqlite`。采集不依赖本策略是否在跑。

```bash
python -m altmomentum collect --config config/default.yaml --loop
```

用库里的数据做分析：

```bash
python -m altmomentum analyze --config config/default.yaml --strategy v1.1 --store
```

标准输出会分开给出已平仓、未平仓的笔数、胜率、平均、中位和合计。完整逐笔在 `reports/analysis-v1.1-*.json`。

旧的账户回测还在，它仍按 5 只上限和纸面权益计算：

```bash
python -m altmomentum backtest --config config/default.yaml --store
```

## 独立采集

```bash
mkdir -p logs data
nohup python -m altmomentum collect --config config/default.yaml --loop >> logs/collect.out 2>&1 &
```

`collect --loop` 启动后马上采一轮，之后每个整点过 5 分钟再采。现货 1h 和永续合约写同一个 `data/klines.sqlite`。停掉分析或纸面交易，采集继续。

只补现货、或加大回看天数：

```bash
python -m altmomentum collect --config config/default.yaml --days 7 --spot-only
```

## 可选纸面交易

纸面持仓默认关闭。要打开时显式加 `--paper`。纸面循环只读本地库，不再自己拉 K 线，所以采集进程要先在跑。

```bash
nohup python -m altmomentum paper --config config/default.yaml --paper >> logs/paper.out 2>&1 &
```

打开后仍是单笔 5%、最多 5 只，除非配置里改了 `position_pct` / `max_positions`。不加 `--paper` 时，`paper` 命令直接退出，不会建账户、也不会下纸面单。
