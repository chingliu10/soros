# Moses 2024 V1: read-only research monitor

Strategy ID `moses_2024_v1`, model `MOSES_2024_PARENT_STRUCTURE_V1`. A new original strategy informed by discretionary price-action research; not a replication claim. No broker order execution, risk sizing, profit estimate, paper fills, or change to previous strategies.

## Frozen rules

- Gold aliases XAUUSD, XAUUSDm, XAUUSDc. UTC closed M1/M5/M15 candles; derive M30 from two complete M15 bars. Require current synchronized bars on forward monitor.
- M15/M30 two-bar confirmed swing candles define full-range demand/supply zones. A zone is available after both right bars close. Expire after eight hours, a distal M1 close, or a missing minute. Use contact within the preceding 30 minutes, latest contact wins, M30 on ties.
- M1/M5 closing crossing of a confirmed pivot (48-bar lookback); CHOCH when opposite known structure, otherwise BOS or unknown. Candidate is a directional structure break inside that context.
- Liquidity evidence: a directional M5 breach of a previously confirmed M30 swing or four-hour rolling range, preceding the break by at most 90 min. This is a proxy for price-level liquidity, not actual order-book data.
- Retest: first completed M1 touch of last opposite lower-timeframe candle's full range within 30 min after break; abort when closed outside distal parent/OB or after missing minute. A retest with both CHOCH and prior sweep is CONFIRMED; other retests are RETEST_WATCH. Deduplicate within minute, direction and stage. London/New York local session label uses DST-aware timezones; not a hard filter.
- Parent IDs are persistent across events inside that valid zone. Basket trading and stops/targets are not implemented in V1. No new order privileges are granted.

## Deploy / forward test

On the dashboard host, pull the updated main branch into the existing checkout. Use the existing environment, run `npm ci` if necessary and `npm run migrate`, then restart the existing dashboard service. Do not overwrite .env, worker secrets, or database. On Windows worker, pull same branch and install from `engine/requirements.txt` using the worker's Python interpreter. Restart the existing worker supervisor cleanly after draining/pausing existing runs as appropriate; do not kill an execution process with unprotected open positions. Use an idle signal slot on the assigned demo MT5 account (the account need not allow algo trading for read-only signals). No new per-strategy token.

Choose **Moses 2024 V1**, matching configured gold symbol and **Signals only**, then Start bot. The separate Moses opportunities table displays candidate / watch / confirmed events, source zone and structural evidence. Logs include closed-minute decisions, data wait, and pause/drain state. Demo account identity enforced at engine and control plane. No real/live execution option. A stale/disconnected terminal does not generate a current decision; forward monitor skips old decisions after pause or restart. Windows timezone data package is required for DST labels. Checkout and dependencies must be updated on both hosts.

## Replay without MT5 order execution

From repository `engine` directory (Windows PowerShell or CMD):
```powershell
py -m soros_engine.moses_replay --zip "C:\path\gold_candles.zip" --symbol XAUUSDm --start 2024-09-03 --end 2024-10-24 --out moses_replay
```
ZIP names must match `XAUUSDm_M1.csv`, `XAUUSDm_M5.csv`, `XAUUSDm_M15.csv` (or selected alias) with columns time, open, high, low, close. Epoch seconds UTC. Use original broker candles, at least 3 prior calendar days requested. Alternatively, where MT5 is installed and demo history is accessible:
```powershell
py -m soros_engine.moses_replay --mt5 --symbol XAUUSDm --start 2024-09-03 --end 2024-10-24 --out moses_replay
```
If MT5 has multiple terminals pass `--terminal "C:\path\terminal64.exe"`. Replay end is exclusive. The same causal detector produces `opportunities.csv` and `summary.json`. This is bar-close replay, not tick execution or a P&L backtest. No strategy tester fills. The dashboard's existing historical Lowkey lab remains unchanged; this Moses replay is CLI-based. Use private local data only; never commit broker histories or credentials.
