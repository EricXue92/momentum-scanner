# Wedge Drop / EMA Crossback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 云端每天算出美股 Wedge Drop / EMA Crossback 两个做空候选名单, us-eod 取回后写成按冲高幅度排序的 `.txt`。

**Architecture:** 新模块 `us_short_setups.py` 负责规则计算、CSV 读写和本地消费。云端 `compute_us_rs_3m_cloud.py` 在 RS 两张表写完后调用它, 复用同一次下载; 本地 `main.py` 在 us-eod 末尾调用它的软步骤。

**Tech Stack:** Python, pandas, pytest, GitHub Actions。不加新依赖。

**Spec:** `docs/superpowers/specs/2026-12-16-wedge-drop-crossback-design.md`

## Global Constraints

- 股价 > 20 (严格大于); ADR%(20) ≥ 4; 20 日均量 ≥ 500,000; `mean(Close × Volume, 20 日)` ≥ 50,000,000; 市值 ≥ 300,000,000 (只在本地判断)。
- EMA: `ewm(span=N, adjust=False)`; ATR: 14 日 True Range 简单平均; 少于 90 根日线跳过。
- RS 两张表的内容、发布条件和 job 退出码不得因本功能改变。
- 本地只接受 Session == `us_rs_12m.expected_session()` 的 CSV, 不退回旧数据。
- 不读写 `eod_seen_*`; 本步骤的任何失败不改变 us-eod 退出码。
- 现有 `[shorts]` 及其他扫描的成交额算法不变。
- 测试用 fake 必须与 `fetch_us_klines_yf` 的返回形状一致: `{ticker: DataFrame[time_key, open, high, low, close, volume]}`。
- 在分支 `feat/us-short-setups` 上提交; **push 和触发 workflow 前必须先问用户** (Task 5)。提交信息按会话要求带 Co-Authored-By。

## Review Focus

1. 停牌股的最后一根 K 线早于当前 Session → 不得把旧信号当成今天的 (Task 1)。
2. K 线缺列、含 NaN 或历史太短 → 跳过该股, 其余照算 (Task 1)。
3. 取回的 CSV 是错误页或格式损坏 → WARNING, 不写名单, 不抛异常 (Task 3)。
4. 同日重跑变成 0 命中 → 早先写出的 `.txt` 保留 (Task 3)。
5. Futu 只返回部分市值 → 只剔除确知低于门槛的, 其余保留 (Task 3)。

---

### Task 1: 规则计算

**Files:**
- Create: `us_short_setups.py`, `tests/test_us_short_setups.py`, `tests/fixtures/short_setups_ohlcv.csv`
- Modify: `config.toml` (紧接 `[shorts]` 段之后)

**Interfaces:**
- Produces:
  - `WEDGE = "wedge_drop"`, `CROSSBACK = "ema_crossback"`
  - `@dataclass(frozen=True) class SetupParams`, 字段名和默认值与下面的 config 键一致 (`enabled` 除外)
  - `is_enabled(config: dict) -> bool`: 缺少 `[us_short_setups]` 段时为 False
  - `params_from_config(config: dict) -> SetupParams`
  - `compute_short_setups(klines: dict[str, pd.DataFrame], session: date, params: SetupParams) -> pd.DataFrame`, 列为 `COLUMNS = ["ticker", "setup", "extension_pct", "close", "adr_pct", "dollar_volume", "tight_atr", "sma50_down", "gap_down"]`, 按 `extension_pct` 降序、再按 ticker 升序; 无命中时返回带这些列的空表

- [ ] **Step 1: 建分支, 提交 spec 和本计划**

```bash
git switch -c feat/us-short-setups
git add docs/superpowers/specs/2026-12-16-wedge-drop-crossback-design.md docs/superpowers/plans/2026-12-16-wedge-drop-crossback.md
git commit -m "docs: wedge drop / EMA crossback design and plan"
```

- [ ] **Step 2: 加配置**

```toml
# 美股做空候选 (Oliver Kell): Wedge Drop / EMA Crossback。云端计算 (GitHub Actions),
# 改数值要 push 后才影响下一次云端计算; enabled 和 min_market_cap 在本地即时生效。
[us_short_setups]
enabled = true
min_price = 20.0                  # 严格大于
min_adr_percent = 4.0
min_avg_volume = 500_000
min_dollar_volume = 50_000_000    # 近 20 日 收盘×成交量 的均值
min_market_cap = 300_000_000      # 本地用 Futu 判断; 查不到则保留
extension_min_pct = 10.0          # 近 extension_lookback 日收盘高出 EMA20 的最大幅度
extension_lookback = 20
crossback_wedge_lookback = 30     # 之前多少个交易日内须有 Wedge Drop
crossback_max_ema_gap_atr = 1.0
crossback_min_pos_atr = -0.5      # (收盘 − EMA20) / ATR
crossback_max_pos_atr = 0.2
crossback_drop_lookback = 40
crossback_min_drop_pct = 15.0
crossback_min_days_since_low = 3
crossback_max_retrace_pct = 50.0
crossback_max_rel_volume = 1.0    # 严格小于
gap_down_pct = 8.0                # 只记录, 不过滤
```

- [ ] **Step 3: 生成测试数据** (需要 Yahoo 可用; 避开 21:10–23:00 HKT 的盘前/盘后扫描)

```bash
uv run python - <<'E'
import yfinance as yf, pandas as pd
d = yf.download(["SNDK","INTC","PLTR"], start="2026-04-01", end="2026-10-31", group_by="ticker", auto_adjust=True, progress=False)
out = pd.concat([d[t].dropna().assign(ticker=t) for t in ("SNDK","INTC","PLTR")]).rename_axis("time_key").reset_index()
out.columns = [c.lower() for c in out.columns]
out[["ticker","time_key","open","high","low","close","volume"]].round(4).to_csv("tests/fixtures/short_setups_ohlcv.csv", index=False)
print(out.groupby("ticker").size())
E
```

Expected: 每只 148 行。

- [ ] **Step 4: 写失败的测试**

`_klines(until)` 读 fixture, 按日期截断, 返回 `fetch_us_klines_yf` 形状的 dict。`_hits(until, **override)` 用 `SetupParams(**override)` 计算, 返回 `{(ticker, setup)}`。

```python
P = SetupParams()

@pytest.mark.parametrize("day,hit", [
    ("2026-10-06", ("SNDK", WEDGE)), ("2026-10-06", ("INTC", WEDGE)),
    ("2026-10-30", ("PLTR", WEDGE)), ("2026-10-28", ("INTC", CROSSBACK)),
])
def test_known_examples(day, hit):
    assert hit in _hits(day)

def test_second_day_below_is_not_a_new_wedge_drop():
    assert ("SNDK", WEDGE) not in _hits("2026-10-07")

def test_break_without_lower_high_is_not_a_wedge_drop():
    assert ("PLTR", WEDGE) not in _hits("2026-10-16")   # 前 5 日就是最高点

# 实际值: SNDK 10-06 冲高 14.985; INTC 10-28 pos -0.460, gap 0.806, drop 33.577,
# 低点后 4 日, 收复 25.4%, 相对量 0.857; 此前的 Wedge Drop 在 14 个交易日前
@pytest.mark.parametrize("day,hit,ok,bad", [
    ("2026-10-06", ("SNDK", WEDGE), {"extension_min_pct": 14.9}, {"extension_min_pct": 15.1}),
    ("2026-10-06", ("SNDK", WEDGE), {"min_adr_percent": 4.9}, {"min_adr_percent": 5.1}),
    ("2026-10-06", ("SNDK", WEDGE), {"min_price": 207}, {"min_price": 208}),
    ("2026-10-06", ("SNDK", WEDGE), {"min_avg_volume": 69e6}, {"min_avg_volume": 70e6}),
    ("2026-10-06", ("SNDK", WEDGE), {"min_dollar_volume": 14.8e9}, {"min_dollar_volume": 15.0e9}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_min_pos_atr": -0.47}, {"crossback_min_pos_atr": -0.45}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_max_pos_atr": -0.45}, {"crossback_max_pos_atr": -0.47}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_max_ema_gap_atr": 0.82}, {"crossback_max_ema_gap_atr": 0.79}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_min_drop_pct": 33}, {"crossback_min_drop_pct": 34}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_min_days_since_low": 4}, {"crossback_min_days_since_low": 5}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_max_retrace_pct": 26}, {"crossback_max_retrace_pct": 25}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_max_rel_volume": 0.87}, {"crossback_max_rel_volume": 0.85}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_wedge_lookback": 14}, {"crossback_wedge_lookback": 13}),
])
def test_each_threshold_decides(day, hit, ok, bad):
    assert hit in _hits(day, **ok)
    assert hit not in _hits(day, **bad)

def test_price_floor_is_strict():
    close = float(_klines("2026-10-06")["SNDK"]["close"].iloc[-1])
    assert ("SNDK", WEDGE) not in _hits("2026-10-06", min_price=close)

def test_rows_sorted_by_extension_and_carry_the_notes():
    t = compute_short_setups(_klines("2026-10-06"), date(2026, 10, 6), P)
    assert list(t.columns) == COLUMNS
    assert list(t.ticker) == ["INTC", "SNDK"]            # 20.1 > 15.0
    assert t.set_index("ticker").loc["SNDK", "tight_atr"] == pytest.approx(0.90, abs=0.01)

def test_crossback_carries_its_wedge_drops_extension():
    t = compute_short_setups(_klines("2026-10-28"), date(2026, 10, 28), P)
    row = t[(t.ticker == "INTC") & (t.setup == CROSSBACK)].iloc[0]
    assert row.extension_pct == pytest.approx(20.14, abs=0.02)   # 不是当天的 7.15

def test_halted_ticker_is_skipped():
    assert compute_short_setups(_klines("2026-10-06"), date(2026, 10, 7), P).empty

def test_unusable_klines_do_not_cost_the_others():
    k = _klines("2026-10-06")
    k["CLOSEONLY"] = k["SNDK"][["time_key", "close"]]
    k["SHORT"] = k["SNDK"].tail(89)
    k["NONE"] = None
    gap = k["INTC"].copy(); gap.loc[gap.index[50], "high"] = float("nan"); k["INTC"] = gap
    assert set(compute_short_setups(k, date(2026, 10, 6), P).ticker) == {"SNDK", "INTC"}

def test_empty_result_keeps_the_columns():
    assert list(compute_short_setups({}, date(2026, 10, 6), P).columns) == COLUMNS

def test_config_section_matches_the_defaults():
    cfg = tomllib.loads((ROOT / "config.toml").read_text())
    assert is_enabled(cfg) and params_from_config(cfg) == P
    assert not is_enabled({})
```

- [ ] **Step 5: 确认失败**

Run: `uv run pytest tests/test_us_short_setups.py -v`
Expected: FAIL, `ModuleNotFoundError: us_short_setups`

- [ ] **Step 6: 实现 `us_short_setups.py` 的计算部分**

逐只处理: 去掉 OHLCV 任一列为 NaN 或 volume ≤ 0 的行; 最后一根日期 ≠ `session`、不足 90 根、缺列 → 跳过; 最后一天没过基础门槛 → 跳过 (先判断, 省时间)。单只抛异常只记 DEBUG 并跳过。核心算法与回测一致:

```python
e10, e20 = ewm(C, 10), ewm(C, 20);  sma50 = C.rolling(50).mean();  atr = TR.rolling(14).mean()
gate  = (C > min_price) & (V.rolling(20).mean() >= min_avg_volume) \
      & ((C * V).rolling(20).mean() >= min_dollar_volume) & (((H / L - 1).rolling(20).mean() * 100) >= min_adr_percent)
below = (C < e10) & (C < e20)
ext   = ((C / e20 - 1) * 100).rolling(extension_lookback).max()
wedge = gate & below & ~below.shift(fill_value=True) & (ext >= extension_min_pct) \
      & (H.shift(1).rolling(5).max() < H.shift(6).rolling(20).max())
tight = (C.shift(1).rolling(5).max() - C.shift(1).rolling(5).min()) / atr.shift(1)

# Crossback, 只算最后一天
prior = wedge.iloc[-(crossback_wedge_lookback + 1):-1]         # 不含今天; 冲高幅度取其中最近一次的 ext
ema_ok = e10 < e20 and e20 < e20[5 日前] and (e20 - e10) / atr <= crossback_max_ema_gap_atr
pos    = (C - e20) / atr                                       # 闭区间 [min_pos, max_pos]
win    = 最近 crossback_drop_lookback 根; hi = win 内最高 High 的首个位置; lo = hi 起到今天最低 Low 的首个位置
drop   = 100 * (1 - Low[lo] / High[hi]);  days = 今天 - lo
retr   = 100 * (C - Low[lo]) / (High[hi] - Low[lo])
relvol = mean(V / V.rolling(50).mean()) over (lo, 今天]
```

`sma50_down` = SMA50 低于 10 日前; `gap_down` = 近 40 日内有 `Open / 前收 − 1 ≤ −gap_down_pct%`。

- [ ] **Step 7: 确认通过**

Run: `uv run pytest tests/test_us_short_setups.py -v`
Expected: 全部 PASS

- [ ] **Step 8: 提交**

```bash
git add us_short_setups.py tests/test_us_short_setups.py tests/fixtures/short_setups_ohlcv.csv config.toml
git commit -m "feat(short-setups): wedge drop / EMA crossback rules"
```

---

### Task 2: 云端发布

**Files:**
- Modify: `us_short_setups.py`, `scripts/compute_us_rs_3m_cloud.py` (`_refresh_stale`, `main` 的第 3 步和第 8 步之后), `.github/workflows/update_us_rs_3m.yml`
- Create: `data/us_short_setups/README.md`
- Test: `tests/test_us_short_setups.py`, `tests/test_compute_us_rs_3m_cloud.py`

**Interfaces:**
- Consumes: Task 1 的 `compute_short_setups`, `is_enabled`, `params_from_config`, `COLUMNS`
- Produces:
  - `render_csv(table: pd.DataFrame, session: date) -> str`: 首行 `# session=YYYY-MM-DD`, 其后是标准 CSV
  - `parse_csv(text: str) -> tuple[date, pd.DataFrame]`: 首行不符或缺少 `COLUMNS` 中任一列时抛 `ValueError`
  - 云端脚本常量 `_DATA_DIR_SETUPS = _REPO_ROOT / "data" / "us_short_setups"`

- [ ] **Step 1: 写失败的测试**

`tests/test_us_short_setups.py`:

```python
@pytest.mark.parametrize("klines_day", ["2026-10-06", None])   # 有命中 / 0 命中
def test_csv_round_trip_keeps_session_and_rows(klines_day):
    d = date(2026, 10, 6)
    t = compute_short_setups(_klines(klines_day) if klines_day else {}, d, P)
    session, back = parse_csv(render_csv(t, d))
    assert session == d and list(back.columns) == COLUMNS and list(back.ticker) == list(t.ticker)

def test_ticker_named_NA_survives_the_round_trip():
    t = pd.DataFrame([["NA", WEDGE, 12.0, 30.0, 5.0, 6e7, 0.8, True, False]], columns=COLUMNS)
    assert list(parse_csv(render_csv(t, date(2026, 10, 6)))[1].ticker) == ["NA"]

@pytest.mark.parametrize("bad", ["", "<html>404</html>", "# session=oops\nticker\n", "# session=2026-10-06\nfoo,bar\n1,2\n"])
def test_parse_rejects_anything_else(bad):
    with pytest.raises(ValueError):
        parse_csv(bad)
```

`tests/test_compute_us_rs_3m_cloud.py`: `_isolate` fixture 里加一行, 防止测试写进仓库的 `data/`:
`monkeypatch.setattr(cloud, "_DATA_DIR_SETUPS", tmp_path / "isolated_setups")`。新测试用该文件已有的 `_patch_12m` / `_trend`:

```python
def test_short_setups_are_published_with_the_session_even_without_hits(monkeypatch, tmp_path):
    _patch_12m(monkeypatch, tmp_path, {"UP": _trend(100, 0.002), "DOWN": _trend(100, -0.002)})
    assert cloud.main() == 0
    text = (tmp_path / "isolated_setups" / "2026-05-22.csv").read_text()
    assert text.startswith("# session=2026-05-21\n")

def test_short_setups_failure_does_not_touch_the_rs_tables(monkeypatch, tmp_path):
    _patch_12m(monkeypatch, tmp_path, {"UP": _trend(100, 0.002), "DOWN": _trend(100, -0.002)})
    monkeypatch.setattr(cloud, "compute_short_setups", lambda *a, **k: 1 / 0)
    assert cloud.main() == 0
    assert (tmp_path / "3m" / "2026-05-22.csv").exists() and (tmp_path / "12m" / "2026-05-22.csv").exists()
    assert not (tmp_path / "isolated_setups" / "2026-05-22.csv").exists()

def test_both_downloads_ask_for_ohlcv(monkeypatch, tmp_path):
    """首次下载和补抓都要 OHLCV, 否则补抓回来的票会被静默跳过。"""
    klines = {f"N{i}": _trend(100, 0.001 * (i + 1)) for i in range(4)} | {"LATE": _trend(100, 0.003, end="2026-05-20")}
    _patch_12m(monkeypatch, tmp_path, klines)
    seen = []
    monkeypatch.setattr(cloud, "fetch_us_klines_yf", lambda t, **k: seen.append(k.get("include_ohlcv")) or {x: klines[x] for x in t})
    cloud.main()
    assert seen == [True, True]

def test_workflow_prunes_and_commits_the_setups_folder():
    yml = (_REPO_ROOT / ".github/workflows/update_us_rs_3m.yml").read_text()
    assert "prune_old_data.py data/us_short_setups --keep 4" in yml
    assert "git add data/us_rs_3m/ data/us_rs_12m/ data/us_short_setups/" in yml
```

- [ ] **Step 2: 确认失败**

Run: `uv run pytest tests/test_us_short_setups.py tests/test_compute_us_rs_3m_cloud.py -v`
Expected: 新测试 FAIL, 原有测试 PASS

- [ ] **Step 3: 实现**

- `render_csv` / `parse_csv`: 读 CSV 时用 `keep_default_na=False` 处理 ticker 列, 数值列仍按数字解析。
- 云端 `main`: `fetch_us_klines_yf(universe, period=_PERIOD, include_ohlcv=True)`, `_refresh_stale` 内同样加上。SPY 下载不变。
- 第 8 步写完两张 RS 表后, 若 `is_enabled(_cfg)` (注意与 `rs_line.is_enabled` 重名, 导入时取别名), 在一个 `try/except Exception` 内计算并写 `_DATA_DIR_SETUPS/<today>.csv`; 异常记 `logger.exception`, 返回值不变。文件最后一步才写, 不留半截文件。
- workflow: prune 步骤加 `mkdir -p data/us_short_setups` 和对应的 prune 命令, `git add` 加新目录。
- `data/us_short_setups/README.md`: 说明来源、首行格式、各列含义、0 命中也发布、保留 4 份。

- [ ] **Step 4: 确认通过**

Run: `uv run pytest tests/test_us_short_setups.py tests/test_compute_us_rs_3m_cloud.py -v`
Expected: 全部 PASS, 且 `git status --short data/` 只有新的 README.md

- [ ] **Step 5: 提交**

```bash
git add us_short_setups.py scripts/compute_us_rs_3m_cloud.py .github/workflows/update_us_rs_3m.yml data/us_short_setups/README.md tests/
git commit -m "feat(short-setups): publish from the US RS cloud job"
```

---

### Task 3: 本地消费与 us-eod 接线

**Files:**
- Modify: `us_short_setups.py`, `main.py` (us-eod 分支, HK 段之后、`# --- ETF 3M RS ranking` 之前), `config.toml` (`[futu.groups]` 与 `[tv_sync.lists]`)
- Test: `tests/test_us_short_setups.py`

**Interfaces:**
- Consumes: `parse_csv`, `WEDGE`, `CROSSBACK`, `params_from_config`, `is_enabled`; `rs_rating._get(url, timeout, retry_delays) -> str | None` (404 返回 None, 其余错误抛出); `futu_sync.get_market_caps_futu(tickers, market="US", host, port) -> dict[str, float] | None`; `us_rs_12m.expected_session() -> date`
- Produces:
  - `fetch_current_table(today: date, session: date) -> pd.DataFrame | None`
  - `apply_market_cap_floor(table: pd.DataFrame, caps: dict[str, float] | None, floor: float) -> pd.DataFrame`
  - `run_us_short_setups(config: dict, output_dir: Path, today: date, fmt: str, *, write_watchlist, write_webull, futu_sync, tv_sync) -> dict[str, list[str]]`, 键为 `WEDGE` / `CROSSBACK`

- [ ] **Step 1: 写失败的测试**

模块级函数 `_get_text(url)` 包住 `rs_rating._get`。fixture `served(files: dict[str, str | None | Exception])` monkeypatch 它: 按 URL 里的日期返回对应文本, 未列出的日期返回 None, Exception 实例则抛出, 并把请求过的 URL 记在 `served.urls`。fixture 同时把 `us_short_setups.get_market_caps_futu` 默认换成返回 None。`_run(tmp_path, enabled=True)` 的 config 含 `[futu] enabled = true` 和 `[us_short_setups]`, 用 `main.write_watchlist`、`main._write_webull` 和记录调用的假 sync 跑 `run_us_short_setups`, today = 2026-10-07, session 固定 2026-10-06。`_csv(session, rows)` 用 `render_csv` 造数据, rows 为 `(ticker, setup, extension)`。

```python
ROWS = [("INTC", WEDGE, 20.1), ("SNDK", WEDGE, 15.0), ("ABC", CROSSBACK, 31.0)]

def test_writes_both_lists_strongest_extension_first(served, tmp_path):
    served({"2026-10-07": _csv("2026-10-06", ROWS)})
    _run(tmp_path)
    us = tmp_path / "TV/US"
    assert (us / "2026_10_07_WedgeDrop.txt").read_text() == "INTC,SNDK\n"
    assert (us / "2026_10_07_EMACrossback.txt").read_text() == "ABC\n"
    assert (tmp_path / "Webull/US/2026_10_07_WedgeDrop.txt").read_text() == "INTC\nSNDK\n"

def test_previous_file_is_used_only_when_its_session_is_current(served, tmp_path):
    served({"2026-10-07": None, "2026-10-06": _csv("2026-10-06", ROWS)})
    assert _run(tmp_path)[WEDGE] == ["INTC", "SNDK"]

def test_stale_session_writes_nothing_and_warns(served, tmp_path, caplog):
    served({"2026-10-07": _csv("2026-10-05", ROWS)})
    assert _run(tmp_path) == {WEDGE: [], CROSSBACK: []}
    assert not list(tmp_path.rglob("*.txt")) and "WARNING" in caplog.text

@pytest.mark.parametrize("body", ["<html>oops</html>", OSError("down")])
def test_bad_body_or_network_error_is_soft(served, tmp_path, body):
    served({"2026-10-07": body})          # 异常实例由假的 _get_text 抛出
    assert _run(tmp_path) == {WEDGE: [], CROSSBACK: []}

def test_zero_hit_rerun_keeps_the_earlier_file(served, tmp_path):
    served({"2026-10-07": _csv("2026-10-06", ROWS)}); _run(tmp_path)
    served({"2026-10-07": _csv("2026-10-06", [])}); _run(tmp_path)
    assert (tmp_path / "TV/US/2026_10_07_WedgeDrop.txt").read_text() == "INTC,SNDK\n"

@pytest.mark.parametrize("caps,kept", [
    (None, ["INTC", "SNDK"]),                     # Futu 不可用
    ({"INTC": 4e11}, ["INTC", "SNDK"]),           # SNDK 查不到 → 保留
    ({"INTC": 4e11, "SNDK": 2.9e8}, ["INTC"]),
    ({"INTC": 4e11, "SNDK": 3.0e8}, ["INTC", "SNDK"]),
])
def test_market_cap_floor_drops_only_known_small_caps(served, tmp_path, monkeypatch, caps, kept):
    monkeypatch.setattr(us_short_setups, "get_market_caps_futu", lambda *a, **k: caps)
    served({"2026-10-07": _csv("2026-10-06", ROWS)})
    assert _run(tmp_path)[WEDGE] == kept

def test_disabled_does_not_fetch(served, tmp_path):
    served({"2026-10-07": _csv("2026-10-06", ROWS)})
    assert _run(tmp_path, enabled=False) == {WEDGE: [], CROSSBACK: []}
    assert served.urls == []

def test_master_is_untouched(served, tmp_path):
    m = tmp_path / "state/eod_seen_US.txt"; m.parent.mkdir(); m.write_text("INTC\n")
    served({"2026-10-07": _csv("2026-10-06", ROWS)})
    assert _run(tmp_path)[WEDGE] == ["INTC", "SNDK"] and m.read_text() == "INTC\n"

def test_main_calls_it_softly_before_the_etf_step():
    src = (ROOT / "main.py").read_text()
    call, etf = src.index("run_us_short_setups("), src.index("# --- ETF 3M RS ranking")
    assert call < etf and "[Short setups] failed" in src[call:etf]

def test_sync_mappings_ship_commented_out():
    cfg = tomllib.loads((ROOT / "config.toml").read_text())
    for section in (cfg["futu"]["groups"], cfg["tv_sync"]["lists"]):
        assert "us_wedge_drop" not in section and "us_ema_crossback" not in section
```

- [ ] **Step 2: 确认失败**

Run: `uv run pytest tests/test_us_short_setups.py -v`
Expected: 新测试 FAIL (`run_us_short_setups` 不存在)

- [ ] **Step 3: 实现**

- URL: `https://raw.githubusercontent.com/EricXue92/momentum-scanner/main/data/us_short_setups/{YYYY-MM-DD}.csv`。从 today 往回 0–3 天, 返回第一个 Session == `session` 的表; 单个日期的网络错误、404、`ValueError` 都继续试下一天。全部不符 → WARNING, 写明见到的最新 Session 和期望的 Session, 返回 None。
- Futu 仅在 `config["futu"]["enabled"]` 时查询; 未启用或返回 None → 全部保留, 记 WARNING。查不到市值的 ticker 记 INFO。
- 文件名 `<%Y_%m_%d>_WedgeDrop.txt` / `_EMACrossback.txt`, 目录 `output_dir/TV/US` (不存在则创建)。sync 键 `us_wedge_drop` / `us_ema_crossback`。
- 日志: 每只一行 (冲高幅度、收紧 ATR、50MA 是否向下、是否有 gap down), 最后各一行总数。
- `main.py`: `args.mode` 为 `us-eod` 或 `eod` 的分支里调用, 外层 `try/except Exception` 记 `[Short setups] failed, no lists written: ...`。
- `config.toml`: 两处映射各加两行注释掉的条目, 写法仿照现有 `# eod_repeat = "Repeat"`。

- [ ] **Step 4: 确认通过**

Run: `uv run pytest tests/test_us_short_setups.py tests/test_smoke.py tests/test_cleanup.py -v`
Expected: 全部 PASS

- [ ] **Step 5: 提交**

```bash
git add us_short_setups.py main.py config.toml tests/test_us_short_setups.py
git commit -m "feat(short-setups): write the two lists at the end of us-eod"
```

---

### Task 4: 文档与全量测试

**Files:**
- Modify: `CLAUDE.md`, `docs/decisions.md`, `README.md`, `README.zh-CN.md`, `README.zh-TW.md`

- [ ] **Step 1: `CLAUDE.md`** (英文, 精简)
  - floors 一节: 本扫描用 price > $20、cap ≥ $300M、ADR ≥ 4、500K、`mean(Close × Volume, 20d)` ≥ $50M, 与 `[shorts]` 无关。
  - Invariants 加一条: 云端计算、RS 表优先且不受影响; 只接受 Session 为当前交易日的 CSV, 故意不退回旧数据; 不参与 dedup; 0 命中也发布; 改数值要 push。
- [ ] **Step 2: `docs/decisions.md`** 末尾加 `### 2026-12-16` 条目: 用户需求、选云端的原因、回测数字 (spec §8)、"收紧" 只记录不过滤的原因、Crossback 整体无优势但保留的原因、成交额口径。
- [ ] **Step 3: 三份 README**: US Shorts 之后加一小节 (两个形态的条件、输出文件、"看图名单, 不是进场信号"), 同步更新 US EOD 行、目录、输出文件树和 "never checked against the master" 一行。
- [ ] **Step 4: 全量测试**

Run: `uv run pytest tests/ -q`
Expected: 全部 PASS

- [ ] **Step 5: 提交**

```bash
git add CLAUDE.md docs/decisions.md README.md README.zh-CN.md README.zh-TW.md
git commit -m "docs: wedge drop / EMA crossback lists"
```

---

### Task 5: 上线 (每个对外动作先问用户)

- [ ] **Step 1: 询问用户**是否合并到 `main` 并 push。得到同意后才执行。
- [ ] **Step 2: 询问用户**是否手动触发云端任务。同意后: `gh workflow run update_us_rs_3m.yml`, 再用 `gh run watch` 等到结束。
- [ ] **Step 3: 检查结果**: `git pull` 后, `data/us_short_setups/<date>.csv` 首行 Session 正确; `data/us_rs_3m/` 和 `data/us_rs_12m/` 当天文件行数与前一天相差不超过 5%; 命中数与回测量级相符 (Wedge Drop 通常 0–13 只)。
- [ ] **Step 4: 本地验证**: 单独调用 `run_us_short_setups` 写到 scratchpad 目录, 抽 3 只对照日线图核对。
- [ ] **Step 5: 次日 us-eod 后**查看日志中的 `[Short setups]` 行, 确认两个名单已写出, 其他名单正常。
