# SOROS
**Algorithmic trading research and execution platform — v0.1.0**

A small, auditable control plane for the original Sniper V1 (nested FVG) strategy on XAUUSD through MetaTrader 5. The strategy, broker requests, risk calculations, worker supervisor and web control panel are separate modules. Only the gold symbols XAUUSD, XAUUSDm and XAUUSDc are accepted in this release.

## Scope / status

- Express + Handlebars dashboard, PostgreSQL, authenticated worker API, per-run immutable parameters.
- One enrolled worker and one non-drained run per worker. Strategy registry supports extension, but only Sniper V1 is installed.
- Signals (no orders), demo account execution, and deliberately gated real account execution. Real is **off by default**. Actual real broker execution has not been tested.
- Persistent local position state, verified SL/TP, one position per symbol, diagnostics, order history, and replay-safe event ingestion.
- Pause new entries or drain and stop without intentionally abandoning a tracked open position.
- All trading decisions/controls execute locally on the Windows worker. Closing the dashboard does not kill the child. An expired control lease pauses new entries; existing position management continues if the terminal, process, permissions and market are available.
- A separate integrated backtesting screen/job runner, multiple independently enrolled workers, aggregate portfolio risk, and automatic live-rollout policy are future releases. The frozen strategy logic is already importable by research scripts. No backtest result is a promise of profitability.

## Architecture
```text
Web browser -> Express control panel -> PostgreSQL
                           ^
                 authenticated HTTPS pull
                           |
Windows supervisor -> local strategy process -> MetaTrader 5 -> broker
                         |             |
                   Sniper registry   local state + telemetry
```
A strategy does not receive a trade-execution interface. The read-only market-data facade supplies closed bars and quotes. Risk and broker validation/order requests live in core and brokers modules. Strategy V1 contains the historical nested FVG and asymmetric H1/H4 filter rules; positions have structural SL, one 2R target recalculated from actual fill, and an 8-hour/20:45 UTC exit policy. Signals mode does not simulate fills. Demo and real results stay separate.

## 1. Debian / Windows dashboard setup
Requires Node.js 20+ and PostgreSQL. Production HTTP should sit behind an HTTPS reverse proxy; keep PostgreSQL private. Run on a dedicated database, not an existing application's database.

```bash
git clone https://github.com/chingliu10/soros.git
cd soros
npm ci
sudo -u postgres psql -f scripts/setup-db.sql
cp .env.example .env
```

Update `.env`:
- DATABASE_URL: connection string for the new soros database (URL-encode special characters in passwords).
- ADMIN_USER and a strong ADMIN_PASSWORD (at least 16 characters).
- WORKER_ID (default mt5-01), unique long random WORKER_TOKEN (at least 32 characters).
- HOST=127.0.0.1, PORT=4080.
- Set SECURE_COOKIE=1 when serving behind HTTPS; keep 0 for localhost testing only.

```bash
npm run migrate
npm start
```

Open http://127.0.0.1:4080 locally. On a remote VPS, configure your existing HTTPS proxy to forward your chosen domain to 127.0.0.1:4080. For the first local test, an SSH port tunnel or running the dashboard on the same computer is appropriate. The Windows worker only accepts HTTPS remote API URLs (plain HTTP only on loopback). Do not expose PostgreSQL or an unauthenticated trading endpoint. Admin login is session-based, with CSRF protection; sessions are process-local and expire on restart. Worker bearer tokens are independent of the dashboard login. Rotate secrets if exposed. Keep .env and worker.env out of Git.

For a permanent Debian dashboard process, after checking the local deployment:
```bash
pm2 start dashboard/server.js --name soros-dashboard
pm2 save
```
Configure pm2 startup using your server's normal deployment practices. This starts only the dashboard, not a broker session.

## 2. Windows worker setup
Install MT5, connect the intended account, select the correct gold symbol, and enable Algo Trading / external Python trading for execution modes. Stop and drain the old standalone script before switching to SOROS; do not run two independent execution workers on the same account/symbol. If a prior script has a tracked open position or unresolved order, reconcile it with that script first.

CMD:
```cmd
git clone https://github.com/chingliu10/soros.git
cd soros\engine
py -m pip install -r requirements.txt
copy worker.env.example worker.env
```
Edit worker.env with the dashboard HTTPS URL (or local loopback if testing on same machine), the same WORKER_ID and token, and exact MT5 symbol. SOROS_TERMINAL is optional; if multiple terminals are installed, configure the exact terminal64.exe path. Account credentials remain in MT5; the worker probes the logged-in account rather than accepting broker passwords through the web UI.

```cmd
py -m soros_engine.runtime --self-test
py -m soros_engine.runtime --probe --symbol XAUUSDm
py -m soros_engine.agent --env worker.env
```

Once heartbeat arrives, log in to the dashboard. Start a signals run to verify the strategy and logs. To test order handling against the broker, drain signals and create a demo run with operator-selected limits. A minimum lot can exceed the configured risk; the engine skips rather than enlarges risk. No cap guarantees a realized maximum loss, given slippage, gaps and broker behavior. The MT5 account currency is used for estimated risk and P/L.

### Account monitoring and analytics

The dashboard includes **Positions** (all broker-reported open account positions, including non-SOROS trades) and **Analytics** (account balance/equity snapshots, plus closed SOROS results grouped by strategy, execution mode and currency). Monitoring is read-only; an unavailable or stale position snapshot is not treated as zero positions. Equity samples are stored once per minute for the broker/account/mode/currency and the chart displays up to 180 observations. This is not a reconstruction of earlier account history or strategy-specific equity.

After updating an existing installation, stop the idle worker and dashboard, run `npm run migrate`, then restart the dashboard and worker. If any execution run exists, drain it before intentionally stopping services. The additive tables require the migration before the updated dashboard starts. Existing strategy definitions and execution restrictions remain unchanged: still one active run on the enrolled worker, and Lowkey is research-only. Multi-strategy execution and multiple worker enrollment are separate future work.

### Background operation
After manual setup and demo verification, open PowerShell under the same logged-in Windows user and run from the repository root:
```powershell
.\scripts\install-worker-task.ps1
```
The script registers a hidden, interactive-user task at login, with restart-on-failure and no default 72-hour timeout. Inspect/start it in Task Scheduler. It has not been exercised on Windows in this development environment. Do not sign out, close MT5 or allow the machine to sleep when expecting trade management. Closing RDP should mean disconnect, not sign out. The child remains locally paused on supervisor failure; supervisor recovery attempts are bounded. Logs are in %USERPROFILE%\soros_worker\ and %USERPROFILE%\nested_fvg_bot\. Stop via **Drain & stop** before intentionally stopping MT5 or the machine. Draining can be blocked by uncertain, foreign or active orders: inspect MT5 manually, do not delete state files. Pausing or draining is not an instant market close and cannot recall an order already submitted. Previously accepted broker SL/TP can remain active when the worker is offline; the custom timed exit needs the live worker and MT5.

### Explicit live arming (disabled by default)
Real execution requires real hedging account type, exact account/server identity, a fresh worker connection, MT5 trading permissions, positive limits, a typed dashboard confirmation, and separately configured local caps:
```ini
SOROS_REAL_ARM=LIVE ACCOUNT_NUMBER SERVER_NAME
SOROS_REAL_MAX_RISK=YOUR_SELECTED_LIMIT
SOROS_REAL_MAX_LOTS=YOUR_SELECTED_LIMIT
```
Replace placeholders locally if deliberately arming; no real limit is supplied by default. Do not put actual local arming configuration in the repository. Restart supervisor to refresh its local environment. Real-account order handling is simulation-tested only; live broker compatibility needs staged verification. If a tracked position exists, avoid changing permissions/credentials until it has been reconciled. This release lacks a global account drawdown cap across multiple strategies; it allows a single strategy run per worker.

### State, diagnostics and recovery
- Each run gets a local append-only telemetry spool in soros_worker/<worker>/runs/<run-id>. The agent retries batches with stable event IDs and advances its cursor only after server acknowledgement.
- The engine's original state path uses account login, server, symbol and execution/signal mode; managed run ID prevents claiming an unresolved position belonging to an earlier run. Keep the directory to preserve restart safety.
- API control lease expires after 15 seconds; dashboard/worker failure means no new entries but does not disable reconciliation.
- Broker-confirmed events are the source for displayed trades; missing trade history is not treated as zero profit.
- The platform does not claim unattended recovery from every possible failure. If execution state is uncertain, inspect MT5 before clearing it. No blind order resubmissions.

## 3. Tests
```bash
npm ci
npm test
cd engine
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```
Node tests use an in-memory PostgreSQL-compatible test adapter (not a substitute for running migrations/queries on a real PostgreSQL instance). Python broker execution uses fake MT5, never a live account. The engine self-test retains 12 original price, account, risk, position and diagnostics checks; new tests cover worker leases and telemetry acknowledgement behavior. All live integration testing still needs an MT5 environment.

## 4. Extending a strategy
Add a separate reviewed version module under engine/soros_engine/strategies, with a stable ID, read-only evaluate method, explicit exit policy and model metadata. Register it in the allowlisted registry and the database migration, add tests and review state/magic-number isolation before deployment. Existing open positions keep their original strategy/run identity. Never let the dashboard upload or execute arbitrary Python code.

Code in this repository is owned by its authors; public visibility alone is not an open-source license grant.
