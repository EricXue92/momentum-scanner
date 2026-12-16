# US Short Setups — Published Candidates

Wedge Drop (plus its pre-break Setup) and EMA Crossback (downside) candidates for the latest US session, published by `.github/workflows/update_us_rs_3m.yml`. Computed by `us_short_setups.compute_short_setups` from the daily bars the US RS tables already download; rules and thresholds: `[us_short_setups]` in `config.toml`.

A list for chart review, not an entry signal.

## Schema

One file per run, named by **run** date (UTC). The first line is `# session=YYYY-MM-DD`, the trading day the signals belong to; the CSV follows, most extended first. A day without hits is published too (header only), so "no signal" and "not computed" stay distinguishable.

| Column | Meaning |
|--------|---------|
| `ticker` | NASDAQ/NYSE symbol |
| `setup` | `wedge_drop_setup` (not broken yet), `wedge_drop` or `ema_crossback` |
| `extension_pct` | largest % the close stood above EMA20 in the last 20 sessions (for a crossback: of its latest Wedge Drop) |
| `close`, `adr_pct`, `dollar_volume` | last close, 20-day ADR%, 20-day mean of close × volume |
| `tight_atr` | range of the last 5 closes, the Wedge Drop bar itself excluded, in ATR(14) (note only) |
| `sma50_down` | SMA50 below its value 10 sessions ago (note only) |
| `gap_down` | a gap down ≥ `gap_down_pct` in the last 40 sessions (note only) |

Market cap is not checked here; the local reader does that.

## When a file is missing

The setups are a soft extra of the RS job: if they fail, the RS tables are still published. `us-eod` accepts only a file whose session is the latest completed one and otherwise writes no list for the day.

The workflow keeps the 4 most recent files.
