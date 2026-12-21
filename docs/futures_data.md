# 合约数据记录

山寨短线追涨 v1.1 的模拟盘只看现货 1 小时 K 线。这份记录是旁边的数据库，用来之后比较「合约自己的增量」和「现货自己的增量」。

采集程序单独运行，不读模拟盘账户，也不改选币、买入、卖出、仓位。库里只存交易所给出的原始值。增量怎么定义还没定，所以这里不写差额、变化率或任何比较公式。

现货和合约不按绝对量直接比。两边各自和自己早先的记录比，是之后分析时再做的事。

## 和现货 K 线怎么对齐

三张新表和 `bars` 用同一组键：

| 键 | 含义 |
|---|---|
| `exchange` | 现货所在的交易所，`binance` 或 `bitget`。和 `bars.exchange` 相同。 |
| `symbol` | 现货代码，例如 `PEPE/USDT`。和 `bars.symbol` 相同。 |
| `open_ts` | 这根 1 小时 K 线的开盘时间，UTC 毫秒。和 `bars.open_ts` 相同。 |

币安和 Bitget 都有的现货，合格名单里已经只留币安。合约数据跟着这只现货走，不再另取 Bitget 的合约。只在 Bitget 现货上的币，用 Bitget 的永续。

没有对应永续的币会记在 `contract_map` 里，`contract_status = no_perpetual`，不编造行情。

现货代码和合约代码不一定相同：

| 现货 | 常见永续 | `multiplier` |
|---|---|---|
| `BTC/USDT` | `BTCUSDT` | 1 |
| `PEPE/USDT` | 币安 `1000PEPEUSDT`（`pair` 仍是 `PEPEUSDT`） | 1000 |
| `BABYDOGE/USDT` | `1MBABYDOGEUSDT` | 1000000 |
| `BONK/USDT` | 若同时有 `BONKUSDT` 和 `1000BONKUSDT`，用 1 倍的那个 | 1 |

`multiplier` 表示 1 个合约 base 相当于多少枚现货。`1000PEPE` 的价格、持仓张数都按 1000 枚 PEPE 计。`perp_bars.quote_volume` 和现货 `bars.quote_volume` 都是 USDT 成交额，不用再乘这个倍数。比价格或 `oi_base` 之前，要自己除以倍数。库里不预先除。

2026-12-18 核对时，Bitget 的 PEPE 永续代码就是 `PEPEUSDT`（1 倍），币安才是 `1000PEPEUSDT`。同一只现货以它被选中的那家交易所为准。

## 表

都在 `data/klines.sqlite`。`bars` 的列和已有行不动。模拟盘下次打开这个文件时也不会改这些新表。

### `contract_map`

每个现货一行，记录它对应哪张永续。每次采集都会按当时的合约列表更新。

| 列 | 含义 |
|---|---|
| `exchange`, `symbol`, `base` | 现货。`base` 是 `PEPE` 这种大写代码。 |
| `contract_symbol` | 永续代码，例如 `1000PEPEUSDT`。没有永续则为空。 |
| `pair` | 币安 `exchangeInfo.pair`。基差接口用它。Bitget 上与 `contract_symbol` 相同。 |
| `multiplier` | 见上。没有永续则为空。 |
| `contract_status` | `trading` 或 `no_perpetual`。只收正在交易的永续：币安 `PERPETUAL` + `TRADING` + USDT 保证金；Bitget `perpetual` + `normal`。交割合约、下架、维护中的不算。 |
| `source` | `binance:fapi/v1/exchangeInfo` 或 `bitget:mix/market/contracts`。 |
| `mapped_at` | 这次写入的上海时间。 |

### `perp_bars`

永续 1 小时 K 线。主键 `(exchange, symbol, open_ts)`。

| 列 | 单位 |
|---|---|
| `open`, `high`, `low`, `close` | 合约报价，USDT / 合约 base。1000 倍合约的价格大约是现货的 1000 倍。 |
| `base_volume` | 这一小时的成交量，单位是合约 base。 |
| `quote_volume` | 这一小时的成交额，USDT。这就是要和现货成交额对齐的那一列。 |
| `contract_symbol`, `multiplier` | 写入这一行时的对应关系。 |
| `source` | 见下面的来源表。 |

只写已经收盘的小时。当前这一小时还在走，不写。

### `futures_metrics`

一根小时、一个指标一行。主键 `(exchange, symbol, open_ts, metric)`。

| 列 | 含义 |
|---|---|
| `metric` | 指标名，见下表。 |
| `value` | 原始数值。 |
| `observed_ts` | 交易所自己标的时间，UTC 毫秒。和 `open_ts` 不一定相同。 |
| `source` | 这一行来自哪个接口。 |
| `contract_symbol` | 写入时的永续代码。 |

同一小时缺某个指标，就是没有这一行，导出时留空。不把上一小时的值填过来。

## 指标、单位、时间口径

`open_ts` 一律是现货那根 K 线的开盘时间。上海时间由导出的 `time_shanghai` 给出，库里的时间戳本身是 UTC。

| metric | 含义 | 单位 | `open_ts` 怎么来的 |
|---|---|---|---|
| （`perp_bars.quote_volume`） | 永续这一小时成交额 | USDT | K 线开盘时间。覆盖 `[open_ts, open_ts+1h)`。 |
| `oi_base` | 持仓量 | 合约 base 的数量 | 币安：接口 timestamp 是统计周期的**结束**时间。1h 周期里 timestamp = 12:00 的持仓，对齐到 11:00 那根 K 线，表示这根 K 线收盘时的持仓。Bitget：只有采集瞬间的快照，`open_ts` 是快照时间向下取整到小时，`observed_ts` 是精确时间。 |
| `oi_quote` | 持仓额 | USDT | 只有币安有（`sumOpenInterestValue`）。对齐方式和 `oi_base` 相同。 |
| `premium_open` / `high` / `low` / `close` | 溢价指数 K 线 | 无量纲比例。`0.0001` 表示 0.01% | 币安溢价指数 K 线的开盘时间，和现货小时对齐。只有币安有这条序列。 |
| `basis` | 基差 | 价格差，USDT / 合约报价 | 币安 `/futures/data/basis` 的 timestamp 是周期**起点**，等于 `open_ts`。 |
| `basis_rate` | 基差率 | 无量纲比例 | 同上。 |
| `basis_futures_price` | 基差接口里的合约价 | USDT / 合约报价 | 同上。 |
| `basis_index_price` | 基差接口里的指数价 | 与合约价同一套报价 | 同上。不要拿它和另一条指数 K 线混着减。 |
| `basis_annualized` | 年化基差率 | 接口原样的小数；空字符串不入库 | 同上。很多小时是空的。 |
| `mark_close` | 标记价格 1h 收盘 | USDT / 合约报价 | 只有 Bitget。K 线开盘时间。币安 30 天以内用上面的 `basis_*`，不另存标记价。 |
| `index_close` | 指数价格 1h 收盘 | 与 `mark_close` 同一套报价 | 只有 Bitget。基差不在库里相减。 |
| `funding_rate` | 资金费率 | 小数。`0.0001` = 0.01%。正数多头付给空头 | 结算时间向下取整到小时。8:00 UTC 结算的费率，`open_ts` 就是 8:00 那根。它不是这一小时的平均费率。同一时刻若还有 `rateType=Special`（股票分红附加），丢掉，只留普通费率。 |
| `ls_ratio` | 多空比 | 多头占比 / 空头占比 | 币安全账户多空比的 timestamp 是周期**结束**时间，对齐方式和持仓量相同。Bitget 的 `ts` 落在整点，并且这一小时还没结束就已经出现，按 K 线开盘时间对齐；未收盘的那一根不入库。 |
| `ls_long` | 多头占比 | 0 到 1 的比例 | 币安字段 `longAccount`。Bitget 字段 `longRatio`。 |
| `ls_short` | 空头占比 | 0 到 1 的比例 | 币安字段 `shortAccount`。Bitget 字段 `shortRatio`。 |

币安大户账户多空比、大户持仓多空比在文档里属于 `MARKET_DATA`，要 API key。这个程序不发送密钥，所以不记。主动买卖量（`/futures/data/takerlongshortRatio`）是另一条公开序列，这次也没有记。

## 来源和能回补多久

下面的「文档」指币安 USDⓈ-M 市场数据 REST 文档，2026-12-18 核对。「实请求」是同一天对 Bitget 公开接口的请求。币安 `fapi.binance.com` 从这台开发机返回 HTTP 451（地区限制），`fapi1.binance.com` 没有返回 JSON，所以币安的解析按文档样例写，没有在这台机器上打通实时接口。采集程序仍然请求 `https://fapi.binance.com`。跑采集的机器如果也得到 451，币安合约会计入失败，Bitget 继续。程序不配置代理。

| 数据 | 交易所 | 接口 | 能回补 | 依据 |
|---|---|---|---|---|
| 永续 1h K 线，含成交额 | 币安 | `GET /fapi/v1/klines?interval=1h` | 文档没有 30 天上限。程序从 2019-09-08 往后翻，每次最多 1500 根，直到合约上线前的空页。 | 文档。`data.binance.vision` 上 BTCUSDT 1h 的 2020-01 月文件存在，说明公开历史确实长于 30 天。采集不读这些压缩包。 |
| 溢价指数 1h | 币安 | `GET /fapi/v1/premiumIndexKlines?interval=1h` | 文档没有 30 天上限，翻页方式与 K 线相同。 | 文档。 |
| 持仓量 | 币安 | `GET /futures/data/openInterestHist?period=1h` | 最近约 1 个月。程序从 29 天前请求。`startTime` 早于约 30 天会返回 `-1130`，整段失败。每次最多 500 条；窗口超过 500 条时接口返回最新一页，程序改用更早的 `endTime` 往回翻。 | 文档原文：Only the data of the latest 1 month is available。2026-12-19 实测 `-1130`。 |
| 基差 | 币安 | `GET /futures/data/basis?contractType=PERPETUAL&period=1h` | 最近 30 天。先用 `exchangeInfo.pair`（PEPE 用 `PEPEUSDT`），这个 pair 若报错再试合约代码一次。 | 文档：latest 30 days；timestamp 是周期起点。 |
| 资金费率 | 币安 | `GET /fapi/v1/fundingRate` | 文档没有 30 天上限。按结算时间翻页，每次最多 1000 条，从 2019-09-08 起。 | 文档。 |
| 多空比 | 币安 | `GET /futures/data/globalLongShortAccountRatio?period=1h` | 最近 30 天。程序从 29 天前请求，避免 `-1130`。超过 500 条时与持仓量一样往回翻页。全市场账户，不是大户。 | 文档：latest 30 days；timestamp 是周期结束。 |
| 永续 1h K 线 | Bitget | `GET /api/v2/mix/market/history-candles?granularity=1H&productType=USDT-FUTURES` | 单次窗口不能超过约 90 天（超了返回 `40017`）。程序每次只取 200 根再往前翻。BTCUSDT 在 2026-12-18 仍能取到 2020-05-23 的小时。实际长度到该合约上线为止。 | 实请求。未收盘的一根不在这个历史接口里。同一天用 `--since 2026-12-16` 拉了 `ACT/USDT`：K 线从 2026-12-16 00:00 UTC 收到最后一根已收盘的 07:00 UTC，08:00 的未完成 K 线没有入库。`RATS/USDT` 对上 `1000RATSUSDT`，倍数 1000。 |
| 标记价、指数价收盘 | Bitget | `history-mark-candles`、`history-index-candles` | 与永续 K 线同一翻页方式。BTC 的指数价同样能取到 2024-10，更早的标记价也取到过。Bitget 没有单独的 basis / 溢价指数接口，这两列是原始价，基差要之后自己算。 | 实请求。成交量字段是 0，只存收盘价。 |
| 持仓量 | Bitget | `GET /api/v2/mix/market/open-interest` | **不能回补。** 只有请求当时的 `size`（文档写明是 base coin 数量，例如 ETHUSDT 的 ETH）。`open-interest-history` 返回 404。从开始采集的那一小时起才有。 | 实请求。 |
| 资金费率 | Bitget | `GET /api/v2/mix/market/history-fund-rate` | 大约 90 天。BTC 在 2026-12-18 从第 1 页翻到 2026-09-19，再往后是空页。每页最多 100 条。4 小时结算的合约页数更多，覆盖的日历长度仍大约是 90 天。 | 实请求。 |
| 多空比 | Bitget | `GET /api/v2/mix/market/long-short?period=1h` | **大约最近 30 根，也就是 30 小时。** 没有 startTime，`limit` 和 `pageSize` 也不增加条数。有的小币直接返回 `40054`（这条数据为空），程序当成没有，不计失败。 | 实请求，BTCUSDT 30 条，从 2026-12-17 02:00 到当时的小时。 |

`data.binance.vision` 还有按日的 metrics 压缩包（持仓、多空比，5 分钟一条）和按月的 K 线。2026-12-16 的 BTCUSDT metrics 日文件可以下载。它一般要晚一两天才出，补不了刚收盘的这一小时，粒度和 REST 也不一样。持续记录要和之后每小时用同一个来源，所以没有把压缩包再导进库。

## 强平

没有记。

- 币安 `GET /fapi/v1/allForceOrders` 在 2021-04-27 的更新说明里已经停止维护。2026-12 仍有人报告这个地址返回 404。现在公开的是 `!forceOrder@arr` 推送，只在连着的时候有快照，没有可回补的历史 REST。这台机器访问 `fapi.binance.com` 是 451，没法再打一次这个地址确认状态码。当前市场数据文档目录里也没有这个接口。
- Bitget `GET /api/v2/mix/market/liquidation-history` 和 `liq-history` 在 2026-12-18 返回 `40404`。当前 mix 市场文档里没有公开的历史强平接口。

没有可靠的公开历史来源，就不做。

## 和模拟盘一起写

两个进程打开同一个 `data/klines.sqlite`。

- 日志模式是 WAL，读不挡住写。
- 连接的 `busy_timeout` 是 30 秒。一边正在写时，另一边会等，而不是马上报 `database is locked`。
- 写入用 `BEGIN IMMEDIATE`，拿锁、写完、马上提交。模拟盘原有的 K 线写入也是这样，避免两个进程各拿一把读锁再升级。
- 新表用 `CREATE TABLE IF NOT EXISTS`。不会改 `bars` 的列，也不会改已有的现货 K 线。

采集挂了、重启、漏跑一小时，下一次不带 `--backfill` 会从这只币该序列最后一根接着补。中间如果挖出一段空洞，用一次 `--backfill` 把接口还留着的区间重拉一遍。

## 怎么跑

在仓库根目录，配置仍是 `config/default.yaml`。不需要 API key。

先补历史（库里还没有的币会自动回补；已经有的只补到最新一根已收盘的小时）：

```bash
python -m altmomentum collect --config config/default.yaml
```

`collect` 会同时补现货 1h K 线和下面这些合约数据。只补合约时仍可用：

```bash
python -m altmomentum fetch-futures --config config/default.yaml
```

只补某一段、某一家、某几只现货：

```bash
python -m altmomentum fetch-futures --config config/default.yaml --since 2026-12-01 --exchange bitget --symbol ACT/USDT
```

`--since 2026-12-01` 是 UTC 当天 00:00，也就是上海时间 08:00。要上海时间零点就写 `2026-12-01T00:00:00+08:00`。

持续记，单独一个进程：

```bash
mkdir -p logs data
nohup python -m altmomentum collect --config config/default.yaml --loop >> logs/collect.out 2>&1 &
```

只挂合约、不采现货时，仍可用 `fetch-futures --loop`。现货采集不要再绑在纸面循环上。

`--loop` 启动后马上跑一轮，然后在每个 UTC 整点过 5 分钟再跑。上海和雅加达都是整数小时时区，crontab 的「每小时第 5 分钟」也落在 K 线整点之后 5 分钟：

```bash
5 * * * * cd /path/to/zhuizhang && . .venv/bin/activate && python -m altmomentum fetch-futures --config config/default.yaml >> logs/futures.out 2>&1
```

`--loop` 不要和 `--backfill` 一起用。程序会让 `--backfill` 只作用于第一轮，后面的小时恢复增量。想补洞时单独跑一次：

```bash
python -m altmomentum fetch-futures --config config/default.yaml --backfill
```

标准输出是一行 JSON：`coins`、`mapped`、`no_perpetual`、`requests`、`failed`、`perp_bars`、`metrics`、`failures`。币安合约列表如果因为 451 失败，不会把这些币写成 `no_perpetual`，只在 `failures` 里留原因。

请求间隔大约 0.35 秒，用来躲开币安 `futures/data` 大约 1000 次 / 5 分钟的限制。Bitget 多空比再额外保证大约 1.1 秒一条。第一次把全部合格币的长历史补完，请求次数远多于之后的每小时增量。

看哪些币没有永续：

```bash
sqlite3 data/klines.sqlite "SELECT exchange, symbol FROM contract_map WHERE contract_status = 'no_perpetual' ORDER BY 1, 2;"
```

## 怎么导出

按小时把现货成交额和合约原始值拼在一起。缺的格子是空的。

```bash
python -m altmomentum futures-export \
  --config config/default.yaml \
  --symbol PEPE/USDT \
  --since 2026-11-18 \
  --until 2026-12-18 \
  --out data/export/PEPE_USDT.csv
```

`--format json` 打成 JSON。不写 `--out` 就打到标准输出。库里这只币只有一家交易所时可以省略 `--exchange`。时间规则与 `--since` 相同。不写 `--since` 时从 7 天前开始，不写 `--until` 时不设上界，因此 Bitget 刚刚写入的持仓快照（落在当前这一小时）也会出现。

主要列：

- `spot_quote_volume`：现货这一小时成交额，来自 `bars`。现货还没补到这个小时就是空的。
- `perp_quote_volume`：永续成交额。
- `oi_base`、`oi_quote`、`oi_observed_ts`：持仓。比较之前先看 `oi_observed_ts`，币安是那根 K 线的收盘时刻，Bitget 是快照时刻。
- `premium_close`：币安溢价指数收盘。
- `basis`、`basis_rate`：币安基差。30 天以前通常是空的。
- `mark_close`、`index_close`：Bitget 标记价和指数价收盘。
- `funding_rate`、`funding_observed_ts`：这一小时如果没有结算，就是空的。
- `ls_ratio`、`ls_long`、`ls_short`：多空比。
- 每个组还有 `*_source`，和库里的 `source` 相同。

直接查库也可以：

```bash
sqlite3 data/klines.sqlite "
SELECT b.open_ts, b.quote_volume AS spot_quote,
       p.quote_volume AS perp_quote,
       oi.value AS oi_base, oi.observed_ts
FROM bars b
LEFT JOIN perp_bars p
  ON p.exchange = b.exchange AND p.symbol = b.symbol AND p.open_ts = b.open_ts
LEFT JOIN futures_metrics oi
  ON oi.exchange = b.exchange AND oi.symbol = b.symbol
 AND oi.open_ts = b.open_ts AND oi.metric = 'oi_base'
WHERE b.symbol = 'PEPE/USDT'
ORDER BY b.open_ts;
"
```

导出的程序接口是 `FuturesStore.aligned(exchange, symbol, since_ms=..., until_ms=...)`。
