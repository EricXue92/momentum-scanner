# 美股 IPO 名单首日入选 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 近一年上市的美股, 第一次满足基本门槛的那天 (最早是上市首日) 进 `<date>_IPO.txt`。

**Architecture:** 候选池从「长线筛选里 yfinance 评估不了的票」扩成三路并集: 原有的 `ipo_drops`、Futu `listing_date` 近一年的票、一次 Finviz `ipodate_prevyear` 筛选。`us_ipo.py` 的 ladder 去掉「至少 20 根」这一关, 基本门槛按已有日线计算; Yahoo 还没有首日日线时用 Futu 快照拼一根。`main.py` 里的 IPO 段抽成一个可测的软步骤 `_us_ipo_kept`。

**Tech Stack:** Python 3.12, pandas, futu-api (OpenD), yfinance, pytest。

**Spec:** `docs/superpowers/specs/2026-12-24-us-ipo-first-day-design.md`

## Global Constraints

- 门槛读 `[settings]`, 不复制: `min_market_cap` 300_000_000、`min_price` 20.0、`min_avg_volume` 500_000、`min_dollar_volume` 100_000_000、`min_adr_percent` 4.0、`ipo_min_perf_4w` 20.0、`min_rs_percentile_3m` 90。
- 港股 IPO (`hk_eod.filter_hk_ipo_candidates`) 一行不改, `tests/test_hk_eod.py` 必须原样通过。
- 常规分组、Morning Gap、`ipo_drops` 在各过滤函数里的收集逻辑不改。
- Finviz 调用只走 `main.run_screener`。
- IPO 步骤整体软失败: 任何异常只记 WARNING, 不向上抛。
- 输出文件名、Webull 镜像、同步 key (`ipo`)、`eod_seen_IPO.txt` 的写入方式不变。
- 测试不触网、不连 OpenD、不往 `output/` 写文件; yfinance 假数据要模拟运行时形状。
- 在新分支 `feat/us-ipo-first-day` 上做; 工作区里未提交的三份 README 改动属于上一项工作, 开工前先单独提交 (`docs(readme): accuracy pass against code and config`)。
- 全量测试命令: `uv run pytest tests/ -q`。

## Review Focus

1. **日线里成交量 / 收盘是 NaN** (Yahoo 收盘后数小时内常见): 算不出门槛的票必须被丢弃, 不能因为 `NaN < floor` 为假而放行。→ Task 1。
2. **Futu 代码带后缀** (`US.KACQ.U`、`US.BRK.B`): Yahoo 代码不同, 抓不到日线; 不能让它靠快照那一根日线混进名单。→ Task 2。
3. **快照字段是 `"N/A"` 字符串或 0** (上市了但还没成交): 不拼日线、不报错。→ Task 2。
4. **us-eod 在盘中手动跑**: 当天未走完的日线和盘中快照都不能用来判定。→ Task 3、Task 4。
5. **`listing_date` 异常** (`1970-01-01`、空串、未来日期): 不进候选。→ Task 2。

---

### Task 1: ladder 按已有日线判定, 去掉 20 根门槛

**Files:**
- Modify: `us_ipo.py` (`_build_ipo_metrics`, `filter_us_ipo_candidates`, 模块与函数 docstring)
- Test: `tests/test_us_ipo.py`

**Interfaces:**
- Produces: `filter_us_ipo_candidates(klines, finviz_caps, rs_table_3m_full, spy_kline, settings, candidates=None) -> tuple[list[str], dict[str, int]]` —— 签名与 drop 桶的键不变; 行为变化见下。

规则 (n = `len(df)`):
- `_build_ipo_metrics`: n ≥ 1 就出一行 (原来 n < 2 跳过)。`avg_vol_20d`、`avg_dollar_vol_20d`、`adr_pct` 取最近 `min(n, 20)` 根。`perf_4w` 仍是 n ≤ 20 时 NaN; `sma50` / `sma200` 不变。
- `filter_us_ipo_candidates`:
  - `drops['min_history']` 只收空帧 (`df is None or df.empty`)。
  - `avg_vol_20d` / `avg_dollar_vol_20d` / `adr_pct` 为 NaN 时**丢弃**, 分别计入 `avg_vol` / `dvol` / `adr` (原来 NaN 放行)。
  - 方向闸只在 `21 <= n < 64` 时生效; n ≤ 20 不看 `perf_4w`。
  - 其余 (cap、price、SMA50、SMA200、3M RS) 不变。

- [ ] **Step 1: 改写与新规则冲突的旧测试, 并加新测试**

旧测试里断言「不足 20 根被丢 / 指标为 NaN / 单行被跳过 / 20 行因 `perf_4w` NaN 被丢」的, 改成新规则下的期望 (`test_build_ipo_metrics_short_history_returns_nans`、`test_build_ipo_metrics_skips_single_row`、`test_filter_drops_when_history_below_20_days`、`test_filter_direction_gate_below_64_days` 的参数表)。新增:

```python
ANT_DAY1 = dict(closes=[97.17], highs=[115.10], lows=[92.72], volumes=[857_312_300.0])


def test_build_ipo_metrics_uses_available_bars_below_20():
    from us_ipo import _build_ipo_metrics
    kl = _make_kline([25.0] * 5, volumes=[1e6, 2e6, 3e6, 4e6, 5e6])
    row = _build_ipo_metrics({"NEW": kl}, {"NEW": 1e9}).loc["NEW"]
    assert row["avg_vol_20d"] == 3e6
    assert row["avg_dollar_vol_20d"] == 75e6
    assert row["adr_pct"] == pytest.approx(4.0)   # _make_kline: high/low = close ±2%
    assert math.isnan(row["perf_4w"]) and math.isnan(row["sma50"])


def test_filter_keeps_first_day_listing():
    from us_ipo import filter_us_ipo_candidates
    kept, drops = filter_us_ipo_candidates(
        {"ANT": _make_kline(**ANT_DAY1)}, {"ANT": 3.5e11}, None, None, _us_settings_default())
    assert kept == ["ANT"] and sum(drops.values()) == 0


@pytest.mark.parametrize("kline_kw, cap, bucket", [
    (dict(closes=[8.0]), 1e9, "price"),                                  # 测试用的 min_price 是 10
    (dict(closes=[30.0], volumes=[300_000.0]), 1e9, "avg_vol"),
    (dict(closes=[25.0], volumes=[2_000_000.0]), 1e9, "dvol"),           # $50M
    (dict(closes=[100.0], highs=[101.0], lows=[100.0], volumes=[5e6]), 1e9, "adr"),
    (dict(closes=[100.0], highs=[110.0], lows=[95.0], volumes=[5e6]), None, "cap"),
    (dict(closes=[100.0], highs=[110.0], lows=[95.0], volumes=[float("nan")]), 1e9, "avg_vol"),  # Review Focus 1
])
def test_filter_first_day_floors(kline_kw, cap, bucket):
    from us_ipo import filter_us_ipo_candidates
    caps = {} if cap is None else {"X": cap}
    kept, drops = filter_us_ipo_candidates(
        {"X": _make_kline(**kline_kw)}, caps, None, None, _us_settings_default())
    assert kept == [] and drops[bucket] == 1


def test_filter_direction_gate_starts_at_21_rows():
    from us_ipo import filter_us_ipo_candidates
    settings = {**_us_settings_default(), "ipo_min_perf_4w": 20.0}   # 默认 fixture 没开方向闸

    def falling(n):                                       # n 行, 每天跌 1; H/L 放宽到 ±5% 避开 ADR 边界
        closes = [100.0 - i for i in range(n)]
        return _make_kline(closes, highs=[c * 1.05 for c in closes],
                           lows=[c * 0.95 for c in closes], volumes=[5e6] * n)

    kept, _ = filter_us_ipo_candidates({"A": falling(20)}, {"A": 1e9}, None, None, settings)
    assert kept == ["A"]                                  # 20 行: 算不出 perf_4w, 不过方向闸
    kept, drops = filter_us_ipo_candidates({"B": falling(21)}, {"B": 1e9}, None, None, settings)
    assert kept == [] and drops["perf_4w"] == 1           # 21 行: perf_4w = -20%


def test_filter_empty_frame_counts_as_min_history():
    from us_ipo import filter_us_ipo_candidates
    kept, drops = filter_us_ipo_candidates(
        {"E": _make_kline([])}, {"E": 1e9}, None, None, _us_settings_default())
    assert kept == [] and drops["min_history"] == 1
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_us_ipo.py -q`
Expected: 新增 / 改写的用例 FAIL, 其余 PASS。

- [ ] **Step 3: 按上面的规则改 `_build_ipo_metrics` 和 `filter_us_ipo_candidates`**, 同步更新两处 docstring 和模块 docstring (候选不再只是 yfinance 丢弃的票; 首日即可入选)。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest tests/test_us_ipo.py tests/test_hk_eod.py -q`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add us_ipo.py tests/test_us_ipo.py
git commit -m "feat(us-ipo): ladder judges on the bars so far, 20-bar floor removed"
```

---

### Task 2: Futu 近一年上市的候选

**Files:**
- Modify: `futu_sync.py` (新增 `IpoListing`、`discover_us_recent_listings`, 放在 `discover_morning_gap_candidates` 之后)
- Test: `tests/test_us_ipo_listings.py` (新建; Futu 的假对象照 `tests/test_morning_gap_sma.py` 里 `_FakeSnapshotCtx` 的做法)

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class IpoListing:
    listing_date: date
    market_cap: float | None            # USD; 快照没有 / 为 0 → None
    session_bar: dict[str, float] | None  # {"open","high","low","close","volume"}; 没成交或字段无效 → None

def discover_us_recent_listings(
    max_age_days: int, min_market_cap: float, min_price: float,
    exchanges: list[str], today: date,
    host: str = "127.0.0.1", port: int = 11111,
) -> dict[str, IpoListing] | None: ...
```

行为:
1. `get_stock_basicinfo(market=US, stock_type=STOCK)`; 保留 `exchange_type in exchanges`、`delisting == False`、`today - max_age_days <= listing_date <= today` 的行。`listing_date` 是 `YYYY-MM-DD` 字符串, 解析失败的行跳过。
2. 代码去掉 `US.` 前缀后**含 `.` 的跳过** (unit / 股份类别, Yahoo 代码不同), INFO 记一次跳过数。
3. `get_market_snapshot` 每批 400; 任一批失败 → 返回 `None`。
4. 保留 `last_price >= min_price` 且 (市值未知 或 市值 `>= min_market_cap`) 的票。市值 = `total_market_val`, 无效或 ≤ 0 记为未知 (`market_cap=None`, 留给 Finviz 市值补)。
5. `session_bar`: `open_price` / `high_price` / `low_price` / `last_price` 都是 > 0 的数且 `volume` > 0 时才有, `close` 取 `last_price`; 否则 `None`。
6. 键是不带前缀的代码 (`"ANT"`)。futu 未安装、OpenD 不通、接口报错 → WARNING 一条, 返回 `None`。

- [ ] **Step 1: 写失败测试** —— `tests/test_us_ipo_listings.py`, 用一个 basicinfo 帧 + 一个 snapshot 帧覆盖:

```python
TODAY = date(2026, 11, 20)
# basicinfo 行: (code, exchange_type, delisting, listing_date)
#   US.ANT   US_NASDAQ False 2026-11-19   → 入选
#   US.OLD   US_NYSE   False 2025-11-19   → 超过 365 天, 排除
#   US.EDGE  US_NYSE   False 2025-11-20   → 恰好 365 天, 入选
#   US.FUT   US_NYSE   False 2026-11-25   → 未来日期, 排除
#   US.NTZ   US_NYSE   False 1970-01-01   → 排除
#   US.BAD   US_NYSE   False ""           → 排除
#   US.GONE  US_NYSE   True  2026-10-01   → 已退市, 排除
#   US.PINK  US_PINK   False 2026-10-01   → 交易所不在名单, 排除
#   US.KACQ.U US_NYSE  False 2026-11-10   → 代码带 '.', 排除
#   US.CHEAP US_NYSE   False 2026-10-01   → last_price 12, 排除
#   US.TINY  US_NYSE   False 2026-10-01   → 市值 1e8, 排除
#   US.NOCAP US_NYSE   False 2026-10-01   → total_market_val 0, 入选且 market_cap is None
#   US.IDLE  US_NYSE   False 2026-11-19   → open/high/low 为 "N/A", volume 0, 入选且 session_bar is None

def test_recent_listings_selection(monkeypatch):
    out = discover_us_recent_listings(365, 300_000_000, 20.0, EXCH, TODAY)
    assert sorted(out) == ["ANT", "EDGE", "IDLE", "NOCAP"]
    ant = out["ANT"]
    assert ant.listing_date == date(2026, 11, 19) and ant.market_cap == 3.5e11
    assert ant.session_bar == {"open": 111.50, "high": 115.10, "low": 92.72,
                               "close": 97.17, "volume": 857_312_300.0}
    assert out["NOCAP"].market_cap is None
    assert out["IDLE"].session_bar is None

def test_recent_listings_snapshot_only_for_date_matches(monkeypatch):
    # 传给 get_market_snapshot 的代码里没有 OLD / FUT / NTZ / BAD / GONE / PINK / KACQ.U
    ...

def test_recent_listings_none_when_opend_down(monkeypatch): ...      # _opend_reachable → False
def test_recent_listings_none_when_snapshot_fails(monkeypatch): ...  # ret != RET_OK
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_us_ipo_listings.py -q`
Expected: FAIL (`ImportError: cannot import name 'discover_us_recent_listings'`)。

- [ ] **Step 3: 在 `futu_sync.py` 实现 `IpoListing` 和 `discover_us_recent_listings`** —— 连接、探活、关闭的写法照 `discover_morning_gap_candidates`。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest tests/test_us_ipo_listings.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add futu_sync.py tests/test_us_ipo_listings.py
git commit -m "feat(futu): discover_us_recent_listings — US names listed within N days"
```

---

### Task 3: 盘中裁剪与首日快照日线

**Files:**
- Modify: `us_ipo.py` (新增两个纯函数)
- Test: `tests/test_us_ipo.py`

**Interfaces:**
- Consumes: Task 2 的 `IpoListing` (只读它的 `listing_date`、`session_bar` 属性, `us_ipo.py` 不 import `futu_sync`)。
- Produces:

```python
def trim_open_session(klines: dict[str, pd.DataFrame], today_et: date) -> None:
    """就地删掉每个帧里 time_key 的日期 == today_et 的行 (盘中未走完的日线)。"""

def apply_first_day_bars(klines: dict[str, pd.DataFrame], listings: dict | None,
                         session: date | None) -> list[str]:
    """Yahoo 还没有首日日线时, 用 Futu 快照拼一根。返回被补上的代码 (升序)。"""
```

`apply_first_day_bars` 只在三个条件同时成立时补: 该票在 `klines` 里不存在或是空帧; `session is not None` 且 `listing.listing_date == session`; `listing.session_bar` 不是 `None`。补上的帧是一行, 列与 `fetch_us_klines_yf(include_ohlcv=True)` 一致 (`time_key, open, high, low, close, volume`), `time_key = pd.Timestamp(session)`。`listings` 为 `None` → 返回 `[]`。

- [ ] **Step 1: 写失败测试**

```python
class _L:  # 鸭子类型的 IpoListing
    def __init__(self, d, bar): self.listing_date, self.session_bar = d, bar

BAR = {"open": 111.50, "high": 115.10, "low": 92.72, "close": 97.17, "volume": 857_312_300.0}
S = date(2026, 11, 19)


def test_apply_first_day_bars_fills_missing_ticker():
    from us_ipo import apply_first_day_bars, filter_us_ipo_candidates
    klines = {}
    assert apply_first_day_bars(klines, {"ANT": _L(S, BAR)}, S) == ["ANT"]
    assert list(klines["ANT"].columns) == ["time_key", "open", "high", "low", "close", "volume"]
    assert len(klines["ANT"]) == 1 and klines["ANT"]["time_key"].iloc[0] == pd.Timestamp(S)
    kept, _ = filter_us_ipo_candidates(klines, {"ANT": 3.5e11}, None, None, _us_settings_default())
    assert kept == ["ANT"]


@pytest.mark.parametrize("klines, listing, session", [
    ({"ANT": _make_kline([97.17])}, _L(S, BAR), S),      # Yahoo 已有日线 → 不动
    ({}, _L(date(2026, 11, 12), BAR), S),                # 不是首日
    ({}, _L(S, None), S),                                # 快照没成交
    ({}, _L(S, BAR), None),                              # 交易日历不可用
])
def test_apply_first_day_bars_leaves_alone(klines, listing, session):
    from us_ipo import apply_first_day_bars
    before = {k: v.copy() for k, v in klines.items()}
    assert apply_first_day_bars(klines, {"ANT": listing}, session) == []
    assert klines.keys() == before.keys()


def test_trim_open_session_drops_only_today():
    from us_ipo import trim_open_session
    kl = _make_kline([10.0, 11.0, 12.0])                 # 最后一根 = 2026-05-21
    klines = {"A": kl}
    trim_open_session(klines, date(2026, 5, 21))
    assert len(klines["A"]) == 2 and klines["A"]["close"].iloc[-1] == 11.0
    trim_open_session(klines, date(2026, 5, 22))         # 当天没有日线 → 不变
    assert len(klines["A"]) == 2
```

- [ ] **Step 2: 跑测试确认失败** —— `uv run pytest tests/test_us_ipo.py -q -k "first_day_bars or trim_open"`; Expected: FAIL (`ImportError`)。
- [ ] **Step 3: 在 `us_ipo.py` 实现这两个函数。**
- [ ] **Step 4: 跑测试确认通过** —— `uv run pytest tests/test_us_ipo.py -q`; Expected: PASS。
- [ ] **Step 5: Commit**

```bash
git add us_ipo.py tests/test_us_ipo.py
git commit -m "feat(us-ipo): first-day bar from the Futu snapshot, open-session trim"
```

---

### Task 4: `main._us_ipo_kept` + `[us_ipo]` 配置 + 接线

**Files:**
- Modify: `main.py` (新增 `_us_ipo_kept`; us-eod 里 `# IPO` 那段从守卫到 `filter_us_ipo_candidates` 的部分换成对它的调用; import 加 `discover_us_recent_listings`)
- Modify: `config.toml` (新增 `[us_ipo]`, 放在 `[us_short_setups]` 之前; 更新 `[settings]` 里 `ipo_min_perf_4w` 上方那段注释)
- Test: `tests/test_us_ipo_pipeline.py` (新建)

**Interfaces:**
- Consumes: Task 1 的 `filter_us_ipo_candidates`; Task 2 的 `discover_us_recent_listings` / `IpoListing`; Task 3 的 `trim_open_session` / `apply_first_day_bars`; 现有的 `run_screener(filters, signal=None, capture_caps=None)`、`get_market_caps_futu(tickers, "US", host, port)`、`us_rs_3m.fetch_us_klines_yf`、`us_rs_3m._fetch_spy_kline`、`us_rs_12m.expected_session()`。
- Produces:

```python
def _us_ipo_kept(
    config: dict, settings: dict, ipo_drops: set[str], finviz_caps: dict[str, float],
    rs_table, rs_table_3m, *, today_et: date, market_open: bool, session: date | None,
) -> list[str]:
    """美股 IPO 名单当天通过 ladder 的代码 (未做跨日去重)。软失败: 出错返回 []。"""
```

配置:

```toml
[us_ipo]
enabled = true                 # 删掉 / false = 只剩 ipo_drops 这一路 (2026-12-24 之前的行为)
max_listing_age_days = 365
exchanges = ["US_NASDAQ", "US_NYSE", "US_AMEX"]
filters = ["ind_stocksonly", "ipodate_prevyear", "sh_price_o20", "cap_smallover"]
```

`_us_ipo_kept` 的步骤:
1. `ipo_drops` 里出现在 `rs_table` 的票移除 (现有守卫, 日志原样)。**只作用于这一路。**
2. `[us_ipo].enabled` 为真时取另外两路, 各自 try / except 成 WARNING:
   - `[futu].enabled` 为真 → `discover_us_recent_listings(max_listing_age_days, settings 的 min_market_cap, settings 的 min_price, exchanges, today_et, host, port)`; `None` → 记 WARNING, 当作空。
   - `filters` 非空 → `run_screener(filters, capture_caps=finviz_caps)`。
3. 候选 = 三路并集, 升序。为空 → 返回 `[]`。
4. 市值: 先 Finviz (`finviz_caps`); Futu 的覆盖它 —— `listings` 里 `market_cap` 非 `None` 的, 加上对其余候选调一次 `get_market_caps_futu` 的结果 (`None` 当作空)。
5. `fetch_us_klines_yf(候选, period="1y", batch_size=500, include_ohlcv=True)`; `market_open` 为真 → `trim_open_session(klines, today_et)`, 否则 → `apply_first_day_bars(klines, listings, session)` (补了哪些票记一条 INFO)。
6. SPY k 线与 `filter_us_ipo_candidates` 的调用同现有代码; `[IPO] N/M kept; drops=...` 和 `no_data` 的 WARNING 保留, 另加一条 INFO 写三路各有多少候选。

us-eod 里的调用点: `today_et` / `market_open` 用 `datetime.now(ET)` 按文件里现成的写法算 (`9 <= now_et.hour < 16 and now_et.weekday() < 5`); `session` = `us_rs_12m.expected_session()`, 抛异常则 `None`。之后的 `_dedup_seen` / `write_watchlist` / `_write_webull` / `_futu_sync` / `_tv_sync` 不动。

- [ ] **Step 1: 写失败测试** —— `tests/test_us_ipo_pipeline.py`。用 `monkeypatch.setattr(main, ...)` 替换 `discover_us_recent_listings`、`run_screener`、`get_market_caps_futu`, 用 `monkeypatch.setattr(us_rs_3m, ...)` 替换 `fetch_us_klines_yf`、`_fetch_spy_kline`; `CFG = {"futu": {"enabled": True}, "us_ipo": {"enabled": True, "max_listing_age_days": 365, "exchanges": [...], "filters": ["ind_stocksonly", "ipodate_prevyear"]}}`, `SETTINGS` 用上面 Global Constraints 的值。

```python
def test_first_day_listing_kept_from_snapshot_bar(patched):
    # Futu: ANT 2026-11-19 上市, 带 BAR, 市值 3.5e11; Yahoo 返回 {}
    kept = main._us_ipo_kept(CFG, SETTINGS, set(), {}, None, None,
                             today_et=date(2026, 11, 19), market_open=False, session=date(2026, 11, 19))
    assert kept == ["ANT"]

def test_snapshot_bar_not_used_while_market_open(patched):       # Review Focus 4
    kept = main._us_ipo_kept(..., market_open=True, session=date(2026, 11, 18))
    assert kept == []

def test_three_sources_are_unioned(patched):
    # ipo_drops={"AAA"}, Futu={"BBB"}, Finviz=["CCC"] → fetch_us_klines_yf 收到 ["AAA","BBB","CCC"]
    ...
    assert fetched == ["AAA", "BBB", "CCC"]

def test_futu_cap_overrides_finviz_cap(patched):
    # Finviz 说 X 市值 1e8 (不达标), Futu 说 5e9 → X 入选
    ...

def test_rs_table_guard_applies_to_drops_only(patched):
    # rs_table 里有 "OLD" (来自 ipo_drops) 和 "LST" (来自 Futu) → 只移除 OLD, LST 照常判定
    ...
    assert fetched == ["LST"]

def test_other_sources_failing_is_soft(patched):
    # discover_us_recent_listings → None, run_screener 抛 RuntimeError; ipo_drops 这一路照常
    ...
    assert kept == ["AAA"]

def test_pool_off_without_section(patched):
    # config 没有 [us_ipo] → discover / run_screener 一次都不调
    ...

def test_whole_step_is_soft(patched):
    # fetch_us_klines_yf 抛异常 → 返回 [], 不向上抛
    ...

def test_real_config_us_ipo_section():
    cfg = tomllib.loads(Path("config.toml").read_text(encoding="utf-8"))
    ipo = cfg["us_ipo"]
    assert ipo["enabled"] is True and ipo["max_listing_age_days"] == 365
    assert "ipodate_prevyear" in ipo["filters"] and "ind_stocksonly" in ipo["filters"]
    assert ipo["exchanges"] == cfg["morning_gap"]["exchanges"]
```

- [ ] **Step 2: 跑测试确认失败** —— `uv run pytest tests/test_us_ipo_pipeline.py -q`; Expected: FAIL (`AttributeError: module 'main' has no attribute '_us_ipo_kept'`, 配置用例 `KeyError: 'us_ipo'`)。
- [ ] **Step 3: 加 `[us_ipo]` 配置, 实现 `_us_ipo_kept`, 把 us-eod 里的 IPO 段改成调用它。**
- [ ] **Step 4: 跑全量测试** —— `uv run pytest tests/ -q`; Expected: 全部 PASS。
- [ ] **Step 5: Commit**

```bash
git add main.py config.toml tests/test_us_ipo_pipeline.py
git commit -m "feat(us-ipo): candidates from Futu listing dates + a Finviz IPO-date screen"
```

---

### Task 5: 真实数据空跑 + 文档

**Files:**
- Modify: `README.md`、`README.zh-CN.md`、`README.zh-TW.md` (美股 IPO 一节、ladder 表的「何时生效」列、港股 IPO 一节里引用美股 ladder 的那句)
- Modify: `CLAUDE.md` (RS gating 下 `Not gated: ... IPO:` 那一条)
- Modify: `docs/decisions.md` (新条目 `### 2026-12-24 — US IPO list never fired`)
- Modify: `.claude/rules/finviz.md` 无需改; `.claude/rules/futu.md` 在 Gotchas 里加一行 `discover_us_recent_listings`

- [ ] **Step 1: 真实数据空跑 (不写任何文件)**

需要 OpenD 在线。在 scratchpad 写一个临时脚本: 读 `config.toml`, 取今天的 3M RS 表 (us-eod 里现成的取法), 调 `main._us_ipo_kept(config, config["settings"], set(), {}, None, rs_table_3m, today_et=..., market_open=..., session=us_rs_12m.expected_session())`, 把日志级别设为 INFO。

Expected, 全部满足才算过:
- 日志里三路候选数都有, Futu 一路 > 0。
- `ANT` 在返回的名单里 (2026-12-24: 23 根已收盘日线, 4 周涨幅约 +57%)。
- 名单里没有 SPAC / unit (逐个看名字; Futu 名称含 `Acquisition` / `SPAC` / `Unit` 的应为 0)。
- 名单规模在几只到几十只之间。超过 60 只或为 0 → 停下来报告, 不要调门槛。

把名单和 drops 计数贴进最终汇报。

- [ ] **Step 2: 更新文档**, 每处只写改后的行为:
  - README 三语: 美股 IPO = 近一年上市 (Futu 上市日期 ∪ Finviz `ipodate_prevyear` ∪ 长线筛选里评估不了的票) 第一次通过 ladder 的那天进名单, 最早上市首日; ladder 表把美股列的 History 行改为「≥ 1 个交易日」, 均量 / dollar volume / ADR% 行的生效条件美股为「≥ 1 天 (按已有日线)」, 4 周涨幅行美股为「21–63 天」; 港股列不变; 去掉「这个名单通常是空的」。三份逐行对应。
  - `CLAUDE.md`: 说明美股 ladder 不再有 20 根门槛、n ≤ 20 不过方向闸, 港股仍是「NaN `perf_4w` 丢弃」; 候选三路; `→ decisions 2026-12-24`。
  - `docs/decisions.md`: 起因 (入口不足 20 根 vs ladder 至少 20 根, 名单从未出票; ANT 2026-11-19 上市未被 IPO 名单扫到)、改法、**在美股上推翻 2026-09-29 的 NaN-`perf_4w` 规则**、港股不改、Finviz 是否首日收录未验证所以以 Futu 为主。

- [ ] **Step 3: 校验三份 README 仍逐行对应、锚点有效**

Run: `uv run pytest tests/ -q && wc -l README.md README.zh-CN.md README.zh-TW.md`
Expected: 测试全过; 三个行数相同。

- [ ] **Step 4: Commit**

```bash
git add README.md README.zh-CN.md README.zh-TW.md CLAUDE.md docs/decisions.md .claude/rules/futu.md \
        docs/superpowers/specs/2026-12-24-us-ipo-first-day-design.md docs/superpowers/plans/2026-12-24-us-ipo-first-day.md
git commit -m "docs(us-ipo): first-day IPO list — README, CLAUDE.md, decisions"
```
