[English](README.md) | [繁體中文](README.zh-TW.md) | **简体中文**

# 每日选股扫描流水线 (Daily Stock Screener Pipeline)

一套定时运行的美股 + 港股动量扫描器。每天按 William O'Neil / Oliver Kell / Kristjan Kullamägi 的方法筛出做多与做空候选,给一份固定 ETF 名单做相对强度排名,并导出 TradingView、Webull、Futu(富途牛牛)自选列表。

## 目录

- [概览](#概览)
- [快速开始](#快速开始)
- [美股筛选器](#美股筛选器)
  - [共用闸门](#共用闸门) · [各组 RS 闸](#各组-rs-闸) · [Longs](#longs) · [Leaders](#leaders) · [条件 RS 组](#条件-rs-组) · [美股 Shorts](#美股-shorts) · [美股 Wedge Drop 与 EMA Crossback](#美股-wedge-drop-与-ema-crossback) · [美股 IPO](#美股-ipo) · [EOD Repeat](#eod-repeat) · [ETF 强度排名](#etf-强度排名) · [美股 Morning Gap](#美股-morning-gap)
- [港股筛选器](#港股筛选器)
  - [港股基线](#港股基线) · [港股长线组](#港股长线组) · [港股 Shorts](#港股-shorts) · [港股 IPO](#港股-ipo) · [港股 Morning Gap](#港股-morning-gap)
- [RS 数据](#rs-数据)
  - [云端 RS 表](#云端-rs-表) · [RS-line 标注](#rs-line-标注) · [RS-line 审计与每日 Top 10](#rs-line-审计与每日-top-10)
- [去重与裁剪](#去重与裁剪)
- [输出文件](#输出文件)
- [同步与通知](#同步与通知)
  - [Futu 同步](#futu-同步) · [TradingView 同步](#tradingview-同步) · [TradingView 指标](#tradingview-指标) · [ntfy 推送](#ntfy-推送)
- [LLM 报告](#llm-报告)
  - [CANSLIM 报告](#canslim-报告) · [盘前 catalyst 报告](#盘前-catalyst-报告)
- [自动化](#自动化)
- [配置](#配置)
- [依赖](#依赖)
- [参考资料](#参考资料)

## 概览

**每天跑什么(时间均为 HKT):**

| 任务             | 时间                         | 产出                                                                               |
| ---------------- | ---------------------------- | ---------------------------------------------------------------------------------- |
| 美股 EOD         | 周二至周六 10:00             | Longs(6 组)、Leaders、条件 RS 组、Shorts、Wedge Drop / EMA Crossback、IPO、Repeat、**ETF 强度排名**、RS Top 10 |
| 港股 EOD         | 周一至周五 20:00             | EarningsGap / HighVolume / GapUp / Leaders / 条件 RS 组、Shorts、IPO、RS Top 10    |
| 美股 Morning Gap | 09:30 ET 开盘前后共 11 次扫描 | 盘前 gapper(−20/−10/−5 分钟)与经成交量确认的开盘后 gapper(+1/+2 分钟,再 +5…+30 分钟),ntfy 推送 |
| 港股 Morning Gap | 09:30 HKT 开盘后 7 次扫描    | 开盘后 gapper(+1…+30 分钟),ntfy 推送                                                 |

**数据源:**

| 数据源                   | 用途                                                                                                          |
| ------------------------ | ------------------------------------------------------------------------------------------------------------- |
| Finviz                   | 美股选股 discovery(所有扫描都加 `ind_stocksonly`,不含 ETF/ETN)                                                |
| yfinance                 | 日线——dollar volume、ADR%、Rel Vol、SMA、涨幅;港股 k 线 + HSI 历史;ETF 排名                                   |
| Futu OpenD               | Morning Gap 快照(美股 + 港股)、精确市值、美股上市日期(IPO 名单)、HSI 当日涨跌、自选分组同步                                           |
| GitHub Actions → `data/` | RS 百分位表(美股、港股,12M + 3M)、港股 metrics frame、Wedge Drop / EMA Crossback 表——家用 IP 跑 yfinance 会被限流,所以放云端计算,本地运行时直接下载 |
| nasdaqtrader.com         | 美股 RS 股票池(`nasdaqtraded.txt`,按证券名称过滤出普通股)                                                  |
| HKEX 股票名单            | 港股主板 universe(约 2,400 只)                                                                                |
| stockanalysis.com        | ETF 成分股,用于 `3M强:` 一行(兜底:yfinance 前十大持仓)                                                      |

结果写成带日期的 `.txt` 自选列表(TradingView 用逗号分隔,Webull 用换行分隔);Futu 分组同步与 TradingView 列表同步为可选项(Futu 同步目前已关闭)。LLM 研究报告可按需手动生成([每日自动生成已关闭](#llm-报告))。

## 快速开始

```bash
uv sync                                              # 安装
uv run main.py --mode us-eod                         # 美股 EOD (Longs/Leaders/RS/Shorts/Wedge Drop/EMA Crossback/IPO/Repeat + ETF 排名)
uv run main.py --mode hk-eod                         # 港股 EOD (长线组 + Shorts + IPO)
uv run main.py --mode morning-gap                    # 美股缺口扫描 (不在 ET 窗口内会干净退出)
uv run main.py --mode hk-morning-gap                 # 港股缺口扫描 (仅开盘后)
uv run main.py --mode etf-rs                         # 单独重跑 ETF 强度排名
uv run main.py --mode rs-line-audit --market both    # 按 RS-line 趋势给 master 打分;裁剪前会询问
uv run main.py --mode report --market us             # 为最近一批美股入选票生成 CANSLIM 报告 (手动;需 API key)
uv run pytest tests/ -v                              # 测试
```

`--mode eod` 仍可同时跑美股 + 港股,但定时任务用分市场的模式——10:00 HKT 时港股日线尚未走完。

## 美股筛选器

### 共用闸门

两道闸都用 yfinance 日线计算。默认阈值在 `[settings]`;Shorts、Morning Gap 和 Wedge Drop 名单另有各自的取值(见各自小节)。

| 闸门          | 阈值                                                            | 适用范围                                     |
| ------------- | --------------------------------------------------------------- | -------------------------------------------- |
| Dollar Volume | 价 × 20 日均量 ≥ $100M(Shorts:≥ $20M)                           | Longs、Leaders、RS、Shorts、IPO、Morning Gap |
| ADR%          | 最近 20 根完整 bar 的 mean(`(High − Low) / Close`) × 100 ≥ 4.0% | 同上                                         |

ADR%(Kristjan Kullamägi 式)衡量一只股票**当下**的波动幅度。门槛处处都是 4.0%——美股和港股、EOD 和 Morning Gap,以及 ETF 龙头累积名单。唯一的例外是 3.5% 的大 gap 旁路(见下,两个市场的 Morning Gap 也有)。

**大 gap 旁路(EOD 中仅 TheSetup / EarningsGap):**当日开盘 gap ≥ 10% 时,ADR% 门槛放宽到 3.5%,让低波动大盘股的财报跳空也能被扫到。TheSetup 的入选条件本身就是 gap ≥ 10%,所以该组的门槛实际一直是 3.5%。在 `[[longs]]` 对应组内用 `adr_bypass_gap_percent` / `adr_bypass_min_percent` 配置;删掉即关闭。

### 各组 RS 闸

口径:**事件组看长期强度(12M ≥ 85),Leaders、条件 RS 组、Shorts 和 IPO 看近期强度(3M ≥ 90)。** 12M 层每组各有一个键,3M 层共用一个键;设 `0` 即关闭该层。

| 分组                                                              | 12M 闸                             | 3M 闸                           |
| ----------------------------------------------------------------- | ---------------------------------- | ------------------------------- |
| Longs: EarningsGap / HighVolume / GapUp / NewHigh52W / TopGainers | `min_rs_percentile_longs` = **85** | —                               |
| Longs: TheSetup                                                   | 关(组内 `min_rs_percentile = 0`)   | —                               |
| Leaders                                                           | `min_rs_percentile` = 0(关)        | `min_rs_percentile_3m` = **90** |
| 条件 RS 组                                                        | `min_rs_percentile_rs` = 0(关)     | **90**                          |
| 美股 Shorts                                                       | `min_rs_percentile_shorts` = 0(关) | **90**                          |
| 美股 IPO(历史 ≥ 64 天)                                            | —                                  | **90**                          |
| 美股 IPO(21–63 天;不足 21 天的只过基本门槛)                             | —                                  | 无 RS——4 周涨幅 > 20%           |
| Wedge Drop / EMA Crossback、Morning Gap、ETF 排名                 | —                                  | —                               |

- RS 表里**查不到**的 ticker 保留,不丢弃。
- RS 表拉取失败时先往回找最多 3 天,再不行就不过闸直接放行并告警——绝不硬失败。
- `min_rs_percentile_rs` / `_shorts` **不配置**时会继承 Longs 的值;想保持关闭必须显式写 `0`。

### Longs

Oliver Kell 的动量/突破 setup。6 组互斥——靠前的组优先,每只 ticker 每天最多进一个 Longs 文件。共同条件:Small Cap+、Price > $10、Avg Vol ≥ 500K、站上 SMA50 与 SMA200,再加共用闸门。

| 优先级 | 分组          | 额外过滤                                                                                           |
| ------ | ------------- | -------------------------------------------------------------------------------------------------- |
| 0      | `TheSetup`    | Gap Up 10%+、Rel Vol ≥ 2× 20 日均量(yfinance)。**不过 RS 闸**——放量大缺口本身就是信号 |
| 1      | `EarningsGap` | 财报日为今天或昨天盘后(两次 screen 取并集)、Rel Vol > 1.5、Gap Up 5%+                  |
| 2      | `NewHigh52W`  | 52 周新高                                                                             |
| 3      | `HighVolume`  | Day Up、Rel Vol ≥ 3× 20 日均量(yfinance)                                              |
| 4      | `GapUp`       | Gap Up 3%+                                                                            |
| 5      | `TopGainers`  | Finviz 信号 Top Gainers                                                               |

### Leaders

长期趋势领头羊:Small Cap+、Avg Vol ≥ 500K、Price > $10、站上 SMA50 与 SMA200、共用闸门、RS 3M ≥ 90。5 个涨幅窗口合并写入同一个 `Leaders.txt`:

| 4 周   | 13 周  | 26 周   | YTD     | 52 周   |
| ------ | ------ | ------- | ------- | ------- |
| ≥ +30% | ≥ +50% | ≥ +100% | ≥ +100% | ≥ +100% |

52 周窗口用 +100%,因为 Finviz 没有 +150% 这个预设。港股 Leaders 的窗口在本地计算,用 +150%。

### 条件 RS 组

弱市里扛得住的股票。**仅当 SPY 与 QQQ 当日都跌 ≥ 1.0% 时才运行。** 过滤:Small Cap+、Avg Vol ≥ 500K、Price > $10、Day Up、站上 SMA50 与 SMA200、共用闸门、RS 3M ≥ 90。

### 美股 Shorts

Kristjan Kullamägi 的抛物线冲顶做空 setup:找短期涨得太多太快的强势股。每天重新检出(不参与任何去重),输出到 `<date>_Shorts.txt`。

Shorts 有**自己的一套下限**,比多头侧低:价格 > $5、市值 > $50M、dollar volume ≥ $20M。日均量(500K)和 ADR%(4.0%)与多头侧相同。

1. **Finviz**(`[shorts].filters`):价格高于 SMA20 20%+、站上 SMA50,再加上面的价格、市值和日均量下限。
2. **RS:** 3M ≥ 90(12M 层已关闭;表里查不到的 ticker 保留)。
3. **yfinance 日线 + 市值**,依次过:

| 过滤          | 阈值                                                                                     |
| ------------- | ---------------------------------------------------------------------------------------- |
| 涨幅          | 近 10、15 或 20 个交易日(2、3、4 周)任一窗口上涨:**50%+**(市值 ≥ $10B)/ **200%+**($2B–$10B)/ **300%+**(< $2B) |
| Dollar Volume | 价 × 20 日均量 ≥ **$20M**(`[shorts].min_dollar_volume`)                                  |
| ADR%          | 20 根 bar ≥ 4.0%(继承 `[settings].min_adr_percent`)                                      |
| 连续上涨天数  | 收盘连续走高 ≥ 3 天                                                                      |

美股盘中运行时,以上四项都不含当天未走完的 bar。市值取自 Futu 快照(精确值;Finviz 的 `"1.23B"` 这类字符串在分级边界附近容易分错档),取不到再回落 Finviz。配置:`[shorts]`。

### 美股 Wedge Drop 与 EMA Crossback

Oliver Kell 下跌周期里先后出现的三个阶段。**这是看图名单,不是进场信号。** 每天重新检出(不参与任何去重),冲高幅度最大的排最前。

- **Wedge Drop Setup** → `<date>_WedgeDropSetup.txt`。破位前一步:冲高幅度和更低的高点两个条件与 Wedge Drop(见下一条)相同(这里的 5 日含今天),但还没有同时跌破两条 EMA,收盘至多高出 EMA20 0.25 ATR(`setup_max_pos_atr`,调大则更全但更长)。回测中约 40% 次日破位、75% 在五天内破位,适合用来提前设提醒。
- **Wedge Drop** → `<date>_WedgeDrop.txt`。近 20 日收盘曾高出 EMA20 ≥ 10%;前 5 日最高价低于再往前 20 日的最高价(更低的高点);今天收盘同时低于 EMA10 和 EMA20,而昨天没有。
- **EMA Crossback** → `<date>_EMACrossback.txt`。近 30 个交易日内有过 Wedge Drop;EMA10 < EMA20 且 EMA20 向下,两者相距 ≤ 1 ATR;收盘距 EMA20 在 −0.5 到 +0.2 ATR 之间;40 日内跌幅 ≥ 15%,之后反弹 ≥ 3 天、收复 ≤ 50%,期间成交量低于 50 日均量。价格回到均线附近就列出,不等它受阻回落。

同一只票可以反复经历这三个阶段:回测里 Setup 名单约一半的票在近 30 个交易日内已经破位过一次、又弹了回来(再次破位的比例与首次相当),约十分之一当天同时出现在 EMACrossback。

下限:价格 > $10、市值 ≥ $300M、Avg Vol ≥ 500K、ADR% ≥ 4.0%、近 20 日「收盘 × 成交量」的均值 ≥ $50M。没有 RS 闸。至少要有 90 根日线。

由美股 RS 云端任务计算并发布到 `data/us_short_setups/`;只有文件对应最近一个已收盘交易日时,`us-eod` 才写名单。回测与局限见 `docs/decisions.md` 2026-12-16。配置:`[us_short_setups]`——阈值由云端任务读取,改动 push 后才生效;`enabled` 和 `min_market_cap` 在本地生效(市值取自 Futu,查不到市值的票保留)。

### 美股 IPO

近一年上市的美股,第一次通过下面 ladder 的那天进名单——最早是上市首日。基本门槛按该票已有的日线判定;趋势和强度闸随历史长度逐级生效。港股用同样的闸,但有自己的候选池,且至少要 20 天(见[港股 IPO](#港股-ipo))。

候选是三个来源的并集:

- **Futu 上市日期**——365 天内上市的全部 NASDAQ / NYSE / AMEX 个股。Futu 在上市当天就有该票,首日入选靠的就是这一路;需要 OpenD 在线。
- **Finviz 上市日期筛选**(`ipodate_prevyear`)——OpenD 不在线时名单不至于全空。
- **长线筛选里 yfinance 评估不了的候选**(日线太少,或数据有缺口)。

最后一根日线落后超过一个交易日的候选,在进 ladder 之前就丢弃:它已经停止交易(被收购、退市),不丢的话最后几根日线会被当成上市首日。

| 闸门                   | 美股             | 港股             | 生效条件(美股)         | 生效条件(港股) |
| ---------------------- | ---------------- | ---------------- | ---------------------- | -------------- |
| 历史长度               | —                | ≥ 20 个交易日    | —                      | 始终           |
| 市值                   | ≥ $300M          | ≥ HK$300M        | 始终                   | 始终           |
| 价格                   | ≥ $10            | ≥ HK$50          | 始终                   | 始终           |
| 日均量 / Dollar Volume | ≥ 500K / ≥ $100M | ≥ 1M / ≥ HK$100M | 首日起,按已有日线     | ≥ 20 天        |
| ADR%                   | ≥ 4.0%           | ≥ 4.0%           | 首日起,按已有日线     | ≥ 20 天        |
| 4 周涨幅               | > 20%            | > 20%            | 21–63 天               | < 64 天        |
| 站上 SMA50             | ✓                | ✓                | ≥ 50 天                | ≥ 50 天        |
| RS 3M                  | ≥ 90(对 SPY)     | ≥ 90(对 HSI)     | ≥ 64 天                | ≥ 64 天        |
| 站上 SMA200            | ✓                | ✓                | ≥ 200 天               | ≥ 200 天       |

- **头 20 天(美股):** 只过基本门槛。这时还算不出 4 周涨幅,也不看涨跌——首日收在开盘价下方照样入选。`us-eod` 运行时 Yahoo 还没有首日日线的话,用 Futu 快照拼一根。
- **方向闸:** 历史还不够算 3M RS 的新股(美股 21–63 天,港股不足 64 天),要求 4 周涨幅严格大于 20%(`ipo_min_perf_4w`,美股在 `[settings]`、港股在 `[hk_settings]`;删掉该键即关闭)。港股上市恰好 20 天时算不出 4 周涨幅,当天不输出。
- **只出一次:** 独立 master `eod_seen_IPO.txt`。所以后面几道闸实际只管「头 20 天没达标」的票。常规分组不受影响——新股通过了 Longs 筛选照旧进它的分组。
- 美股候选的 3M 分数用它自己的 K 线在本地计算,再排进云端表的 `raw_score` 分布里取百分位。
- 长线筛选丢下来的票如果出现在 12M RS 表里(至少 120 根日线),不算新股,不进候选(只是 yfinance 临时缺数据)。
- 配置:候选池在 `[us_ipo]`,门槛在 `[settings]`。输出:`<date>_IPO.txt`,Futu 分组 `IPO`。

### EOD Repeat

已在跨日 master 里、**今天又命中事件组**(TheSetup / EarningsGap / HighVolume / GapUp / TopGainers)的老票,汇总到 `<date>_Repeat.txt` 供复查。NewHigh52W 与 Leaders 不算——它们是持续状态,会天天重复命中。对 master 只读;各组自己的文件仍保持"只出新票"的含义。Futu/TV 映射默认注释掉(要先手建 `Repeat` 分组)。配置:`[eod_repeat]`。

### ETF 强度排名

每天一份行业 / 主题轮动视图:一份 68 只的固定 ETF 名单(美股行业与主题),按相对 SPY 的强度排名,同时看 3 个月、6 个月、12 个月三个周期。成品是一个网页,每个美股收盘后自动更新:

**<https://ericxue92.github.io/momentum-scanner/>**

名单是用来看板块强度的,不是拿来交易的,所以每一行按**持仓纯度**挑选,基金规模和成交量不作为标准。

#### 页面:两张表

页面回答两个问题:哪些 ETF 一直领先,哪些今天最强。下面的示例取自 2026-12-10 收盘。

**持续走强**(左)数的是近 63 个交易日(约 3 个月)里,3M 和 6M 名次**同时**在前 10 的天数,天数多的排前面。长期领先但短暂回调、已被当日排名甩下的品种,在这里仍排在前面。这张表固定用 3M 和 6M,不随右边的周期切换变化。

| 排名 | ETF                    | 天数 | 今天名次 3M / 6M | 近 10 日升降(3M 名次) | 状态   |
| ---: | ---------------------- | ---: | :--------------: | :-------------------: | ------ |
|    1 | **BUG** 网络安全       |   52 |      1 / 1       |          ▲11          | 领先中 |
|    2 | **WCLD** 云软件 (SaaS) |   42 |      12 / 4      |          ▲15          | 回升中 |
|    3 | **XLV** 医疗保健       |   40 |      5 / 3       |           =           | 领先中 |
|    7 | **IBIT** 比特币        |   29 |     63 / 59      |          ▼12          | 回落中 |
|    – | **SHLD** 国防科技      |    0 |      3 / 20      |          ▲26          | 有潜力 |

状态看今天的名次和 3M 名次近 10 个交易日的变化,按下表从上到下取第一条符合的:

| 状态       | 判定                                                    | 页面上     |
| ---------- | ------------------------------------------------------- | ---------- |
| **领先中** | 今天 3M 和 6M 名次都在前 10                             | 整行浅绿底 |
| **有潜力** | 未领先,但 3M 名次已进前 10,且近 10 个交易日上升 ≥ 15 位——或 3M 和 6M 名次都还在前 10 之外,但 3M 名次近 10 个交易日上升超过 20 位 | 整行浅蓝底 |
| **回升中** | 未领先,3M 名次近 10 个交易日上升 ≥ 3 位                 | —          |
| **回落中** | 未领先,3M 名次近 10 个交易日下降 ≥ 3 位                 | —          |
| **走平**   | 未领先,3M 名次近 10 个交易日变化不到 3 位               | —          |

- 天数同时画成一条细的进度条(满格 63 天);天数相同时,今天 3M 与 6M 名次之和小的排前面。
- 近 63 个交易日没有一天同时进前 10 的 ETF 单独列在表尾,不排名,其中只有「有潜力」会标状态——刚冲上来的品种 6M 名次往往还没跟上,所以天数常常是 0(上表的 SHLD)。
- 点一行,右边的当日排名会跳到并高亮同一只 ETF。

**当日排名**(右)按所选周期的 RS 从强到弱排。周期在表头切换:`3 个月 RS`(默认)、`6 个月 RS`、`12 个月 RS`,浏览器会记住选择。

| 排名 | 较前日 | ETF                         |  RS |   超额 | 名次 3M / 6M / 12M |
| ---: | :----: | --------------------------- | --: | -----: | :----------------: |
|    1 |   –    | **BUG** 网络安全            |  99 | +29.4% |     1 / 1 / 1      |
|    2 |   –    | **IBB** 生物科技 (市值加权) |  97 | +12.6% |     2 / 2 / 3      |
|    3 |   ▲1   | **SHLD** 国防科技           |  96 | +12.2% |    3 / 20 / 26     |

- **RS** 是 0–99 的评分,99 最强:把名单里的 ETF 按超额排队得出,只在这份名单内比较,不是全市场排名——所以 RS ≥ 90 的始终只有六七只。
- **超额** = ETF 的加权涨幅 − SPY 的加权涨幅,正数就是跑赢 SPY。
- **名次 3M / 6M / 12M** 把三个周期的名次并排放,一眼看出是只有短期强,还是长短期都强(上表的 SHLD:3M 第 3,6M 和 12M 都在 20 名上下)。
- 每只 ETF 下面还有最多两行:前十大持仓,以及 `3M强:`——主要美股持仓里近 3 个月最强的几只,从强到弱。没有内容的那一行不显示。
- 表里有两条分隔线:「RS 90 以下」和「第 21 名之后」。

页面上的其他部分:

- **怎么看这个页面:** 标题下面一个默认收起的面板,里面是 RS 和超额的定义、三条公式、每个状态的判定规则、回算的交易日数和页面生成日期。
- **数据日期:** 页面开头写作「数据截至 `<date>` 美股收盘,共 N 只 ETF」。
- **语言:** 右上角 `EN | 简体 | 繁體` 切换,默认英文,浏览器会记住选择。英文 ETF 名来自 `[etf_rs.names_en]`;英文持仓由唯一的 `[etf_rs.holdings]` 表经 `[etf_rs.terms_en]` 词表转出;繁体由 OpenCC(`s2hk`)转换。
- **加权方式标签(目前关闭):** `[etf_rs.weighting]` 给每只 ETF 标了加权方式;只有 `[etf_rs].show_weighting = true` 时页面才在代码后面显示小标签(默认 `false`)。

#### 三个周期怎么算

三个周期是同一种算法,只是回看的长度不同:越近的涨幅权重越大,ETF 和 SPY 各算一遍加权涨幅,相减就是超额,再按超额在名单内排出名次和 RS。`R21` 是近 21 个交易日的涨幅,其余类推。

| 周期      | 加权涨幅                                   | 最少日线 | 用在哪                                 |
| --------- | ------------------------------------------ | -------: | -------------------------------------- |
| 3M(短期)  | `0.4·R21 + 0.3·R42 + 0.3·R63`              |    64 根 | 页面、`3M强:` 一行、龙头名单           |
| 6M(中期)  | `0.4·R42 + 0.3·R84 + 0.3·R126`             |   127 根 | 只在页面上                             |
| 12M(长期) | `0.4·R63 + 0.2·R126 + 0.2·R189 + 0.2·R252` |   253 根 | 只在页面上                             |

- 3M 与个股的 3M RS 是同一条公式,12M 用的是个股 12M 表的季度权重。6M 和 12M 只在页面上有,不进任何文件或筛选。
- 日线不够的 ETF 在那个周期没有名次。不足 64 根(上市不满约三个月)的完全不进排名,运行日志会列出,所以页面上的 ETF 可能比名单少。
- **历史是回算的:** 每次运行拉 2 年日线,用同一批 K 线重算每个历史交易日的分数(页面保留约 250 个交易日,无状态文件),两张表都由这份历史在页面里算出。回算按当前名单和复权价,过去某天可能与当天页面上看到的排名差一两位。
- **同名即同一品种:** 中文名完全相同的 ticker 只显示最强的一只(当前名单里没有重名的);被隐藏的会列在日志里。

#### 何时更新

- **线上:** GitHub Actions 工作流(`etf_rs_page.yml`)在云端用与本地相同的代码生成页面,并部署到 GitHub Pages。触发时机有三个:美股 RS 云端任务结束后、`run_eod.sh` 末尾、以及一条备用 cron。某次没产出页面时,线上保留上一次的页面。
- **本地:** 每次 `us-eod` 末尾的 soft 步骤(失败不影响 EOD),也可用 `--mode etf-rs` 单独重跑。写出页面的本地副本,并更新龙头累积名单(名单有变化才重写;路径见[输出文件](#输出文件))。带日期的 3M 排名文本自 2026-12-17 起不再生成——页面上是同一份排名;`[etf_rs].write_txt = true` 可恢复。

#### 维护名单

新增一只 ETF 要在四张表里各加一行:

| 表                   | 写什么                                                                     |
| -------------------- | -------------------------------------------------------------------------- |
| `[etf_rs.tickers]`   | `TICKER = "中文名"`,页面中文视图(和排名文件)用的名字                       |
| `[etf_rs.holdings]`  | 静态、手工维护的前十大持仓;不走 API 刷新;没配的票不显示持仓段              |
| `[etf_rs.names_en]`  | 页面用的英文名                                                             |
| `[etf_rs.weighting]` | 加权方式,`等权` / `市值加权` / `规则加权` / `主动管理` / `单一资产` 五选一 |

持仓行里出现新的中文片段时,还要在 `[etf_rs.terms_en]` 补一条。有测试直接读实际的 `config.toml`,缺 `names_en`、`weighting` 或 `terms_en` 任何一行都会失败。

### 美股 Morning Gap

每天 11 次扫描:**盘前** −20/−10/−5 分钟 → `MorningGapPre{20,10,5}.txt`;**开盘后** +1/+2 分钟和 +5…+30 分钟 → `MorningGap{1,2,5..30}.txt`。每次扫描各写各的快照;没扫到就不写文件。不过 RS 闸。

**Phase 1 — Futu 快照 discovery**(NASDAQ / NYSE / AMEX 普通股):

| 过滤       | 阈值                                          |
| ---------- | --------------------------------------------- |
| 市值、价格 | ≥ $300M、≥ $10                                |
| Gap(盘前)  | `pre_change_rate` ≥ 3%,且盘前有成交           |
| Gap(开盘后)  | `(last_price − prev_close) / prev_close` ≥ 3% |

**Phase 2 — yfinance + Futu 成交量:**

| 过滤                | 阈值                                                                 | 盘前 | 开盘后 |
| ------------------- | -------------------------------------------------------------------- | ---- | ---- |
| 20 日均量           | ≥ 500K 股/天                                                         | ✓    | ✓    |
| 盘前成交量          | Futu `pre_volume` ≥ 5% × 20 日均量(gap ≥ 10% 时为 2%)——剔除薄盘假 gap | ✓    | —    |
| Dollar Volume       | ≥ $100M;gap ≥ 10% 时 ≥ $20M                                          | ✓    | ✓    |
| ADR%                | ≥ 4.0%(与 EOD 一致);gap ≥ 10% 时 ≥ 3.5%                              | ✓    | ✓    |
| SMA50 / SMA200 趋势 | **实时价**站上两条均线;gap ≥ 10% 只豁免 SMA50——SMA200 永不豁免       | ✓    | ✓    |
| 盘中累计量          | 09:30 ET 起的累计成交量 ≥ 20 日均量 × 已开盘分钟 ÷ 390 × 2(`cumulative_volume_pace`):+1 分钟要 0.5%,+5 分钟要 2.6%,+30 分钟要 15.4% | —    | ✓    |

- 均线始终用已完成的日线计算;只有比较基准用实时价。
- **日线每只票每天只下载一次**(`output/state/gap_daily_bars_{US,HK}_<date>.pkl`):用日线算出来的东西开盘前就定了,所以每次扫描只向 Yahoo 要当天还没见过的新名字。实时价和成交量每次都取自 Futu,不缓存。`cache_daily_bars = false` 可关闭缓存。
- 已完成日线只有 50–199 根的新股还没有 SMA200,只按 SMA50 过闸,gap 豁免对它无效;不足 50 根直接丢弃。
- 需要 FutuOpenD 在线并有美股 Lv1 行情——没有 Finviz 兜底。
- 配置:`[morning_gap]`,只影响美股 Morning Gap(`adr_days` 继承自 `[settings]`)。

## 港股筛选器

方法与美股一致,阈值用 HKD,universe = HKEX 主板。输出为 TradingView 的 `HKEX:NNN` 格式,去掉前导零。

### 港股基线

5 个长线组共用(`[hk_settings]`):

| 闸门                 | 阈值                                             | 说明                     |
| -------------------- | ------------------------------------------------ | ------------------------ |
| 市值                 | ≥ HK$300M                                        | 取自 Futu 快照           |
| 日均量               | ≥ 1M 股/天(20 日)                                |                          |
| Dollar Volume        | ≥ HK$100M(20 日)                                 |                          |
| ADR%                 | ≥ 4.0%                                           | 与美股一致               |
| 价格                 | ≥ HK$50                                          |                          |
| 站上 SMA50 与 SMA200 | 两条都要                                         |                          |
| RS(对 HSI)           | 事件组 **12M ≥ 85**; Leaders / RS 组 **3M ≥ 90** | 与美股的分工一致         |

### 港股长线组

按优先级排序:每只 ticker 每天最多进第 1–4 组中的一个。HK RS 不参与去重——弱市里再次列出强势股正是它的用意。

| 优先级 | 分组           | 额外闸门                                                            |
| ------ | -------------- | ------------------------------------------------------------------- |
| 1      | HK EarningsGap | 日涨幅 ≥ 3% + Rel Vol ≥ 3(用形态代替——港股没有财报日历)             |
| 2      | HK HighVolume  | Rel Vol ≥ 3                                                         |
| 3      | HK GapUp       | 日涨幅 ≥ 3%                                                         |
| 4      | HK Leaders     | 任一:4 周 +30% / 13 周 +50% / 26 周 +100% / YTD +100% / 52 周 +150% |
| 5      | HK RS          | 当日收涨;**仅当 HSI 当日跌 ≥ 1.0% 时才运行**(`hsi_rs_trigger`)      |

- **日涨幅**指收盘价相对前一日收盘价的涨幅(配置键 `min_gap_percent`),不是开盘缺口。
- **数据:** metrics frame 与 RS 表从云端拉取(`data/hk_metrics/`、`data/hk_rs/`)。metrics frame 取不到时回退到本地 yfinance 抓取;RS 表取不到(往回找 ≤ 3 天仍没有)时 RS 闸放行。
- **数据日规则:** 云端 metrics(约 19:00 HKT 发布)用的总是已定稿的收盘。回退到本地抓取且早于 20:00 的运行,会裁掉当天未走完的 bar,并跳过 HSI 触发的 RS 组。周末补跑映射到上周五。
- **OpenD:** 市值和 HSI 触发来自 Futu。OpenD 不在线时 HK RS 组不运行;通过价格和 dollar volume 门槛的票改用 yfinance 取市值——较慢,超过 400 只则不兜底,且只在 metrics frame 来自云端时才有这一步。完全拿不到市值时,所有长线组和 IPO 名单都会为空,日志会明确写出。

### 港股 Shorts

结构与美股 Shorts 相同,阈值为 HKD:RS 3M ≥ 90(对 HSI)、价格高于 SMA20 20%+ 且站上 SMA50、市值 ≥ HK$50M、日均量 ≥ 1M 股/天、dollar volume ≥ HK$50M、ADR% ≥ 4.0%、涨幅按市值分级 50% / 200% / 300%(≥ HK$10B / HK$2B–10B / HK$50M–2B)、连续上涨 ≥ 3 天。没有价格下限。配置:`[hk_shorts]`。

### 港股 IPO

日线收盘数不足 253 根的主板 ticker(不够算 12M RS)。闸门和阈值见[美股 IPO](#美股-ipo)表里的港股两列。历史 ≥ 64 天却不在云端 3M 表里的票会被丢弃。独立 master `eod_seen_HKIPO.txt`;输出 `<date>_IPO.txt`,Futu 分组 `HKIPO`。

### 港股 Morning Gap

仅开盘后(Futu 没有港股盘前数据):09:30 HKT 开盘后 +1 / +2 / +5 / +10 / +15 / +20 / +30 分钟共 7 次扫描 → `HKMorningGap{1..30}.txt`;扫出的票同时进 TradingView 的 `🔥GappersToday` 列表(见 TradingView 同步)。Gap ≥ 3%,市值、价格、均量、dollar volume、ADR% 的门槛与港股基线相同。实时价趋势闸、SMA50 豁免、ADR% 3.5% 旁路和累计量闸都与美股相同(累计量按港股全天 330 分钟折算);没有 dollar volume 旁路。Futu 的成交量快照取不到时,名单不过累计量闸直接写出。配置:`[hk_morning_gap]`。

## RS 数据

### 云端 RS 表

| 表       | 公式                                               | 基准 | 发布位置                                                                            |
| -------- | -------------------------------------------------- | ---- | ----------------------------------------------------------------------------------- |
| 美股 12M | `0.4·P3 + 0.2·P6 + 0.2·P9 + 0.2·P12`               | SPY  | `data/us_rs_12m/<date>.csv`(GitHub Actions,与 3M 同一任务)                         |
| 美股 3M  | `0.4·R21 + 0.3·R42 + 0.3·R63`,universe 约 5,800 只 | SPY  | `data/us_rs_3m/<date>.csv`(GitHub Actions)                                          |
| 港股     | 两条公式都算,在港股主板内部排名                    | HSI  | `data/hk_rs/<date>.csv`(GitHub Actions)                                             |

本地流水线只拉取这些 CSV(缓存在 `output/state/`,拉不到就回退最多 3 天)。GitHub 自带的 cron 不可靠,所以由 launchd 在每次 EOD 之前主动触发 workflow——见[自动化](#自动化)。

**美股 12M 表:**

- **来源:** 与 3M 表由同一个云端任务计算,只下载一次约 18 个月的日线(`us_rs_12m.py`,公式来自 Fred6725/rs-log)。文件按*运行*日期命名,`Session` 列记录收盘价所属的交易日。
- **发布条件:** SPY 的最新 K 线是最近一个已收盘交易日,且重拉一次后缺这根 K 线的不超过已下载股票的 10%;否则两张美股表都不发布,`us-eod` 使用前一份文件。
- **新鲜度等待:** 表的 `Session` 落后于最近已收盘交易日时,`us-eod` 每 5 分钟重拉一次、最多等 120 分钟,之后带 WARNING 用旧表过闸。之后手动重跑会拿到新表。
- **影响:** 只有 Longs 事件组过 12M 闸,所以旧的 12M 表只影响 RS 85 线附近的票。当天没发布时 3M 表同样是上一个交易日的,而且不会等它:Leaders、条件 RS 组、Shorts 和 IPO 按上一交易日的排名过闸。

### RS-line 标注

美股 3M 表和港股表的 CSV 还带 `rs_below_ma` / `rs_days_below_ma` / `rs_frac_below_ma` 三列:TraderLion 式 **RS line**(价 ÷ 基准)与它自己的 EMA21 的比较。EOD 日志会标注 RS line 位于这条均线下方的长线侧入选票。**仅写日志**——不影响 `.txt` 输出和去重。配置:`[rs_line]`。

### RS-line 审计与每日 Top 10

`uv run main.py --mode rs-line-audit [--market us|hk|both] [--dry-run|--yes]` 按 RS line 的 EMA21 近 5 个交易日的变化给跨日 master 里的每只票打分,把报告和 `_drop` / `_keep_ranked` sidecar 写到 `output/rs-audit/`。

- **裁剪是手动的:** 这个变化低于 −0.5%、且 5 日涨幅不到 1 倍 ADR% 的票列为待裁(`[rs_line]` 的 `tolerance`、`adr_mult`)。命令会先询问 y/N,确认后才把要裁的票从 `eod_seen_{US,HK}.txt` 移除(先备份为 `.bak.<stamp>`),被裁的票日后可重新入选。`--yes` 跳过询问;`--dry-run` 绝不动 master。
- **每日 Top 10:** 每个 EOD wrapper 都以 soft 步骤追加跑一次 `--dry-run` 审计,把 RS line 上升最快的 `[rs_line].top_n`(10)只票写到 `output/TV/US/rs_us_<date>.txt`(可直接导入 TradingView)和 `output/hk_rs_<date>.txt`。为空、或 master 里有 K 线的票不足一半时不写;同日重跑直接覆盖。

## 去重与裁剪

1. **Longs 内部**——靠前的组优先(`TheSetup > EarningsGap > NewHigh52W > HighVolume > GapUp > TopGainers`)。
2. **跨组**——Longs 优先于 Leaders(港股:`EarningsGap > HighVolume > GapUp > Leaders`)。
3. **跨日 master**——`output/state/eod_seen_{US,HK,IPO,HKIPO}.txt`。每只票只在首次出现时输出一次,之后的运行只出**新**票。各市场互相独立。删除该文件即重置。

**不参与任何去重**(要的就是重复检出):Shorts、Wedge Drop / EMA Crossback、条件 RS 组、Morning Gap,以及排名快照(ETF、RS Top 10)。

有两个裁剪器会把走弱的票移出 master,让它们日后可以重新入选;两者都会先备份:

- **SMA50 自动裁剪(美股)**——每次 `us-eod` 一开始运行。配置:`[sma50_prune]`。
  - 移除:最近 2 个已完成交易日都收在 SMA50 下方,**且**最新收盘低于前一日收盘。线下反弹的票保留。
  - 保留:数据缺失、历史太短、序列陈旧(停牌)的票;yfinance 整体失败就跳过裁剪。唯一的例外是确认退市——连续 ≥ 10 个交易日没有新 bar,且再次下载确认——会被移除,只记日志。
  - 输出:当天被移除的票写入 `output/TV/US/<date>_SMA50Pruned.txt`;同日重跑会合并进去。
- **RS-line 审计(美股与港股)**——手动,见[上文](#rs-line-审计与每日-top-10)。

**EMA20 首次跌破名单(美股,只读):** `us-eod` 在 SMA50 裁剪之前,把 master 里今天首次收在 EMA20 下方(前一日收盘还在线上)的票写入 `output/TV/US/<date>_EMA20Break.txt`。同日重跑直接覆盖;只保留最新 3 份。它从不改动 master。配置:`[ema20_break]`。

**master 的行序:** 每次 `us-eod` / `hk-eod` 会把 `eod_seen_US.txt` / `eod_seen_HK.txt` 按 **3M RS 从强到弱**重排,没有分数的票排在最后。行序只为方便查看——去重把文件当集合读。3M 表拉不到时不重排,当次有新票加入的话文件会停在字母序。IPO / HKIPO 的 master 保持字母序。

再次命中事件组的美股老票另行汇总在 [EOD Repeat](#eod-repeat)。

## 输出文件

```
output/
├── TV/                        # 逗号分隔,用于 TradingView "Import list..."
│   ├── US/<date>_{TheSetup,EarningsGap,HighVolume,GapUp,NewHigh52W,TopGainers,Leaders,RS,Shorts,WedgeDropSetup,WedgeDrop,EMACrossback,IPO,Repeat}.txt
│   ├── US/<date>_{MorningGapPre{20,10,5},MorningGap{1,2,5..30}}.txt
│   ├── US/<date>_ETF_rs_3m.txt   # ETF 强度排名——给人看的,不是导入列表;默认不写([etf_rs].write_txt)
│   ├── US/ETF_rs_leaders.txt     # 龙头累积名单(不带日期的主表,逗号分隔);<date>_ETF_rs_new.txt / <date>_ETF_rs_pruned.txt 为当天新增 / 移除
│   ├── US/<date>_SMA50Pruned.txt   # 当天被 SMA50 自动裁剪移出 master 的票
│   ├── US/<date>_EMA20Break.txt    # master 里今天首次收在 EMA20 下方的票
│   ├── US/rs_us_<date>.txt    # 每日 RS 最强 Top 10 (美股)
│   └── HK/<date>_{EarningsGap,HighVolume,GapUp,Leaders,RS,Shorts,IPO,HKMorningGap{1..30}}.txt
├── Webull/{US,HK}/<date>_*.txt   # 换行分隔的镜像,用于 Webull "Upload as File"
├── hk_rs_<date>.txt           # 每日 RS 最强 Top 10 (港股)
├── rs-audit/                  # rs-line 审计报告 + _drop / _keep_ranked sidecar
├── Reports/                   # HTML: ETF/etf_rs_trend.html (每次 us-eod 覆盖); PostMarket/<date>_us.html (手动运行); PreMarket/<date>_us_premarket.html (仅在启用 catalyst 报告时)
├── state/                     # eod_seen_* master、RS / metrics 缓存、Morning Gap 当日 seen 与日线缓存、EDGAR 缓存
└── launchd_*.log              # 各定时任务的日志
```

- **只有带日期的文件**——没有 "latest" 副本。扫描结果为空就**不写文件**,重跑也绝不删除之前的文件;0 结果的扫描以当天的日志为准。
- **Ticker 格式**——美股:不带交易所前缀的代码(`AAPL`、`WMT`)。港股:`HKEX:NNN`,**不带前导零**(`HKEX:700`、`HKEX:9988`)——TradingView 会静默拒绝 `HKEX:0700`。
- **Webull** 必须换行分隔;它的上传功能会静默截断逗号列表。只镜像各扫描的自选列表——ETF、SMA50Pruned、EMA20Break 和 RS Top 10 这几类文件没有镜像。
- **导入**——TradingView:Watchlist → "Import list..." → 选 `output/TV/` 下的文件。Webull:Watchlist → "Upload as File" → 选 `output/Webull/` 下的对应文件。
- **保留期**(自动清理,软失败):TV / Webull 和 rs-audit 5 天(EMA20Break 另外最多只留最新 3 份) · RS Top 10 快照 4 天 · Reports 7 天 · state 缓存 2–8 天。永不清理:master(`eod_seen_*`、`ETF_rs_leaders.txt`)、ETF 页面(每次原地覆盖)、`ntfy_last_seen.txt`、`edgar_cache/` 和日志(每个 wrapper 在新一天第一次运行时清空自己的日志)。

## 同步与通知

### Futu 同步

**目前已关闭**(`[futu].sync_watchlists = false`):扫描不再往 Futu 分组里加票,分组里已有的票不动。改回 `true` 即恢复——不要用 `enabled = false` 来关,它还会关掉扫描要用的 Futu 数据(市值、美股上市日期、美股开盘后的成交量快照)。

开启时,每写完一个在 `[futu.groups]` 里有映射的名单就触发一次。软失败:出错只记 warning,绝不阻塞 `.txt` 输出;空结果绝不清空分组。

1. 启动 [FutuOpenD](https://openapi.futunn.com/futu-api-doc/intro/intro.html) 并登录(默认 `127.0.0.1:11111`)。
2. 在 Futu 客户端里手动建好 18 个自定义分组(API 不能新建分组):
   - 美股:`TheSetup`、`EarningsGap`、`HighVolume`、`GapUp`、`NewHigh52W`、`TopGainers`、`Leaders`、`Shorts`、`RS`、`IPO`
   - 港股:`HKShorts`、`HKEarningsGap`、`HKHighVolume`、`HKGapUp`、`HKLeaders`、`HKRS`、`HKIPO`、`HKMorningGap`
   - 可选:`Repeat`、`WedgeDropSetup`、`WedgeDrop`、`EMACrossback`——建好后在 `[futu.groups]` 里取消对应行的注释

这 18 个分组都是 append-only——满了就在客户端手动清空(Futu 上限:500/组,活跃交易户 2,000);可选的 4 个则每次运行替换成当次的票。美股 Morning Gap 的票同步进 `EarningsGap`。

### TradingView 同步

走 TradingView 的非官方 REST API,用你的 `sessionid` cookie 认证:环境变量 `TV_SESSIONID` / `TV_SESSIONID_SIGN`,或 `~/.config/momentum-scanner/tv_cookie.json`。定时的 morning-gap 任务不读 `.env`,它们用的 cookie 必须放在 `tv_cookie.json`。软失败约定同 Futu。配置:`[tv_sync]`。

**目前只开了一个列表:** `only_lists = ["🔥GappersToday"]` 是白名单,`[tv_sync.lists]` 里其余映射一律跳过——否则账号里自己维护的同名 `Leaders` / `IPO` 列表会被扫描结果写进去。要同步别的列表:先在 TradingView 手动建好(名字区分大小写、一字不差),再把它加进 `only_lists`(留空 = 同步全部映射);找不到的列表会告警并跳过。

`🔥GappersToday` 放的是最近一个时段的 Morning Gap 票,美股或港股:

- **替换式同步:** 每次扫描同步的是该市场当天各次扫描(美股盘前 + 开盘后;港股开盘后)的并集。
- **两个市场互相替换:** 早上港股第一次扫出票时清掉前一晚的美股票,晚上美股第一次扫出票时清掉早上的港股票;某个时段没扫出票则列表保持原样。
- **按 ETF 分组(美股时段):** 列表按 section 写入,每只 ETF(ETF RS 名单里的)一个 section——`BUG 网络安全`,下面是属于它的票——按 ETF 的 3M 强度从上到下排。一只股票在多只 ETF 里时归最强的那只;不在任何 ETF 前 25 大持仓里的放进末尾的 `OTHER`。港股时段仍是平铺列表。股票 → ETF 的归属表(`output/state/etf_sections.json`)由每天的美股 EOD 重写;`etf_section_lists = []` 可关掉分组。
- **手动加进去的票留不住:** 下一次同步会把它移除。
- **失败处理:** 同步紧跟在 ntfy 推送之后执行;失败会重试一次,仍失败则发一条高优先级 ntfy(每个市场每天一次)——通常是 cookie 过期。只是删除旧票失败的话只记日志,下一次扫描会再试。

### TradingView 指标

逐个查看导入的 watchlist 时配套使用的图表指标,代码和说明见 [`docs/tradingview/adaptive_ma_pack_alerts.md`](docs/tradingview/adaptive_ma_pack_alerts.md)(Pine Script v6,叠加在 K 线上)。把代码块粘贴到 TradingView 的 Pine Editor 并添加到图表即可。

- **自适应均线组**——EMA 5 / 10 / 20 和 SMA 50 / 200 跟随图表周期(日 / 周 / 月),日内图上显示日线的值;15m / 30m / 65m 图上额外画真实的 65 分钟 EMA 20。
- **收盘确认提醒**(30m / 65m 图)——K 线收盘从下往上站回日线 EMA20、前日低点、前周低点或前日高点(含影线跌破后收回);每条线每天最多提醒一次。
- **实时提醒**(任意日内周期)——价格盘中从下往上穿过前日低点 / 前周低点 / 前日高点 / 昨日的日线 EMA20,不等收盘;默认每条线每天最多提醒 3 次。
- **价位线**——前日低点 / 高点和前周低点延伸到右侧并标注价格;所有提醒可选"只在 Gap Down 当天触发"。
- **RVOL(t)**——开盘以来的累计成交量 ÷ 过去 20 天同一分钟的平均累计量,显示在右下角。

建一条 "Any alert() function call" 提醒即可覆盖全部 8 个条件;想分开建的话,文件里的表格列出了每个条件对应的频率设置。

### ntfy 推送

启用 `[notify]`,把 topic 写进 `.env`(`NTFY_TOPIC=<一长串随机字符>`),并在 [ntfy](https://ntfy.sh) app 里订阅它;Mac 上另有一个常驻 launchd 订阅器把同一 topic 桥接到 macOS 通知中心。

> **不要提交 topic。** 本仓库是公开的,知道 topic 名的人既能读到告警,也能推假消息。`config.toml` 里保持 `ntfy_topic = ""`:那里填的值只有 Python 发出的通知会用,订阅器和 shell 脚本的告警只读 `.env`,两边会对不上。改了 topic 之后要重启订阅器:`launchctl kickstart -k gui/$(id -u)/com.xue.finviz-to-tv.ntfy-subscriber`。

| 通知                       | 触发时机                                                                                               |
| -------------------------- | ------------------------------------------------------------------------------------------------------ |
| 新 gapper                  | Morning Gap 扫描发现当天更早的扫描里没出现过的票(推送失败时,下一次扫描会重推)                          |
| **PROMOTED**(高优先级)     | 盘前 gapper 首次通过开盘后累计量闸                                                                       |
| **SKIPPED**(高优先级)      | Morning Gap 扫描因网络始终没起来而退出                                                                 |
| **EOD 被终止**(高优先级)   | EOD 运行超过时限,被 watchdog 终止                                                                     |
| **RS workflow 失败**(高优先级) | launchd 触发不了云端 RS workflow,或那次云端运行失败 / 被取消——会自动重新触发,并再推一条说明结果。结果无法确认、或重试成功时按普通优先级推 |
| **OpenD 不在线**(高优先级) | EOD 或窗口内的 Morning Gap 扫描开始时连不上 Futu OpenD;每天只推一次                                    |
| **电量低**(高优先级)       | 计划内的运行开始时用电池供电且电量低于 20%(开着盖子单纯用电池跑没问题,不推);每天只推一次            |
| 扫描延迟                   | 一次运行被系统睡眠冻结 ≥ 3 分钟(每次运行只在开头检查一次)——用电池且合盖时,所有计划内扫描都会停住,直到开盖或接上电源 |
| **Finviz 异常**(高优先级)  | 美股 EOD 的 Finviz 筛选全部返回 0 行,或某个 filter code 被拒绝;每天只推一次                           |
| **TV 同步失败**(高优先级)  | `🔥GappersToday` 同步重试一次后仍失败;每个市场每天只推一次                                             |
| Catalyst Report Ready      | 盘前 catalyst 报告写完(仅当该报告启用时)                                                               |

## LLM 报告

> **每日 LLM 自动生成自 2026-09-17 起已关闭。** `run_eod.sh` 里的报告步骤已注释掉,`[morning_gap_catalyst].enabled = false`。CANSLIM 报告仍可手动运行;catalyst 报告要先把开关打开。

### CANSLIM 报告

`uv run main.py --mode report --market us [--date YYYY-MM-DD]` 读取某一天长线侧的 `.txt` 文件(不带 `--date` 时取最近一个有文件的日期;不含 Shorts、Repeat 与 Morning Gap),按分组优先级最多取 30 只,生成自包含的 `output/Reports/PostMarket/<date>_us.html`。`--market hk` 同样可用。

- **结构化字段:** EPS / 营收及 YoY 轨迹优先取 SEC EDGAR companyfacts(yfinance 兜底);市值、ROE、机构持仓、财报日取自 yfinance;RS 百分位取自本地 RS 表。
- **证据包预取**(`[report.evidence]`):先为每只票抓好 yfinance 新闻 / 分析师共识 / 财报日历和近期 EDGAR 公告,然后**只调一次不带工具的 LLM**;证据不足时才允许联网搜索。
- **语言:** 数据字段用英文,定性分析用简体中文。
- **软失败:** 缺 key 就跳过报告;`.txt` 输出不受影响。

| 后端(`[report] backend`)   | 联网搜索          | 默认模型                                           | Key(`.env`)                                                                   |
| -------------------------- | ----------------- | -------------------------------------------------- | ----------------------------------------------------------------------------- |
| `deepseek`(出厂默认)       | Tavily            | `deepseek-v4-pro`                                  | `DEEPSEEK_API_KEY` + `TAVILY_API_KEY`                                         |
| `anthropic`                | 原生 `web_search` | `claude-sonnet-4-6`                                | `ANTHROPIC_API_KEY`                                                           |
| `kimi` / `glm` / `minimax` | Tavily            | `kimi-k2-turbo-preview` / `glm-4.6` / `MiniMax-M2` | `MOONSHOT_API_KEY` / `ZHIPUAI_API_KEY` / `MINIMAX_API_KEY` + `TAVILY_API_KEY` |

所有后端都走 Anthropic SDK(非 Anthropic 厂商经各自的 Anthropic 兼容端点)。把 `.env.example` 复制为 `.env` 填入 key。

### 盘前 catalyst 报告

启用时(`[morning_gap_catalyst]`),盘前扫描发现新的美股 gapper 就会拉起一个**独立子进程**——绝不阻塞扫描本身——固定使用 DeepSeek + Tavily,且只读该次扫描的 JSON 快照。输出:`output/Reports/PreMarket/<date>_us_premarket.html`,在 −20/−10/−5 三次扫描间持续重渲染,写完后推送 "Catalyst Report Ready" ntfy 通知。

## 自动化

macOS launchd + pmset;时间均为 HKT。plist 源文件在 `scripts/`,安装到 `~/Library/LaunchAgents/`;只有 `schedule-wakes` 装到 `/Library/LaunchDaemons/`。

| 任务             | 触发                                  | 运行                            | Plist(`com.xue.finviz-to-tv.*`) |
| ---------------- | ------------------------------------- | ------------------------------- | ------------------------------- |
| 美股 EOD         | 周二至周六 10:00                      | `scripts/run_eod.sh`            | `plist`                         |
| 港股 EOD         | 周一至周五 20:00                      | `scripts/run_hk_eod.sh`         | `hk-eod.plist`                  |
| 美股 Morning Gap | 每周 110 条(11 个 offset × EDT/EST)   | `scripts/run_morning_gap.sh`    | `morning-gap.plist`             |
| 港股 Morning Gap | 周一至周五 × 7 个 offset(09:31–10:00) | `scripts/run_hk_morning_gap.sh` | `hk-morning-gap.plist`          |
| 美股 RS 触发     | 周二至周六 08:45                      | `gh workflow run`               | `us-rs-3m-trigger.plist`        |
| 港股 RS 触发     | 周一至周五 18:45                      | `gh workflow run`               | `hk-rs-trigger.plist`           |
| ntfy 订阅器      | 常驻(KeepAlive)                       | ntfy → 通知中心                 | `ntfy-subscriber.plist`         |
| 唤醒重排         | 周日 18:00 及开机时(root)             | `schedule_morning_gap_wakes.py` | `schedule-wakes.plist`          |

- 每个 EOD wrapper 在 watchdog 下跑扫描(美股 150 分钟,足够覆盖 12M 表最长 120 分钟的新鲜度等待加一次完整运行;港股 45 分钟),再以 soft 步骤跑 `--dry-run` rs-line 审计。美股 wrapper 最后还会触发 ETF 页面重建。退出码只反映 EOD 扫描。
- Morning Gap **每次触发都自检时间窗口,窗口外干净退出**,所以多触发或漏唤醒都无害。休市日同样直接退出(`skip_closed_days`):美股查内置的 NYSE 日历,港股查 Futu 交易日历;日历查不到时照常扫描。半日市照常扫;临时休市识别不了。
- 运行开始前有一道网络闸,等待(最多 300 秒)该模式要用的主机:morning-gap 探测 Yahoo,`hk-eod` 探测 GitHub raw + Yahoo,`us-eod` 再加 finviz.com。
- **代理:** launchd 任务不继承任何代理变量,所以扫描和 RS 触发的 wrapper 自己设置(`scripts/lib/proxy_env.sh`),前提是本机代理端口在监听——默认 `http://127.0.0.1:7897`;在 `.env` 里写 `SCANNER_PROXY` 可换地址,留空则关闭。代理没开时照旧直连,并记一条 warning。网络闸也经同一个代理探测。ntfy 订阅器不走代理。
- RS 触发器在每次 EOD 之前主动触发云端 workflow,因为 GitHub 自己的 cron 可能晚几小时甚至直接不跑;重复运行无害。运行失败会自动重新触发(美股最多 5 次、港股 3 次,间隔 15 分钟)并推 ntfy 告警;始终拿不到新表时,EOD 用前一份表过闸。
- 10:00 在美股收盘(EDT 与 EST)之后,也晚于 08:45 的云端任务(约 10 分钟);20:00 距港股收盘留了 4 小时让数据稳定。

**安装**——plist 和 wrapper 脚本里写死了 `/Users/xue/momentum-scanner`、`/Users/xue/.local/bin/uv`,以及 Homebrew 装在 `/opt/homebrew/bin` 下的 `gh` 和 `ntfy`;换机器要先改这些路径,fork 的话还要改仓库名 `EricXue92/momentum-scanner`:`trigger_rs_workflow.sh`、`run_eod.sh`,以及下载 `data/` 的地址(`rs_rating.py`、`us_rs_3m.py`、`hk_rs.py`、`hk_metrics.py`、`us_short_setups.py`)。`gh` 需已登录(RS 触发和 ETF 页面重建都靠它)。

```bash
# 用户级任务: EOD、Morning Gap、RS 触发器、ntfy 订阅器
for p in scripts/com.xue.finviz-to-tv*.plist; do
  case "$p" in *schedule-wakes*) continue ;; esac
  cp "$p" ~/Library/LaunchAgents/
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/"$(basename "$p")"
done

# root 守护进程: 立即并在每周日为除美股 EOD 外的所有任务排好唤醒
D=/Library/LaunchDaemons/com.xue.finviz-to-tv.schedule-wakes.plist
sudo cp scripts/com.xue.finviz-to-tv.schedule-wakes.plist "$D"
sudo chown root:wheel "$D"
sudo launchctl bootstrap system "$D"

# 美股 EOD 的唤醒
sudo pmset repeat wakeorpoweron TWRFS 09:59:00
```

## 配置

所有过滤条件、阈值、分组映射和 ETF 名单都在 [`config.toml`](config.toml);API key 和 ntfy topic(`NTFY_TOPIC`)放在 `.env`(已 gitignore,参见 `.env.example`)。架构说明与不变量:[`CLAUDE.md`](CLAUDE.md)。

## 依赖

Python ≥ 3.12 — [finviz](https://github.com/mariostoev/finviz)、[yfinance](https://github.com/ranaroussi/yfinance)、[futu-api](https://pypi.org/project/futu-api/)、[curl-cffi](https://pypi.org/project/curl-cffi/)、[openpyxl](https://openpyxl.readthedocs.io/)、[anthropic](https://pypi.org/project/anthropic/)(报告)、[httpx](https://www.python-httpx.org/)(Tavily + TV 同步)、[markdown](https://pypi.org/project/Markdown/)(报告)、[opencc](https://pypi.org/project/opencc-python-reimplemented/)(ETF 页面的繁体)。开发:pytest + pytest-asyncio。

## 参考资料

这里只列出了一些关键资源,并不完整——还有不少参考过的材料没有列出。

**书籍:**

- _How to Make Money in Stocks_ — William O'Neil(CANSLIM 与 IBD RS 体系的源头)
- _Victory in Stock Trading: Strategy and Tactics of the 2020 U.S. Investing Champion_ — Oliver Kell
- _Trade Like a Stock Market Wizard_ — Mark Minervini
- _Think & Trade Like a Champion_ — Mark Minervini
- _A Complete Guide to Volume Price Analysis_ — Anna Coulling
- _The Power of Japanese Candlestick Charts_ — Fred K.H. Tam
- _The Trader's Handbook: Winning Habits and Routines of Successful Traders_ — Richard Moglen, Nick Schmidt, et al.
- _Market Wizards: The Next Generation: The World's Top Young Traders Reveal How They Beat the Market_ — Jack D. Schwager, George F. Coyle

**网站与频道:**

- [Qullamaggie](https://qullamaggie.com/)
- [TraderLion](https://traderlion.com/)
- [Stockbee](https://stockbee.biz/)
- [Investor's Business Daily](https://www.youtube.com/@investorsbusinessdaily)(YouTuber)
- [Real Simple Ariel](https://www.youtube.com/@RealSimpleAriel)(YouTuber)
- [TheOneLanceB](https://www.youtube.com/@TheOneLanceB)(YouTuber)
- [TA Plot](https://www.youtube.com/@TAPlot)(YouTuber)
- [SMB Capital](https://www.youtube.com/@smbcapital)(YouTuber)
- [Qullamaggie](https://www.youtube.com/@Qullamaggie)(YouTuber)

**YouTube 视频:**

- [The Simple Trading Setup That Made Lance Breitstein Millions](https://youtu.be/R215f4fj7V8)(TraderLion)
- [Trading Super-performance. Trade Like Market Wizard David Ryan](https://youtu.be/ZK5cnVQ2V3Q)(TraderLion)
- [How Hedge Fund Managers Trade Pullbacks — Exclusive with Charles Harris](https://youtu.be/ivL6E6Lc6gM)(TraderLion)
- [The Wedge Pop Trading Setup of Trading Champion Oliver Kell](https://youtu.be/m8F3KkBDtC0)(TraderLion)
- [The 10 Principles of Trading with Investing Champion Oliver Kell](https://youtu.be/ElocJ-b_NTs)(TraderLion)
- [How to Find and Trade the Next Tesla — Swing Trading Strategy](https://youtu.be/eu8onWJ5y34)(TraderLion)
- [The $1,000,000 Simple Trading System That Took 13 Years to Build](https://youtu.be/iu2gdI1cO88)(TraderLion)
- [The Wedge Pop Swing Trading Setup — How a Trading Champion Enters a Position](https://youtu.be/fYxSQvuwOQc)(TraderLion)
- [Low Risk Stock Setups + PDF File](https://youtu.be/R5ScKXy1ytg)(TA Plot)
- [How To Pyramid Into Stocks (21 Stock Setup Examples + PDF File)](https://youtu.be/11h6iSQkzuA)(TA Plot)
- [Sitting Tight for the Right Low Risk Entry](https://youtu.be/Mt3iZ_Orv0g)(TA Plot)
- [How Do You Know It's Time to Get In a Stock? Analyzing Recent Trades.](https://youtu.be/hfwQUpEflEg)(TA Plot)
- [Why 20% Pullbacks Build the Next Monster Run | Oliver Kell](https://youtu.be/XXZ0fLwydXU)(TraderLionClip)
- [Trading Lessons from 60+ Years in the Market | Exclusive with Stan Weinstein](https://youtu.be/PRRNI5SrUWY)(TraderLion)

**播客:**

- [Stock Market Today With IBD](https://podcasts.apple.com/us/podcast/stock-market-today-with-ibd/id1685322096)
