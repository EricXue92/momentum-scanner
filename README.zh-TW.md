[English](README.md) | **繁體中文** | [简体中文](README.zh-CN.md)

# 每日選股掃描流水線 (Daily Stock Screener Pipeline)

一套定時運行的美股 + 港股動量掃描器。每天按 William O'Neil / Oliver Kell / Kristjan Kullamägi 的方法篩出做多與做空候選,給一份固定 ETF 名單做相對強度排名,並導出 TradingView、Webull、Futu(富途牛牛)自選列表。

## 目錄

- [概覽](#概覽)
- [快速開始](#快速開始)
- [美股篩選器](#美股篩選器)
  - [共用閘門](#共用閘門) · [各組 RS 閘](#各組-rs-閘) · [Longs](#longs) · [Leaders](#leaders) · [條件 RS 組](#條件-rs-組) · [美股 Shorts](#美股-shorts) · [美股 Wedge Drop 與 EMA Crossback](#美股-wedge-drop-與-ema-crossback) · [美股 IPO](#美股-ipo) · [EOD Repeat](#eod-repeat) · [ETF 強度排名](#etf-強度排名) · [美股 Morning Gap](#美股-morning-gap)
- [港股篩選器](#港股篩選器)
  - [港股基線](#港股基線) · [港股長線組](#港股長線組) · [港股 Shorts](#港股-shorts) · [港股 IPO](#港股-ipo) · [港股 Morning Gap](#港股-morning-gap)
- [RS 數據](#rs-數據)
  - [雲端 RS 表](#雲端-rs-表) · [RS-line 標註](#rs-line-標註) · [RS-line 審計與每日 Top 10](#rs-line-審計與每日-top-10)
- [去重與裁剪](#去重與裁剪)
- [輸出文件](#輸出文件)
- [同步與通知](#同步與通知)
  - [Futu 同步](#futu-同步) · [TradingView 同步](#tradingview-同步) · [TradingView 指標](#tradingview-指標) · [ntfy 推送](#ntfy-推送)
- [LLM 報告](#llm-報告)
  - [CANSLIM 報告](#canslim-報告) · [盤前 catalyst 報告](#盤前-catalyst-報告)
- [自動化](#自動化)
- [配置](#配置)
- [依賴](#依賴)
- [參考資料](#參考資料)

## 概覽

**每天跑什麼(時間均為 HKT):**

| 任務             | 時間                         | 產出                                                                               |
| ---------------- | ---------------------------- | ---------------------------------------------------------------------------------- |
| 美股 EOD         | 週二至週六 10:00             | Longs(6 組)、Leaders、條件 RS 組、Shorts、Wedge Drop / EMA Crossback、IPO、Repeat、**ETF 強度排名**、RS Top 10 |
| 港股 EOD         | 週一至週五 20:00             | EarningsGap / HighVolume / GapUp / Leaders / 條件 RS 組、Shorts、IPO、RS Top 10    |
| 美股 Morning Gap | 09:30 ET 開盤前後共 11 次掃描 | 盤前 gapper(−20/−10/−5 分鐘)與經成交量確認的開盤後 gapper(+1/+2 分鐘,再 +5…+30 分鐘),ntfy 推送 |
| 港股 Morning Gap | 09:30 HKT 開盤後 7 次掃描    | 開盤後 gapper(+1…+30 分鐘),ntfy 推送                                                 |

**數據源:**

| 數據源                   | 用途                                                                                                          |
| ------------------------ | ------------------------------------------------------------------------------------------------------------- |
| Finviz                   | 美股選股 discovery(所有掃描都加 `ind_stocksonly`,不含 ETF/ETN)                                                |
| yfinance                 | 日線——dollar volume、ADR%、Rel Vol、SMA、漲幅;港股 k 線 + HSI 歷史;ETF 排名                                   |
| Futu OpenD               | Morning Gap 快照(美股 + 港股)、精確市值、美股上市日期(IPO 名單)、HSI 當日漲跌、自選分組同步                                           |
| GitHub Actions → `data/` | RS 百分位表(美股、港股,12M + 3M)、港股 metrics frame、Wedge Drop / EMA Crossback 表——家用 IP 跑 yfinance 會被限流,所以放雲端計算,本地運行時直接下載 |
| nasdaqtrader.com         | 美股 RS 股票池(`nasdaqtraded.txt`,按證券名稱過濾出普通股)                                                  |
| HKEX 股票名單            | 港股主板 universe(約 2,400 隻)                                                                                |
| stockanalysis.com        | ETF 成分股,用於 `3M强:` 一行(兜底:yfinance 前十大持倉)                                                      |

結果寫成帶日期的 `.txt` 自選列表(TradingView 用逗號分隔,Webull 用換行分隔);Futu 分組同步與 TradingView 列表同步為可選項(Futu 同步目前已關閉)。LLM 研究報告可按需手動生成([每日自動生成已關閉](#llm-報告))。

## 快速開始

```bash
uv sync                                              # 安裝
uv run main.py --mode us-eod                         # 美股 EOD (Longs/Leaders/RS/Shorts/Wedge Drop/EMA Crossback/IPO/Repeat + ETF 排名)
uv run main.py --mode hk-eod                         # 港股 EOD (長線組 + Shorts + IPO)
uv run main.py --mode morning-gap                    # 美股缺口掃描 (不在 ET 窗口內會乾淨退出)
uv run main.py --mode hk-morning-gap                 # 港股缺口掃描 (僅開盤後)
uv run main.py --mode etf-rs                         # 單獨重跑 ETF 強度排名
uv run main.py --mode rs-line-audit --market both    # 按 RS-line 趨勢給 master 打分;裁剪前會詢問
uv run main.py --mode report --market us             # 為最近一批美股入選票生成 CANSLIM 報告 (手動;需 API key)
uv run pytest tests/ -v                              # 測試
```

`--mode eod` 仍可同時跑美股 + 港股,但定時任務用分市場的模式——10:00 HKT 時港股日線尚未走完。

## 美股篩選器

### 共用閘門

兩道閘都用 yfinance 日線計算。預設閾值在 `[settings]`;Shorts、Morning Gap 和 Wedge Drop 名單另有各自的取值(見各自小節)。

| 閘門          | 閾值                                                            | 適用範圍                                     |
| ------------- | --------------------------------------------------------------- | -------------------------------------------- |
| Dollar Volume | 價 × 20 日均量 ≥ $100M(Shorts:≥ $20M)                           | Longs、Leaders、RS、Shorts、IPO、Morning Gap |
| ADR%          | 最近 20 根完整 bar 的 mean(`(High − Low) / Close`) × 100 ≥ 4.0% | 同上                                         |

ADR%(Kristjan Kullamägi 式)衡量一隻股票**當下**的波動幅度。門檻處處都是 4.0%——美股和港股、EOD 和 Morning Gap,以及 ETF 龍頭累積名單。唯一的例外是 3.5% 的大 gap 旁路(見下,兩個市場的 Morning Gap 也有)。

**大 gap 旁路(EOD 中僅 TheSetup / EarningsGap):**當日開盤 gap ≥ 10% 時,ADR% 門檻放寬到 3.5%,讓低波動大盤股的財報跳空也能被掃到。TheSetup 的入選條件本身就是 gap ≥ 10%,所以該組的門檻實際一直是 3.5%。在 `[[longs]]` 對應組內用 `adr_bypass_gap_percent` / `adr_bypass_min_percent` 配置;刪掉即關閉。

### 各組 RS 閘

口徑:**事件組看長期強度(12M ≥ 85),Leaders、條件 RS 組、Shorts 和 IPO 看近期強度(3M ≥ 90)。** 12M 層每組各有一個鍵,3M 層共用一個鍵;設 `0` 即關閉該層。

| 分組                                                              | 12M 閘                             | 3M 閘                           |
| ----------------------------------------------------------------- | ---------------------------------- | ------------------------------- |
| Longs: EarningsGap / HighVolume / GapUp / NewHigh52W / TopGainers | `min_rs_percentile_longs` = **85** | —                               |
| Longs: TheSetup                                                   | 關(組內 `min_rs_percentile = 0`)   | —                               |
| Leaders                                                           | `min_rs_percentile` = 0(關)        | `min_rs_percentile_3m` = **90** |
| 條件 RS 組                                                        | `min_rs_percentile_rs` = 0(關)     | **90**                          |
| 美股 Shorts                                                       | `min_rs_percentile_shorts` = 0(關) | **90**                          |
| 美股 IPO(歷史 ≥ 64 天)                                            | —                                  | **90**                          |
| 美股 IPO(21–63 天;不足 21 天的只過基本門檻)                             | —                                  | 無 RS——4 週漲幅 > 20%           |
| Wedge Drop / EMA Crossback、Morning Gap、ETF 排名                 | —                                  | —                               |

- RS 表裡**查不到**的 ticker 保留,不丟棄。
- RS 表拉取失敗時先往回找最多 3 天,再不行就不過閘直接放行並告警——絕不硬失敗。
- `min_rs_percentile_rs` / `_shorts` **不配置**時會繼承 Longs 的值;想保持關閉必須顯式寫 `0`。

### Longs

Oliver Kell 的動量/突破 setup。6 組互斥——靠前的組優先,每隻 ticker 每天最多進一個 Longs 文件。共同條件:Small Cap+、Price > $10、Avg Vol ≥ 500K、站上 SMA50 與 SMA200,再加共用閘門。

| 優先級 | 分組          | 額外過濾                                                                                           |
| ------ | ------------- | -------------------------------------------------------------------------------------------------- |
| 0      | `TheSetup`    | Gap Up 10%+、Rel Vol ≥ 2× 20 日均量(yfinance)。**不過 RS 閘**——放量大缺口本身就是信號 |
| 1      | `EarningsGap` | 財報日為今天或昨天盤後(兩次 screen 取並集)、Rel Vol > 1.5、Gap Up 5%+                  |
| 2      | `NewHigh52W`  | 52 週新高                                                                             |
| 3      | `HighVolume`  | Day Up、Rel Vol ≥ 3× 20 日均量(yfinance)                                              |
| 4      | `GapUp`       | Gap Up 3%+                                                                            |
| 5      | `TopGainers`  | Finviz 信號 Top Gainers                                                               |

### Leaders

長期趨勢領頭羊:Small Cap+、Avg Vol ≥ 500K、Price > $10、站上 SMA50 與 SMA200、共用閘門、RS 3M ≥ 90。5 個漲幅窗口合併寫入同一個 `Leaders.txt`:

| 4 週   | 13 週  | 26 週   | YTD     | 52 週   |
| ------ | ------ | ------- | ------- | ------- |
| ≥ +30% | ≥ +50% | ≥ +100% | ≥ +100% | ≥ +100% |

52 週窗口用 +100%,因為 Finviz 沒有 +150% 這個預設。港股 Leaders 的窗口在本地計算,用 +150%。

### 條件 RS 組

弱市裡扛得住的股票。**僅當 SPY 與 QQQ 當日都跌 ≥ 1.0% 時才運行。** 過濾:Small Cap+、Avg Vol ≥ 500K、Price > $10、Day Up、站上 SMA50 與 SMA200、共用閘門、RS 3M ≥ 90。

### 美股 Shorts

Kristjan Kullamägi 的拋物線衝頂做空 setup:找短期漲得太多太快的強勢股。每天重新檢出(不參與任何去重),輸出到 `<date>_Shorts.txt`。

Shorts 有**自己的一套下限**,比多頭側低:價格 > $5、市值 > $50M、dollar volume ≥ $20M。日均量(500K)和 ADR%(4.0%)與多頭側相同。

1. **Finviz**(`[shorts].filters`):價格高於 SMA20 20%+、站上 SMA50,再加上面的價格、市值和日均量下限。
2. **RS:** 3M ≥ 90(12M 層已關閉;表裡查不到的 ticker 保留)。
3. **yfinance 日線 + 市值**,依次過:

| 過濾          | 閾值                                                                                     |
| ------------- | ---------------------------------------------------------------------------------------- |
| 漲幅          | 近 10、15 或 20 個交易日(2、3、4 週)任一視窗上漲:**50%+**(市值 ≥ $10B)/ **200%+**($2B–$10B)/ **300%+**(< $2B) |
| Dollar Volume | 價 × 20 日均量 ≥ **$20M**(`[shorts].min_dollar_volume`)                                  |
| ADR%          | 20 根 bar ≥ 4.0%(繼承 `[settings].min_adr_percent`)                                      |
| 連續上漲天數  | 收盤連續走高 ≥ 3 天                                                                      |

美股盤中運行時,以上四項都不含當天未走完的 bar。市值取自 Futu 快照(精確值;Finviz 的 `"1.23B"` 這類字符串在分級邊界附近容易分錯檔),取不到再回落 Finviz。設定:`[shorts]`。

### 美股 Wedge Drop 與 EMA Crossback

Oliver Kell 下跌週期裡先後出現的三個階段。**這是看圖名單,不是進場信號。** 每天重新檢出(不參與任何去重),衝高幅度最大的排最前。

- **Wedge Drop Setup** → `<date>_WedgeDropSetup.txt`。破位前一步:衝高幅度和更低的高點兩個條件與 Wedge Drop(見下一條)相同(這裡的 5 日含今天),但還沒有同時跌破兩條 EMA,收盤至多高出 EMA20 0.25 ATR(`setup_max_pos_atr`,調大則更全但更長)。回測中約 40% 次日破位、75% 在五天內破位,適合用來提前設提醒。
- **Wedge Drop** → `<date>_WedgeDrop.txt`。近 20 日收盤曾高出 EMA20 ≥ 10%;前 5 日最高價低於再往前 20 日的最高價(更低的高點);今天收盤同時低於 EMA10 和 EMA20,而昨天沒有。
- **EMA Crossback** → `<date>_EMACrossback.txt`。近 30 個交易日內有過 Wedge Drop;EMA10 < EMA20 且 EMA20 向下,兩者相距 ≤ 1 ATR;收盤距 EMA20 在 −0.5 到 +0.2 ATR 之間;40 日內跌幅 ≥ 15%,之後反彈 ≥ 3 天、收復 ≤ 50%,期間成交量低於 50 日均量。價格回到均線附近就列出,不等它受阻回落。

同一隻票可以反覆經歷這三個階段:回測裡 Setup 名單約一半的票在近 30 個交易日內已經破位過一次、又彈了回來(再次破位的比例與首次相當),約十分之一當天同時出現在 EMACrossback。

下限:價格 > $10、市值 ≥ $300M、Avg Vol ≥ 500K、ADR% ≥ 4.0%、近 20 日「收盤 × 成交量」的均值 ≥ $50M。沒有 RS 閘。至少要有 90 根日線。

由美股 RS 雲端任務計算並發布到 `data/us_short_setups/`;只有檔案對應最近一個已收盤交易日時,`us-eod` 才寫名單。回測與局限見 `docs/decisions.md` 2026-12-16。配置:`[us_short_setups]`——閾值由雲端任務讀取,改動 push 後才生效;`enabled` 和 `min_market_cap` 在本地生效(市值取自 Futu,查不到市值的票保留)。

### 美股 IPO

近一年上市的美股,第一次通過下面 ladder 的那天進名單——最早是上市首日。基本門檻按該票已有的日線判定;趨勢和強度閘隨歷史長度逐級生效。港股用同樣的閘,但有自己的候選池,且至少要 20 天(見[港股 IPO](#港股-ipo))。

候選是三個來源的並集:

- **Futu 上市日期**——365 天內上市的全部 NASDAQ / NYSE / AMEX 個股。Futu 在上市當天就有該票,首日入選靠的就是這一路;需要 OpenD 在線。
- **Finviz 上市日期篩選**(`ipodate_prevyear`)——OpenD 不在線時名單不至於全空。
- **長線篩選裡 yfinance 評估不了的候選**(日線太少,或數據有缺口)。

最後一根日線落後超過一個交易日的候選,在進 ladder 之前就丟棄:它已經停止交易(被收購、退市),不丟的話最後幾根日線會被當成上市首日。

| 閘門                   | 美股             | 港股             | 生效條件(美股)         | 生效條件(港股) |
| ---------------------- | ---------------- | ---------------- | ---------------------- | -------------- |
| 歷史長度               | —                | ≥ 20 個交易日    | —                      | 始終           |
| 市值                   | ≥ $300M          | ≥ HK$300M        | 始終                   | 始終           |
| 價格                   | ≥ $10            | ≥ HK$50          | 始終                   | 始終           |
| 日均量 / Dollar Volume | ≥ 500K / ≥ $100M | ≥ 1M / ≥ HK$100M | 首日起,按已有日線     | ≥ 20 天        |
| ADR%                   | ≥ 4.0%           | ≥ 4.0%           | 首日起,按已有日線     | ≥ 20 天        |
| 4 週漲幅               | > 20%            | > 20%            | 21–63 天               | < 64 天        |
| 站上 SMA50             | ✓                | ✓                | ≥ 50 天                | ≥ 50 天        |
| RS 3M                  | ≥ 90(對 SPY)     | ≥ 90(對 HSI)     | ≥ 64 天                | ≥ 64 天        |
| 站上 SMA200            | ✓                | ✓                | ≥ 200 天               | ≥ 200 天       |

- **頭 20 天(美股):** 只過基本門檻。這時還算不出 4 週漲幅,也不看漲跌——首日收在開盤價下方照樣入選。`us-eod` 運行時 Yahoo 還沒有首日日線的話,用 Futu 快照拼一根。
- **方向閘:** 歷史還不夠算 3M RS 的新股(美股 21–63 天,港股不足 64 天),要求 4 週漲幅嚴格大於 20%(`ipo_min_perf_4w`,美股在 `[settings]`、港股在 `[hk_settings]`;刪掉該鍵即關閉)。港股上市恰好 20 天時算不出 4 週漲幅,當天不輸出。
- **只出一次:** 獨立 master `eod_seen_IPO.txt`。所以後面幾道閘實際只管「頭 20 天沒達標」的票。常規分組不受影響——新股通過了 Longs 篩選照舊進它的分組。
- 美股候選的 3M 分數用它自己的 K 線在本地計算,再排進雲端表的 `raw_score` 分佈裡取百分位。
- 長線篩選丟下來的票如果出現在 12M RS 表裡(至少 120 根日線),不算新股,不進候選(只是 yfinance 臨時缺數據)。
- 配置:候選池在 `[us_ipo]`,門檻在 `[settings]`。輸出:`<date>_IPO.txt`,Futu 分組 `IPO`。

### EOD Repeat

已在跨日 master 裡、**今天又命中事件組**(TheSetup / EarningsGap / HighVolume / GapUp / TopGainers)的老票,彙總到 `<date>_Repeat.txt` 供複查。NewHigh52W 與 Leaders 不算——它們是持續狀態,會天天重複命中。對 master 只讀;各組自己的文件仍保持"只出新票"的含義。Futu/TV 映射默認註釋掉(要先手建 `Repeat` 分組)。配置:`[eod_repeat]`。

### ETF 強度排名

每天一份行業 / 主題輪動視圖:一份 68 隻的固定 ETF 名單(美股行業與主題),按相對 SPY 的強度排名,同時看 3 個月、6 個月、12 個月三個週期。成品是一個網頁,每個美股收盤後自動更新:

**<https://ericxue92.github.io/momentum-scanner/>**

名單是用來看板塊強度的,不是拿來交易的,所以每一行按**持倉純度**挑選,基金規模和成交量不作為標準。

#### 頁面:兩張表

頁面回答兩個問題:哪些 ETF 一直領先,哪些今天最強。下面的示例取自 2026-12-10 收盤。

**持續走強**(左)數的是近 63 個交易日(約 3 個月)裡,3M 和 6M 名次**同時**在前 10 的天數,天數多的排前面。長期領先但短暫回調、已被當日排名甩下的品種,在這裡仍排在前面。這張表固定用 3M 和 6M,不隨右邊的週期切換變化。

| 排名 | ETF                    | 天數 | 今天名次 3M / 6M | 近 10 日升降(3M 名次) | 狀態   |
| ---: | ---------------------- | ---: | :--------------: | :-------------------: | ------ |
|    1 | **BUG** 網絡安全       |   52 |      1 / 1       |          ▲11          | 領先中 |
|    2 | **WCLD** 雲軟件 (SaaS) |   42 |      12 / 4      |          ▲15          | 回升中 |
|    3 | **XLV** 醫療保健       |   40 |      5 / 3       |           =           | 領先中 |
|    7 | **IBIT** 比特幣        |   29 |     63 / 59      |          ▼12          | 回落中 |
|    – | **SHLD** 國防科技      |    0 |      3 / 20      |          ▲26          | 有潛力 |

狀態看今天的名次和 3M 名次近 10 個交易日的變化,按下表從上到下取第一條符合的:

| 狀態       | 判定                                                    | 頁面上     |
| ---------- | ------------------------------------------------------- | ---------- |
| **領先中** | 今天 3M 和 6M 名次都在前 10                             | 整行淺綠底 |
| **有潛力** | 未領先,但 3M 名次已進前 10,且近 10 個交易日上升 ≥ 15 位——或 3M 和 6M 名次都還在前 10 之外,但 3M 名次近 10 個交易日上升超過 20 位 | 整行淺藍底 |
| **回升中** | 未領先,3M 名次近 10 個交易日上升 ≥ 3 位                 | —          |
| **回落中** | 未領先,3M 名次近 10 個交易日下降 ≥ 3 位                 | —          |
| **走平**   | 未領先,3M 名次近 10 個交易日變化不到 3 位               | —          |

- 天數同時畫成一條細的進度條(滿格 63 天);天數相同時,今天 3M 與 6M 名次之和小的排前面。
- 近 63 個交易日沒有一天同時進前 10 的 ETF 單獨列在表尾,不排名,其中只有「有潛力」會標狀態——剛衝上來的品種 6M 名次往往還沒跟上,所以天數常常是 0(上表的 SHLD)。
- 點一行,右邊的當日排名會跳到並高亮同一隻 ETF。

**當日排名**(右)按所選週期的 RS 從強到弱排。週期在表頭切換:`3 個月 RS`(預設)、`6 個月 RS`、`12 個月 RS`,瀏覽器會記住選擇。

| 排名 | 較前日 | ETF                         |  RS |   超額 | 名次 3M / 6M / 12M |
| ---: | :----: | --------------------------- | --: | -----: | :----------------: |
|    1 |   –    | **BUG** 網絡安全            |  99 | +29.4% |     1 / 1 / 1      |
|    2 |   –    | **IBB** 生物科技 (市值加權) |  97 | +12.6% |     2 / 2 / 3      |
|    3 |   ▲1   | **SHLD** 國防科技           |  96 | +12.2% |    3 / 20 / 26     |

- **RS** 是 0–99 的評分,99 最強:把名單裡的 ETF 按超額排隊得出,只在這份名單內比較,不是全市場排名——所以 RS ≥ 90 的始終只有六七隻。
- **超額** = ETF 的加權漲幅 − SPY 的加權漲幅,正數就是跑贏 SPY。
- **名次 3M / 6M / 12M** 把三個週期的名次並排放,一眼看出是只有短期強,還是長短期都強(上表的 SHLD:3M 第 3,6M 和 12M 都在 20 名上下)。
- 每隻 ETF 下面還有最多兩行:前十大持倉,以及 `3M強:`(簡體視圖寫作 `3M强:`)——主要美股持倉裡近 3 個月最強的幾隻,從強到弱。沒有內容的那一行不顯示。
- 表裡有兩條分隔線:「RS 90 以下」和「第 21 名之後」。

頁面上的其他部分:

- **怎麼看這個頁面:** 標題下面一個預設收起的面板,裡面是 RS 和超額的定義、三條公式、每個狀態的判定規則、回算的交易日數和頁面生成日期。
- **數據日期:** 頁面開頭寫作「數據截至 `<date>` 美股收市,共 N 隻 ETF」。
- **語言:** 右上角 `EN | 简体 | 繁體` 切換,預設英文,瀏覽器會記住選擇。英文 ETF 名來自 `[etf_rs.names_en]`;英文持倉由唯一的 `[etf_rs.holdings]` 表經 `[etf_rs.terms_en]` 詞表轉出;繁體由 OpenCC(`s2hk`)轉換。
- **加權方式標籤(目前關閉):** `[etf_rs.weighting]` 給每隻 ETF 標了加權方式;只有 `[etf_rs].show_weighting = true` 時頁面才在代碼後面顯示小標籤(預設 `false`)。

#### 三個週期怎麼算

三個週期是同一種算法,只是回看的長度不同:越近的漲幅權重越大,ETF 和 SPY 各算一遍加權漲幅,相減就是超額,再按超額在名單內排出名次和 RS。`R21` 是近 21 個交易日的漲幅,其餘類推。

| 週期      | 加權漲幅                                   | 最少日線 | 用在哪                                 |
| --------- | ------------------------------------------ | -------: | -------------------------------------- |
| 3M(短期)  | `0.4·R21 + 0.3·R42 + 0.3·R63`              |    64 根 | 頁面、`3M强:` 一行、龍頭名單           |
| 6M(中期)  | `0.4·R42 + 0.3·R84 + 0.3·R126`             |   127 根 | 只在頁面上                             |
| 12M(長期) | `0.4·R63 + 0.2·R126 + 0.2·R189 + 0.2·R252` |   253 根 | 只在頁面上                             |

- 3M 與個股的 3M RS 是同一條公式,12M 用的是個股 12M 表的季度權重。6M 和 12M 只在頁面上有,不進任何檔案或篩選。
- 日線不夠的 ETF 在那個週期沒有名次。不足 64 根(上市不滿約三個月)的完全不進排名,運行日誌會列出,所以頁面上的 ETF 可能比名單少。
- **歷史是回算的:** 每次運行拉 2 年日線,用同一批 K 線重算每個歷史交易日的分數(頁面保留約 250 個交易日,無狀態檔案),兩張表都由這份歷史在頁面裡算出。回算按當前名單和復權價,過去某天可能與當天頁面上看到的排名差一兩位。
- **同名即同一品種:** 中文名完全相同的 ticker 只顯示最強的一隻(當前名單裡沒有重名的);被隱藏的會列在日誌裡。

#### 何時更新

- **線上:** GitHub Actions 工作流(`etf_rs_page.yml`)在雲端用與本地相同的代碼生成頁面,並部署到 GitHub Pages。觸發時機有三個:美股 RS 雲端任務結束後、`run_eod.sh` 末尾、以及一條備用 cron。某次沒產出頁面時,線上保留上一次的頁面。
- **本地:** 每次 `us-eod` 末尾的 soft 步驟(失敗不影響 EOD),也可用 `--mode etf-rs` 單獨重跑。寫出頁面的本地副本,並更新龍頭累積名單(名單有變化才重寫;路徑見[輸出文件](#輸出文件))。帶日期的 3M 排名文本自 2026-12-17 起不再生成——頁面上是同一份排名;`[etf_rs].write_txt = true` 可恢復。

#### 維護名單

新增一隻 ETF 要在四張表裡各加一行:

| 表                   | 寫什麼                                                                                     |
| -------------------- | ------------------------------------------------------------------------------------------ |
| `[etf_rs.tickers]`   | `TICKER = "中文名"`,頁面中文視圖(和排名檔案)用的名字                                       |
| `[etf_rs.holdings]`  | 靜態、手工維護的前十大持倉;不走 API 刷新;沒配的票不顯示持倉段                              |
| `[etf_rs.names_en]`  | 頁面用的英文名                                                                             |
| `[etf_rs.weighting]` | 加權方式,`等权` / `市值加权` / `规则加权` / `主动管理` / `单一资产` 五選一(表裡用簡體原文) |

持倉行裡出現新的中文片段時,還要在 `[etf_rs.terms_en]` 補一條。有測試直接讀實際的 `config.toml`,缺 `names_en`、`weighting` 或 `terms_en` 任何一行都會失敗。

### 美股 Morning Gap

每天 11 次掃描:**盤前** −20/−10/−5 分鐘 → `MorningGapPre{20,10,5}.txt`;**開盤後** +1/+2 分鐘和 +5…+30 分鐘 → `MorningGap{1,2,5..30}.txt`。每次掃描各寫各的快照;沒掃到就不寫文件。不過 RS 閘。

**Phase 1 — Futu 快照 discovery**(NASDAQ / NYSE / AMEX 普通股):

| 過濾       | 閾值                                          |
| ---------- | --------------------------------------------- |
| 市值、價格 | ≥ $300M、≥ $10                                |
| Gap(盤前)  | `pre_change_rate` ≥ 3%,且盤前有成交           |
| Gap(開盤後)  | `(last_price − prev_close) / prev_close` ≥ 3% |

**Phase 2 — yfinance + Futu 成交量:**

| 過濾                | 閾值                                                                 | 盤前 | 開盤後 |
| ------------------- | -------------------------------------------------------------------- | ---- | ---- |
| 20 日均量           | ≥ 500K 股/天                                                         | ✓    | ✓    |
| 盤前成交量          | Futu `pre_volume` ≥ 5% × 20 日均量(gap ≥ 10% 時為 2%)——剔除薄盤假 gap | ✓    | —    |
| Dollar Volume       | ≥ $100M;gap ≥ 10% 時 ≥ $20M                                          | ✓    | ✓    |
| ADR%                | ≥ 4.0%(與 EOD 一致);gap ≥ 10% 時 ≥ 3.5%                              | ✓    | ✓    |
| SMA50 / SMA200 趨勢 | **實時價**站上兩條均線;gap ≥ 10% 只豁免 SMA50——SMA200 永不豁免       | ✓    | ✓    |
| 盤中累計量          | 09:30 ET 起的累計成交量 ≥ 20 日均量 × 已開盤分鐘 ÷ 390 × 2(`cumulative_volume_pace`):+1 分鐘要 0.5%,+5 分鐘要 2.6%,+30 分鐘要 15.4% | —    | ✓    |

- 均線始終用已完成的日線計算;只有比較基準用實時價。
- **日線每隻票每天只下載一次**(`output/state/gap_daily_bars_{US,HK}_<date>.pkl`):用日線算出來的東西開盤前就定了,所以每次掃描只向 Yahoo 要當天還沒見過的新名字。實時價和成交量每次都取自 Futu,不緩存。`cache_daily_bars = false` 可關閉緩存。
- 已完成日線只有 50–199 根的新股還沒有 SMA200,只按 SMA50 過閘,gap 豁免對它無效;不足 50 根直接丟棄。
- 需要 FutuOpenD 在線並有美股 Lv1 行情——沒有 Finviz 兜底。
- 配置:`[morning_gap]`,只影響美股 Morning Gap(`adr_days` 繼承自 `[settings]`)。

## 港股篩選器

方法與美股一致,閾值用 HKD,universe = HKEX 主板。輸出為 TradingView 的 `HKEX:NNN` 格式,去掉前導零。

### 港股基線

5 個長線組共用(`[hk_settings]`):

| 閘門                 | 閾值                                             | 說明                     |
| -------------------- | ------------------------------------------------ | ------------------------ |
| 市值                 | ≥ HK$300M                                        | 取自 Futu 快照           |
| 日均量               | ≥ 1M 股/天(20 日)                                |                          |
| Dollar Volume        | ≥ HK$100M(20 日)                                 |                          |
| ADR%                 | ≥ 4.0%                                           | 與美股一致               |
| 價格                 | ≥ HK$50                                          |                          |
| 站上 SMA50 與 SMA200 | 兩條都要                                         |                          |
| RS(對 HSI)           | 事件組 **12M ≥ 85**; Leaders / RS 組 **3M ≥ 90** | 與美股的分工一致         |

### 港股長線組

按優先級排序:每隻 ticker 每天最多進第 1–4 組中的一個。HK RS 不參與去重——弱市裡再次列出強勢股正是它的用意。

| 優先級 | 分組           | 額外閘門                                                            |
| ------ | -------------- | ------------------------------------------------------------------- |
| 1      | HK EarningsGap | 日漲幅 ≥ 3% + Rel Vol ≥ 3(用形態代替——港股沒有財報日曆)             |
| 2      | HK HighVolume  | Rel Vol ≥ 3                                                         |
| 3      | HK GapUp       | 日漲幅 ≥ 3%                                                         |
| 4      | HK Leaders     | 任一:4 週 +30% / 13 週 +50% / 26 週 +100% / YTD +100% / 52 週 +150% |
| 5      | HK RS          | 當日收漲;**僅當 HSI 當日跌 ≥ 1.0% 時才運行**(`hsi_rs_trigger`)      |

- **日漲幅**指收盤價相對前一日收盤價的漲幅(配置鍵 `min_gap_percent`),不是開盤缺口。
- **數據:** metrics frame 與 RS 表從雲端拉取(`data/hk_metrics/`、`data/hk_rs/`)。metrics frame 取不到時回退到本地 yfinance 抓取;RS 表取不到(往回找 ≤ 3 天仍沒有)時 RS 閘放行。
- **數據日規則:** 雲端 metrics(約 19:00 HKT 發布)用的總是已定稿的收盤。回退到本地抓取且早於 20:00 的運行,會裁掉當天未走完的 bar,並跳過 HSI 觸發的 RS 組。週末補跑映射到上週五。
- **OpenD:** 市值和 HSI 觸發來自 Futu。OpenD 不在線時 HK RS 組不運行;通過價格和 dollar volume 門檻的票改用 yfinance 取市值——較慢,超過 400 隻則不兜底,且只在 metrics frame 來自雲端時才有這一步。完全拿不到市值時,所有長線組和 IPO 名單都會為空,日誌會明確寫出。

### 港股 Shorts

結構與美股 Shorts 相同,閾值為 HKD:RS 3M ≥ 90(對 HSI)、價格高於 SMA20 20%+ 且站上 SMA50、市值 ≥ HK$50M、日均量 ≥ 1M 股/天、dollar volume ≥ HK$50M、ADR% ≥ 4.0%、漲幅按市值分級 50% / 200% / 300%(≥ HK$10B / HK$2B–10B / HK$50M–2B)、連續上漲 ≥ 3 天。沒有價格下限。配置:`[hk_shorts]`。

### 港股 IPO

日線收盤數不足 253 根的主板 ticker(不夠算 12M RS)。閘門和閾值見[美股 IPO](#美股-ipo)表裡的港股兩列。歷史 ≥ 64 天卻不在雲端 3M 表裡的票會被丟棄。獨立 master `eod_seen_HKIPO.txt`;輸出 `<date>_IPO.txt`,Futu 分組 `HKIPO`。

### 港股 Morning Gap

僅開盤後(Futu 沒有港股盤前數據):09:30 HKT 開盤後 +1 / +2 / +5 / +10 / +15 / +20 / +30 分鐘共 7 次掃描 → `HKMorningGap{1..30}.txt`;掃出的票同時進 TradingView 的 `🔥GappersToday` 列表(見 TradingView 同步)。Gap ≥ 3%,市值、價格、均量、dollar volume、ADR% 的門檻與港股基線相同。實時價趨勢閘、SMA50 豁免、ADR% 3.5% 旁路和累計量閘都與美股相同(累計量按港股全天 330 分鐘折算);沒有 dollar volume 旁路。Futu 的成交量快照取不到時,名單不過累計量閘直接寫出。配置:`[hk_morning_gap]`。

## RS 數據

### 雲端 RS 表

| 表       | 公式                                               | 基準 | 發佈位置                                                                            |
| -------- | -------------------------------------------------- | ---- | ----------------------------------------------------------------------------------- |
| 美股 12M | `0.4·P3 + 0.2·P6 + 0.2·P9 + 0.2·P12`               | SPY  | `data/us_rs_12m/<date>.csv`(GitHub Actions,與 3M 同一任務)                         |
| 美股 3M  | `0.4·R21 + 0.3·R42 + 0.3·R63`,universe 約 5,800 隻 | SPY  | `data/us_rs_3m/<date>.csv`(GitHub Actions)                                          |
| 港股     | 兩條公式都算,在港股主板內部排名                    | HSI  | `data/hk_rs/<date>.csv`(GitHub Actions)                                             |

本地流水線只拉取這些 CSV(緩存在 `output/state/`,拉不到就回退最多 3 天)。GitHub 自帶的 cron 不可靠,所以由 launchd 在每次 EOD 之前主動觸發 workflow——見[自動化](#自動化)。

**美股 12M 表:**

- **來源:** 與 3M 表由同一個雲端任務計算,只下載一次約 18 個月的日線(`us_rs_12m.py`,公式來自 Fred6725/rs-log)。文件按*運行*日期命名,`Session` 列記錄收盤價所屬的交易日。
- **發佈條件:** SPY 的最新 K 線是最近一個已收盤交易日,且重拉一次後缺這根 K 線的不超過已下載股票的 10%;否則兩張美股表都不發佈,`us-eod` 使用前一份文件。
- **新鮮度等待:** 表的 `Session` 落後於最近已收盤交易日時,`us-eod` 每 5 分鐘重拉一次、最多等 120 分鐘,之後帶 WARNING 用舊表過閘。之後手動重跑會拿到新表。
- **影響:** 只有 Longs 事件組過 12M 閘,所以舊的 12M 表只影響 RS 85 線附近的票。當天沒發佈時 3M 表同樣是上一個交易日的,而且不會等它:Leaders、條件 RS 組、Shorts 和 IPO 按上一交易日的排名過閘。

### RS-line 標註

美股 3M 表和港股表的 CSV 還帶 `rs_below_ma` / `rs_days_below_ma` / `rs_frac_below_ma` 三列:TraderLion 式 **RS line**(價 ÷ 基準)與它自己的 EMA21 的比較。EOD 日誌會標註 RS line 位於這條均線下方的長線側入選票。**僅寫日誌**——不影響 `.txt` 輸出和去重。配置:`[rs_line]`。

### RS-line 審計與每日 Top 10

`uv run main.py --mode rs-line-audit [--market us|hk|both] [--dry-run|--yes]` 按 RS line 的 EMA21 近 5 個交易日的變化給跨日 master 裡的每隻票打分,把報告和 `_drop` / `_keep_ranked` sidecar 寫到 `output/rs-audit/`。

- **裁剪是手動的:** 這個變化低於 −0.5%、且 5 日漲幅不到 1 倍 ADR% 的票列為待裁(`[rs_line]` 的 `tolerance`、`adr_mult`)。命令會先詢問 y/N,確認後才把要裁的票從 `eod_seen_{US,HK}.txt` 移除(先備份為 `.bak.<stamp>`),被裁的票日後可重新入選。`--yes` 跳過詢問;`--dry-run` 絕不動 master。
- **每日 Top 10:** 每個 EOD wrapper 都以 soft 步驟追加跑一次 `--dry-run` 審計,把 RS line 上升最快的 `[rs_line].top_n`(10)隻票寫到 `output/TV/US/rs_us_<date>.txt`(可直接導入 TradingView)和 `output/hk_rs_<date>.txt`。為空、或 master 裡有 K 線的票不足一半時不寫;同日重跑直接覆蓋。

## 去重與裁剪

1. **Longs 內部**——靠前的組優先(`TheSetup > EarningsGap > NewHigh52W > HighVolume > GapUp > TopGainers`)。
2. **跨組**——Longs 優先於 Leaders(港股:`EarningsGap > HighVolume > GapUp > Leaders`)。
3. **跨日 master**——`output/state/eod_seen_{US,HK,IPO,HKIPO}.txt`。每隻票只在首次出現時輸出一次,之後的運行只出**新**票。各市場互相獨立。刪除該文件即重置。

**不參與任何去重**(要的就是重複檢出):Shorts、Wedge Drop / EMA Crossback、條件 RS 組、Morning Gap,以及排名快照(ETF、RS Top 10)。

有兩個裁剪器會把走弱的票移出 master,讓它們日後可以重新入選;兩者都會先備份:

- **SMA50 自動裁剪(美股)**——每次 `us-eod` 一開始運行。配置:`[sma50_prune]`。
  - 移除:最近 2 個已完成交易日都收在 SMA50 下方,**且**最新收盤低於前一日收盤。線下反彈的票保留。
  - 保留:數據缺失、歷史太短、序列陳舊(停牌)的票;yfinance 整體失敗就跳過裁剪。唯一的例外是確認退市——連續 ≥ 10 個交易日沒有新 bar,且再次下載確認——會被移除,只記日誌。
  - 輸出:當天被移除的票寫入 `output/TV/US/<date>_SMA50Pruned.txt`;同日重跑會合併進去。
- **RS-line 審計(美股與港股)**——手動,見[上文](#rs-line-審計與每日-top-10)。

**EMA20 首次跌破名單(美股,只讀):** `us-eod` 在 SMA50 裁剪之前,把 master 裡今天首次收在 EMA20 下方(前一日收盤還在線上)的票寫入 `output/TV/US/<date>_EMA20Break.txt`。同日重跑直接覆蓋;只保留最新 3 份。它從不改動 master。配置:`[ema20_break]`。

**master 的行序:** 每次 `us-eod` / `hk-eod` 會把 `eod_seen_US.txt` / `eod_seen_HK.txt` 按 **3M RS 從強到弱**重排,沒有分數的票排在最後。行序只為方便查看——去重把文件當集合讀。3M 表拉不到時不重排,當次有新票加入的話文件會停在字母序。IPO / HKIPO 的 master 保持字母序。

再次命中事件組的美股老票另行彙總在 [EOD Repeat](#eod-repeat)。

## 輸出文件

```
output/
├── TV/                        # 逗號分隔,用於 TradingView "Import list..."
│   ├── US/<date>_{TheSetup,EarningsGap,HighVolume,GapUp,NewHigh52W,TopGainers,Leaders,RS,Shorts,WedgeDropSetup,WedgeDrop,EMACrossback,IPO,Repeat}.txt
│   ├── US/<date>_{MorningGapPre{20,10,5},MorningGap{1,2,5..30}}.txt
│   ├── US/<date>_ETF_rs_3m.txt   # ETF 強度排名——給人看的,不是導入列表;預設不寫([etf_rs].write_txt)
│   ├── US/ETF_rs_leaders.txt     # 龍頭累積名單(不帶日期的主表,逗號分隔);<date>_ETF_rs_new.txt / <date>_ETF_rs_pruned.txt 為當天新增 / 移除
│   ├── US/<date>_SMA50Pruned.txt   # 當天被 SMA50 自動裁剪移出 master 的票
│   ├── US/<date>_EMA20Break.txt    # master 裡今天首次收在 EMA20 下方的票
│   ├── US/rs_us_<date>.txt    # 每日 RS 最強 Top 10 (美股)
│   └── HK/<date>_{EarningsGap,HighVolume,GapUp,Leaders,RS,Shorts,IPO,HKMorningGap{1..30}}.txt
├── Webull/{US,HK}/<date>_*.txt   # 換行分隔的鏡像,用於 Webull "Upload as File"
├── hk_rs_<date>.txt           # 每日 RS 最強 Top 10 (港股)
├── rs-audit/                  # rs-line 審計報告 + _drop / _keep_ranked sidecar
├── Reports/                   # HTML: ETF/etf_rs_trend.html (每次 us-eod 覆蓋); PostMarket/<date>_us.html (手動運行); PreMarket/<date>_us_premarket.html (僅在啟用 catalyst 報告時)
├── state/                     # eod_seen_* master、RS / metrics 緩存、Morning Gap 當日 seen 與日線緩存、EDGAR 緩存
└── launchd_*.log              # 各定時任務的日誌
```

- **只有帶日期的文件**——沒有 "latest" 副本。掃描結果為空就**不寫文件**,重跑也絕不刪除之前的文件;0 結果的掃描以當天的日誌為準。
- **Ticker 格式**——美股:不帶交易所前綴的代碼(`AAPL`、`WMT`)。港股:`HKEX:NNN`,**不帶前導零**(`HKEX:700`、`HKEX:9988`)——TradingView 會靜默拒絕 `HKEX:0700`。
- **Webull** 必須換行分隔;它的上傳功能會靜默截斷逗號列表。只鏡像各掃描的自選列表——ETF、SMA50Pruned、EMA20Break 和 RS Top 10 這幾類文件沒有鏡像。
- **導入**——TradingView:Watchlist → "Import list..." → 選 `output/TV/` 下的文件。Webull:Watchlist → "Upload as File" → 選 `output/Webull/` 下的對應文件。
- **保留期**(自動清理,軟失敗):TV / Webull 和 rs-audit 5 天(EMA20Break 另外最多只留最新 3 份) · RS Top 10 快照 4 天 · Reports 7 天 · state 緩存 2–8 天。永不清理:master(`eod_seen_*`、`ETF_rs_leaders.txt`)、ETF 頁面(每次原地覆蓋)、`ntfy_last_seen.txt`、`edgar_cache/` 和日誌(每個 wrapper 在新一天第一次運行時清空自己的日誌)。

## 同步與通知

### Futu 同步

**目前已關閉**(`[futu].sync_watchlists = false`):掃描不再往 Futu 分組裡加票,分組裡已有的票不動。改回 `true` 即恢復——不要用 `enabled = false` 來關,它還會關掉掃描要用的 Futu 資料(市值、美股上市日期、美股開盤後的成交量快照)。

開啟時,每寫完一個在 `[futu.groups]` 裡有映射的名單就觸發一次。軟失敗:出錯只記 warning,絕不阻塞 `.txt` 輸出;空結果絕不清空分組。

1. 啟動 [FutuOpenD](https://openapi.futunn.com/futu-api-doc/intro/intro.html) 並登錄(默認 `127.0.0.1:11111`)。
2. 在 Futu 客戶端裡手動建好 18 個自定義分組(API 不能新建分組):
   - 美股:`TheSetup`、`EarningsGap`、`HighVolume`、`GapUp`、`NewHigh52W`、`TopGainers`、`Leaders`、`Shorts`、`RS`、`IPO`
   - 港股:`HKShorts`、`HKEarningsGap`、`HKHighVolume`、`HKGapUp`、`HKLeaders`、`HKRS`、`HKIPO`、`HKMorningGap`
   - 可選:`Repeat`、`WedgeDropSetup`、`WedgeDrop`、`EMACrossback`——建好後在 `[futu.groups]` 裡取消對應行的註釋

這 18 個分組都是 append-only——滿了就在客戶端手動清空(Futu 上限:500/組,活躍交易戶 2,000);可選的 4 個則每次運行替換成當次的票。美股 Morning Gap 的票同步進 `EarningsGap`。

### TradingView 同步

走 TradingView 的非官方 REST API,用你的 `sessionid` cookie 認證:環境變量 `TV_SESSIONID` / `TV_SESSIONID_SIGN`,或 `~/.config/momentum-scanner/tv_cookie.json`。定時的 morning-gap 任務不讀 `.env`,它們用的 cookie 必須放在 `tv_cookie.json`。軟失敗約定同 Futu。配置:`[tv_sync]`。

**目前只開了一個列表:** `only_lists = ["🔥GappersToday"]` 是白名單,`[tv_sync.lists]` 裡其餘映射一律跳過——否則帳號裡自己維護的同名 `Leaders` / `IPO` 列表會被掃描結果寫進去。要同步別的列表:先在 TradingView 手動建好(名字區分大小寫、一字不差),再把它加進 `only_lists`(留空 = 同步全部映射);找不到的列表會告警並跳過。

`🔥GappersToday` 放的是最近一個時段的 Morning Gap 票,美股或港股:

- **替換式同步:** 每次掃描同步的是該市場當天各次掃描(美股盤前 + 開盤後;港股開盤後)的並集。
- **兩個市場互相替換:** 早上港股第一次掃出票時清掉前一晚的美股票,晚上美股第一次掃出票時清掉早上的港股票;某個時段沒掃出票則列表保持原樣。
- **按 ETF 分組(美股時段):** 列表按 section 寫入,每隻 ETF(ETF RS 名單裡的)一個 section——`BUG 网络安全`,下面是屬於它的票——按 ETF 的 3M 強度從上到下排。一隻股票在多隻 ETF 裡時歸最強的那隻;不在任何 ETF 前 25 大持倉裡的放進末尾的 `OTHER`。港股時段仍是平鋪列表。股票 → ETF 的歸屬表(`output/state/etf_sections.json`)由每天的美股 EOD 重寫;`etf_section_lists = []` 可關掉分組。
- **手動加進去的票留不住:** 下一次同步會把它移除。
- **失敗處理:** 同步緊跟在 ntfy 推送之後執行;失敗會重試一次,仍失敗則發一條高優先級 ntfy(每個市場每天一次)——通常是 cookie 過期。只是刪除舊票失敗的話只記日誌,下一次掃描會再試。

### TradingView 指標

逐個查看導入的 watchlist 時配套使用的圖表指標,代碼和說明見 [`docs/tradingview/adaptive_ma_pack_alerts.md`](docs/tradingview/adaptive_ma_pack_alerts.md)(Pine Script v6,疊加在 K 線上)。把代碼塊粘貼到 TradingView 的 Pine Editor 並添加到圖表即可。

- **自適應均線組**——EMA 5 / 10 / 20 和 SMA 50 / 200 跟隨圖表週期(日 / 週 / 月),日內圖上顯示日線的值;15m / 30m / 65m 圖上額外畫真實的 65 分鐘 EMA 20。
- **收盤確認提醒**(30m / 65m 圖)——K 線收盤從下往上站回日線 EMA20、前日低點、前週低點或前日高點(含影線跌破後收回);每條線每天最多提醒一次。
- **實時提醒**(任意日內週期)——價格盤中從下往上穿過前日低點 / 前週低點 / 前日高點 / 昨日的日線 EMA20,不等收盤;預設每條線每天最多提醒 3 次。
- **價位線**——前日低點 / 高點和前週低點延伸到右側並標註價格;所有提醒可選"只在 Gap Down 當天觸發"。
- **RVOL(t)**——開盤以來的累計成交量 ÷ 過去 20 天同一分鐘的平均累計量,顯示在右下角。

建一條 "Any alert() function call" 提醒即可覆蓋全部 8 個條件;想分開建的話,文件裡的表格列出了每個條件對應的頻率設置。

### ntfy 推送

啟用 `[notify]`,把 topic 寫進 `.env`(`NTFY_TOPIC=<一長串隨機字符>`),並在 [ntfy](https://ntfy.sh) app 裡訂閱它;Mac 上另有一個常駐 launchd 訂閱器把同一 topic 橋接到 macOS 通知中心。

> **不要提交 topic。** 本倉庫是公開的,知道 topic 名的人既能讀到告警,也能推假消息。`config.toml` 裡保持 `ntfy_topic = ""`:那裡填的值只有 Python 發出的通知會用,訂閱器和 shell 腳本的告警只讀 `.env`,兩邊會對不上。改了 topic 之後要重啟訂閱器:`launchctl kickstart -k gui/$(id -u)/com.xue.finviz-to-tv.ntfy-subscriber`。

| 通知                       | 觸發時機                                                                                               |
| -------------------------- | ------------------------------------------------------------------------------------------------------ |
| 新 gapper                  | Morning Gap 掃描發現當天更早的掃描裡沒出現過的票(推送失敗時,下一次掃描會重推)                          |
| **PROMOTED**(高優先級)     | 盤前 gapper 首次通過開盤後累計量閘                                                                       |
| **SKIPPED**(高優先級)      | Morning Gap 掃描因網絡始終沒起來而退出                                                                 |
| **EOD 被終止**(高優先級)   | EOD 運行超過時限,被 watchdog 終止                                                                     |
| **RS workflow 失敗**(高優先級) | launchd 觸發不了雲端 RS workflow,或那次雲端運行失敗 / 被取消——會自動重新觸發,並再推一條說明結果。結果無法確認、或重試成功時按普通優先級推 |
| **OpenD 不在線**(高優先級) | EOD 或窗口內的 Morning Gap 掃描開始時連不上 Futu OpenD;每天只推一次                                    |
| **電量低**(高優先級)       | 計劃內的運行開始時用電池供電且電量低於 20%(開著蓋子單純用電池跑沒問題,不推);每天只推一次            |
| 掃描延遲                   | 一次運行被系統睡眠凍結 ≥ 3 分鐘(每次運行只在開頭檢查一次)——用電池且合蓋時,所有計劃內掃描都會停住,直到開蓋或接上電源 |
| **Finviz 異常**(高優先級)  | 美股 EOD 的 Finviz 篩選全部返回 0 行,或某個 filter code 被拒絕;每天只推一次                           |
| **TV 同步失敗**(高優先級)  | `🔥GappersToday` 同步重試一次後仍失敗;每個市場每天只推一次                                             |
| Catalyst Report Ready      | 盤前 catalyst 報告寫完(僅當該報告啟用時)                                                               |

## LLM 報告

> **每日 LLM 自動生成自 2026-09-17 起已關閉。** `run_eod.sh` 裡的報告步驟已註釋掉,`[morning_gap_catalyst].enabled = false`。CANSLIM 報告仍可手動運行;catalyst 報告要先把開關打開。

### CANSLIM 報告

`uv run main.py --mode report --market us [--date YYYY-MM-DD]` 讀取某一天長線側的 `.txt` 文件(不帶 `--date` 時取最近一個有文件的日期;不含 Shorts、Repeat 與 Morning Gap),按分組優先級最多取 30 隻,生成自包含的 `output/Reports/PostMarket/<date>_us.html`。`--market hk` 同樣可用。

- **結構化字段:** EPS / 營收及 YoY 軌跡優先取 SEC EDGAR companyfacts(yfinance 兜底);市值、ROE、機構持倉、財報日取自 yfinance;RS 百分位取自本地 RS 表。
- **證據包預取**(`[report.evidence]`):先為每隻票抓好 yfinance 新聞 / 分析師共識 / 財報日曆和近期 EDGAR 公告,然後**只調一次不帶工具的 LLM**;證據不足時才允許聯網搜索。
- **語言:** 數據字段用英文,定性分析用簡體中文。
- **軟失敗:** 缺 key 就跳過報告;`.txt` 輸出不受影響。

| 後端(`[report] backend`)   | 聯網搜索          | 默認模型                                           | Key(`.env`)                                                                   |
| -------------------------- | ----------------- | -------------------------------------------------- | ----------------------------------------------------------------------------- |
| `deepseek`(出廠默認)       | Tavily            | `deepseek-v4-pro`                                  | `DEEPSEEK_API_KEY` + `TAVILY_API_KEY`                                         |
| `anthropic`                | 原生 `web_search` | `claude-sonnet-4-6`                                | `ANTHROPIC_API_KEY`                                                           |
| `kimi` / `glm` / `minimax` | Tavily            | `kimi-k2-turbo-preview` / `glm-4.6` / `MiniMax-M2` | `MOONSHOT_API_KEY` / `ZHIPUAI_API_KEY` / `MINIMAX_API_KEY` + `TAVILY_API_KEY` |

所有後端都走 Anthropic SDK(非 Anthropic 廠商經各自的 Anthropic 兼容端點)。把 `.env.example` 複製為 `.env` 填入 key。

### 盤前 catalyst 報告

啟用時(`[morning_gap_catalyst]`),盤前掃描發現新的美股 gapper 就會拉起一個**獨立子進程**——絕不阻塞掃描本身——固定使用 DeepSeek + Tavily,且只讀該次掃描的 JSON 快照。輸出:`output/Reports/PreMarket/<date>_us_premarket.html`,在 −20/−10/−5 三次掃描間持續重渲染,寫完後推送 "Catalyst Report Ready" ntfy 通知。

## 自動化

macOS launchd + pmset;時間均為 HKT。plist 源文件在 `scripts/`,安裝到 `~/Library/LaunchAgents/`;只有 `schedule-wakes` 裝到 `/Library/LaunchDaemons/`。

| 任務             | 觸發                                  | 運行                            | Plist(`com.xue.finviz-to-tv.*`) |
| ---------------- | ------------------------------------- | ------------------------------- | ------------------------------- |
| 美股 EOD         | 週二至週六 10:00                      | `scripts/run_eod.sh`            | `plist`                         |
| 港股 EOD         | 週一至週五 20:00                      | `scripts/run_hk_eod.sh`         | `hk-eod.plist`                  |
| 美股 Morning Gap | 每週 110 條(11 個 offset × EDT/EST)   | `scripts/run_morning_gap.sh`    | `morning-gap.plist`             |
| 港股 Morning Gap | 週一至週五 × 7 個 offset(09:31–10:00) | `scripts/run_hk_morning_gap.sh` | `hk-morning-gap.plist`          |
| 美股 RS 觸發     | 週二至週六 08:45                      | `gh workflow run`               | `us-rs-3m-trigger.plist`        |
| 港股 RS 觸發     | 週一至週五 18:45                      | `gh workflow run`               | `hk-rs-trigger.plist`           |
| ntfy 訂閱器      | 常駐(KeepAlive)                       | ntfy → 通知中心                 | `ntfy-subscriber.plist`         |
| 喚醒重排         | 週日 18:00 及開機時(root)             | `schedule_morning_gap_wakes.py` | `schedule-wakes.plist`          |

- 每個 EOD wrapper 在 watchdog 下跑掃描(美股 150 分鐘,足夠覆蓋 12M 表最長 120 分鐘的新鮮度等待加一次完整運行;港股 45 分鐘),再以 soft 步驟跑 `--dry-run` rs-line 審計。美股 wrapper 最後還會觸發 ETF 頁面重建。退出碼只反映 EOD 掃描。
- Morning Gap **每次觸發都自檢時間窗口,窗口外乾淨退出**,所以多觸發或漏喚醒都無害。休市日同樣直接退出(`skip_closed_days`):美股查內建的 NYSE 日曆,港股查 Futu 交易日曆;日曆查不到時照常掃描。半日市照常掃;臨時休市識別不了。
- 運行開始前有一道網絡閘,等待(最多 300 秒)該模式要用的主機:morning-gap 探測 Yahoo,`hk-eod` 探測 GitHub raw + Yahoo,`us-eod` 再加 finviz.com。
- **代理:** launchd 任務不繼承任何代理變量,所以掃描和 RS 觸發的 wrapper 自己設置(`scripts/lib/proxy_env.sh`),前提是本機代理端口在監聽——默認 `http://127.0.0.1:7897`;在 `.env` 裡寫 `SCANNER_PROXY` 可換地址,留空則關閉。代理沒開時照舊直連,並記一條 warning。網絡閘也經同一個代理探測。ntfy 訂閱器不走代理。
- RS 觸發器在每次 EOD 之前主動觸發雲端 workflow,因為 GitHub 自己的 cron 可能晚幾小時甚至直接不跑;重複運行無害。運行失敗會自動重新觸發(美股最多 5 次、港股 3 次,間隔 15 分鐘)並推 ntfy 告警;始終拿不到新表時,EOD 用前一份表過閘。
- 10:00 在美股收盤(EDT 與 EST)之後,也晚於 08:45 的雲端任務(約 10 分鐘);20:00 距港股收盤留了 4 小時讓數據穩定。

**安裝**——plist 和 wrapper 腳本裡寫死了 `/Users/xue/momentum-scanner`、`/Users/xue/.local/bin/uv`,以及 Homebrew 裝在 `/opt/homebrew/bin` 下的 `gh` 和 `ntfy`;換機器要先改這些路徑,fork 的話還要改倉庫名 `EricXue92/momentum-scanner`:`trigger_rs_workflow.sh`、`run_eod.sh`,以及下載 `data/` 的地址(`rs_rating.py`、`us_rs_3m.py`、`hk_rs.py`、`hk_metrics.py`、`us_short_setups.py`)。`gh` 需已登入(RS 觸發和 ETF 頁面重建都靠它)。

```bash
# 用戶級任務: EOD、Morning Gap、RS 觸發器、ntfy 訂閱器
for p in scripts/com.xue.finviz-to-tv*.plist; do
  case "$p" in *schedule-wakes*) continue ;; esac
  cp "$p" ~/Library/LaunchAgents/
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/"$(basename "$p")"
done

# root 守護進程: 立即並在每週日為除美股 EOD 外的所有任務排好喚醒
D=/Library/LaunchDaemons/com.xue.finviz-to-tv.schedule-wakes.plist
sudo cp scripts/com.xue.finviz-to-tv.schedule-wakes.plist "$D"
sudo chown root:wheel "$D"
sudo launchctl bootstrap system "$D"

# 美股 EOD 的喚醒
sudo pmset repeat wakeorpoweron TWRFS 09:59:00
```

## 配置

所有過濾條件、閾值、分組映射和 ETF 名單都在 [`config.toml`](config.toml);API key 和 ntfy topic(`NTFY_TOPIC`)放在 `.env`(已 gitignore,參見 `.env.example`)。架構說明與不變量:[`CLAUDE.md`](CLAUDE.md)。

## 依賴

Python ≥ 3.12 — [finviz](https://github.com/mariostoev/finviz)、[yfinance](https://github.com/ranaroussi/yfinance)、[futu-api](https://pypi.org/project/futu-api/)、[curl-cffi](https://pypi.org/project/curl-cffi/)、[openpyxl](https://openpyxl.readthedocs.io/)、[anthropic](https://pypi.org/project/anthropic/)(報告)、[httpx](https://www.python-httpx.org/)(Tavily + TV 同步)、[markdown](https://pypi.org/project/Markdown/)(報告)、[opencc](https://pypi.org/project/opencc-python-reimplemented/)(ETF 頁面的繁體)。開發:pytest + pytest-asyncio。

## 參考資料

這裡只列出了一些關鍵資源,並不完整——還有不少參考過的材料沒有列出。

**書籍:**

- _How to Make Money in Stocks_ — William O'Neil(CANSLIM 與 IBD RS 體系的源頭)
- _Victory in Stock Trading: Strategy and Tactics of the 2020 U.S. Investing Champion_ — Oliver Kell
- _Trade Like a Stock Market Wizard_ — Mark Minervini
- _Think & Trade Like a Champion_ — Mark Minervini
- _A Complete Guide to Volume Price Analysis_ — Anna Coulling
- _The Power of Japanese Candlestick Charts_ — Fred K.H. Tam
- _The Trader's Handbook: Winning Habits and Routines of Successful Traders_ — Richard Moglen, Nick Schmidt, et al.
- _Market Wizards: The Next Generation: The World's Top Young Traders Reveal How They Beat the Market_ — Jack D. Schwager, George F. Coyle

**網站與頻道:**

- [Qullamaggie](https://qullamaggie.com/)
- [TraderLion](https://traderlion.com/)
- [Stockbee](https://stockbee.biz/)
- [Investor's Business Daily](https://www.youtube.com/@investorsbusinessdaily)(YouTuber)
- [Real Simple Ariel](https://www.youtube.com/@RealSimpleAriel)(YouTuber)
- [TheOneLanceB](https://www.youtube.com/@TheOneLanceB)(YouTuber)
- [TA Plot](https://www.youtube.com/@TAPlot)(YouTuber)
- [SMB Capital](https://www.youtube.com/@smbcapital)(YouTuber)
- [Qullamaggie](https://www.youtube.com/@Qullamaggie)(YouTuber)

**YouTube 影片:**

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
