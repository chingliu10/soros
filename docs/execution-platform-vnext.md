# SOROS execution platform: release design

## Requirements and responsibilities

- Strategy version: immutable, reviewed decision module with an explicit timeframe, market-data requirements, and entry/exit semantics. Identity includes version and code hash. Research datasets and reports never become executable strategy uploads.
- Terminal/account: independently registered broker, server, account mode, exact terminal binary, symbol aliases, account currency, contract specifications, permissions and last successful heartbeat.
- Runner: immutable binding of strategy, terminal/account, instrument, execution mode, limits and run ID. The dashboard requests starts, pauses and drains; the executor owns local order reconciliation.
- Gateway: single writer **per account** for actual broker orders. One centralized ledger tracks strategy ownership, campaign and position IDs, initial risk, orders/deals, fills, stop/target modifications, and unknown outcomes. Netting accounts cannot isolate strategy-owned positions in the same way as hedging accounts. Do not relax concurrent-account guards until the gateway is tested.
- Replay: separate broker adapter, independent time source, no access to `order_send` or live credentials; identical strategy code receives market data available at simulated time only. Distinguish historical tick replay (bid/ask, historical spread and liquidity limitations) from bar-only research. Cache datasets with broker/timeframe/symbol/hash/coverage provenance. Simulated trades and broker trades must remain separate in analytics.

## Things we must handle before declaring the executor complete

| Failure or design concern | Required behaviour |
|---|---|
| A trade request times out, but broker may have accepted it | Persist intent before send; inspect broker orders/deals, never blindly retry. Use strategy/run ownership and explicit unknown state. |
| Windows restarts, RDP disconnects, dashboard offline | Interactive MT5 session and worker supervisor recover. Existing broker-side protection remains; no new entry on stale lease. Verify account identity and reconcile positions before resuming. |
| The bot attempts to open a volume below broker minimum | Reject or report the infeasible campaign; cannot round up beyond selected risk. Include lot step, stop/freeze levels, execution/fill policy, leverage/margin and currency conversion. |
| Multiple strategies signal in opposite directions | Explicit account-level arbitration and reservations; never let one strategy silently close another's position. Require hedging mode for independent tickets. Total risk must account for every pending and open position, including externally opened positions. |
| Lowkey second leg is rejected or partially filled | Recompute actual volume-weighted entry and risk; handle uncertain fills before attempting anything else. Basket common SL/TP and consistent target based on actual first fill; verify protection on every ticket. |
| Broker disconnect during common stop movement | Do not assume atomic basket operations. Track each confirmation individually; keep existing protection and reconcile incomplete transitions before further entries. |
| Market is closed, quote stale or spread abnormal | Distinguish unavailable feed, no setup, risk rejection, and execution error in operator logs. Explicit per-strategy policy for stale data and spread. |
| History missing or broker differs | Report covered time range, missing periods, feed identity and incomplete bars; never silently substitute another broker. Preserve native HTF boundaries, validate timestamps, report tick availability separately. |
| Time-zone or DST mismatch | Store instants in UTC; display configured IANA zone. Strategy schedules enforce documented clock. Historical session mapping date-aware; replay uses simulated clock, not Windows time. |
| Research or UI process overloads Windows VPS | Limit concurrent heavy jobs and memory/disk usage; monitor CPU, storage, MT5 process health, telemetry and time lag. Consider a separate research service once load increases. |
| Strategy is updated with an open position | Keep existing run pinned to immutable version until drained. New code receives a new identity. Avoid replacing protection rules mid-campaign. |
| Secrets or public dashboard exposed | HTTPS only remotely, rate limits, session expiry, worker credential revocation, local restricted file permissions, audit logs, secure reverse proxy, backups. Never commit tokens or broker credentials. |
| Backtest is positive but model selection biased | Use untouched periods, compare broker data, stress spread/slippage, verify identical decisions and state transitions with a replay clock. Then compare actual demo transactions with simulated decisions. |

## Proposed acceptance gates, not completed capabilities

1. **Worker registration**: machine enrollment once, automatically allocated logical run slots, server-side credential revocation and status. This review branch implements deterministic additional read-only slots; full central multi-account execution gateway remains open.
2. **Lowkey execution**: exact C2_FRESH and Model B lifecycle with original 50/50 nominal risk, one favourable confirmation add, 2D target and 8-hour time cap. Test stop verification, uncertain fills, basket update failure, account switch, lot rounding and restart. Verify behavior with known replay fixtures and broker demo. No live execution on that strategy until explicit implementation and evaluation.
3. **Replay**: first offline frozen Lowkey historical lab (implemented in this branch). Next event-driven chronological replay adapter for both Sniper and Lowkey with historical quotes, order simulation, warm-up, pause/resume, speed/scrub controls and chart events. No fake account equity from aggregate R only. Implement broker calendar/spread/commission/margin semantics and compare decisions with the live engine.
4. **Operations**: account-wide risk reservations, loss and margin controls, explicit read-only vs executing mode, daily report, replay/live separation, automatic backup restore test and emergency entry pause. Run health status and alerting. Operator's selected account limits must be explicit and persisted, not hardcoded returns.

Treat profitability and software correctness as separate questions. Positive historical R is not a substitute for a broker integration test or evidence of future profitability.
