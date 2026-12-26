# SOROS
**Algorithmic trading research and execution platform — v0.1.0**

An auditable control plane for Sniper V1 (nested FVG) and Lowkey V1 (read-only C2_FRESH signals) on XAUUSD through MetaTrader 5. The strategy, broker requests, risk calculations, worker supervisor and web control panel are separate modules. Only the gold symbols XAUUSD, XAUUSDm and XAUUSDc are accepted in this release.

## Scope / status

- Express + Handlebars dashboard, PostgreSQL, authenticated worker API, per-run immutable parameters.
- Up to eight independently enrolled workers; one non-drained run per worker. Sniper V1 supports its existing execution modes. Lowkey V1 supports demo-account signals only.
- Signals (no orders), demo account execution, and deliberately gated real account execution. Real is **off by default**. Actual real broker execution has not been tested.
- Persistent local position state, verified SL/TP, one position per symbol, diagnostics, order history, and replay-safe event ingestion.
- Pause new entries or drain and stop without intentionally abandoning a tracked open position.
- All trading decisions/controls execute locally on the Windows worker. Closing the dashboard does not kill the child. An expired control lease pauses new entries; existing position management continues if the terminal, process, permissions and market are available.
- A separate integrated backtesting screen/job runner, Lowkey order execution, same-account multi-strategy order coordination, aggregate portfolio risk, and automatic live-rollout policy are future releases. The frozen strategy logic is already importable by research scripts. No backtest result is a promise of profitability.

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

After updating an existing installation, stop the idle worker and dashboard, run `npm run migrate`, then restart the dashboard and worker. If any execution run exists, drain it before intentionally stopping services. The additive tables require the migration before the updated dashboard starts. Existing strategy definitions remain unchanged. One run per enrolled worker; Lowkey is read-only and concurrent executable runs for the same broker account and symbol are prohibited.

### Parallel signal runs

The existing `WORKER_ID` and `WORKER_TOKEN` stay configured. To enroll another worker, add an optional JSON object to the dashboard `.env` (generate a distinct token locally; never commit it):

```ini
WORKER_TOKENS_JSON={"mt5-02":"YOUR_DIFFERENT_RANDOM_TOKEN_AT_LEAST_32_CHARACTERS"}
```

Make a separate `engine/worker-lowkey.env` from the existing worker configuration, set `SOROS_WORKER_ID=mt5-02` and `SOROS_WORKER_TOKEN` to its distinct token. Leave the loopback API URL and symbol unchanged for an initial same-account demo signal test. If a separate account is desired, use a separate MT5 terminal installation connected to that account and set the exact `SOROS_TERMINAL` path for that worker. Do not switch the account underneath a running worker.

With no active runs, stop the old worker and dashboard, apply `npm run migrate`, then restart both. In a separate CMD window within `engine`, run `python -m soros_engine.agent --env worker-lowkey.env`. Verify both workers appear online. Choose `mt5-01` and Sniper V1 in signals mode; select `mt5-02` and Lowkey V1 in signals mode. Each worker has independent credentials, local state, leases, start/pause/drain control, and event history. Account and position views follow the selected worker; strategy performance is separated by account, strategy and mode. Multiple Python connections to the same live MT5 terminal have not been tested in this environment.

Lowkey is not an order-execution strategy yet: its runner reuses the closed-candle C2_FRESH signal monitor, enforces the assigned demo login/server, and does not submit orders. The database prohibits duplicate same-account/symbol/strategy signal runs and concurrent executable runs on the same account and symbol. The existing Sniper engine's protective controls are unchanged. Simultaneous order execution for both strategies requires an additional coordinated execution design and demo verification.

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
Replace placeholders locally if deliberately arming; no real limit is supplied by default. Do not put actual local arming configuration in the repository. Restart supervisor to refresh its local environment. Real-account order handling is simulation-tested only; live broker compatibility needs staged verification. If a tracked position exists, avoid changing permissions/credentials until it has been reconciled. This release lacks a global account drawdown cap across strategies/accounts. It allows a single run per worker and prohibits multiple executable runs on the same broker account and symbol.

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


## SOROS next-generation execution foundation (review branch)

These additive changes do not alter the Sniper or Lowkey strategy rules or enable new broker order paths.

### One machine registration, additional signal slots

Keep the existing primary worker ID and token. After draining all runs and stopping legacy supervisors (including manually launched mt5-02), set `SOROS_WORKER_SLOTS=3` in the existing `engine/worker.env`. From the engine directory:

```cmd
py -m soros_engine.slots --env worker.env
```

The primary ID remains unchanged; additional IDs are automatically derived (`mt5-01__slot2`, `mt5-01__slot3`, etc.). Each gets a separate deterministic HMAC credential, state directory, process and log without adding manually generated tokens to the dashboard. The server only accepts these slots under a configured/registered primary worker and only accepts read-only signal runs from them. The launcher script used by the scheduled task now invokes the slot supervisor. Turn on multiple slots only after checking that concurrent readers can connect to your MT5 terminal; this was not tested on a Windows terminal here. One slot is the default and matches the prior setup. Additional executable runs on the same account/symbol remain prohibited. For another MT5 account, use a different terminal installation, a registered primary and an independent local data path; never switch the account while a run is active.

The credentials are still machine-level secrets. Do not share `worker.env`. Revoking/rotating the primary token revokes all its derived slot credentials. Legacy workers keep their independently configured tokens. Existing disabled or unresolved runs are not abandoned or automatically migrated.

### Display time zone

The dashboard defaults to Africa/Dar_es_Salaam and offers UTC, Berlin, London and New York. All stored instants, data requests, strategy cutoffs and lease checks remain UTC. Only presentation changes. Broker candle boundaries remain native to their source; do not re-bucket H4 bars to the viewer's local time. Individual diagnostic payloads may still display raw UTC. Berlin and US session offsets are date-aware (DST).

### Historical research (offline, not a live or tick replay)

Install the extra dependencies into the same interpreter configured as `SOROS_REPLAY_PYTHON` (default: python on PATH):

```cmd
py -m pip install -r engine/requirements.txt -r research/lowkey/requirements.txt
```

Place a **reviewed** historical Deriv XAUUSD ZIP with metadata and native M1/M3/H1/H4 candles in `replay-data\` at the repository root. The full January–August 2026 Deriv holdout archive used for the whitepaper is compatible. Keep datasets private; the ZIP is not committed. Optional environment variables: `SOROS_REPLAY_DATA_DIR`, `SOROS_REPLAY_JOBS_DIR`, `SOROS_REPLAY_PYTHON` (an executable path, not a shell command).

Open **Historical research**, select the dataset and UTC dates. An isolated offline Python process runs the existing frozen Lowkey C2_FRESH / B_ONE_ADD / BASKET_BE_2R functions; returns R-normalized results, unknown-price-path penalties, drawdown, source and code hashes, month coverage, signal and exit timestamps. This is a batch job, not a candle-by-candle or tick playback UI. It checks start warmup, month presence, end availability and M1/M3 consistency, but does not establish that every intra-month bar is present. Missing paths are penalized as unknown, not counted as wins. Calendar boundary convention matches the whitepaper (end exclusive, final 25 hours reserved for exit data). Results are not actual currency profit. No MT5 order interface is used. The report and logs remain under `replay-runs`. An interrupted process requires operator inspection before rerunning; do not start a second dashboard instance against the same job directory.

The existing Sniper execution path is unchanged. Lowkey currently remains signals-only in MT5. A faithful basket execution adapter (including partial fills, minimum lot, aggregate risk, common protection and recovery) and chronological bid/ask tick replay for **both** strategies require further development and Windows demo integration tests.

See [execution platform design](docs/execution-platform-vnext.md) for the next release gates. No updates have been automatically deployed to a VPS.
