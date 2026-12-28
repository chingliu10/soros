CREATE TABLE IF NOT EXISTS strategies (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS strategy_versions (
  id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL REFERENCES strategies(id),
  version TEXT NOT NULL, engine_model TEXT NOT NULL, manifest JSONB NOT NULL,
  UNIQUE(strategy_id, version)
);
CREATE TABLE IF NOT EXISTS workers (
  id TEXT PRIMARY KEY, account_login TEXT, account_server TEXT, account_mode INTEGER,
  account_currency TEXT, symbol TEXT, online BOOLEAN NOT NULL DEFAULT FALSE,
  algo_allowed BOOLEAN NOT NULL DEFAULT FALSE, real_armed BOOLEAN NOT NULL DEFAULT FALSE,
  balance NUMERIC, equity NUMERIC, status TEXT NOT NULL DEFAULT 'idle',
  detail TEXT, last_seen TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE workers ADD COLUMN IF NOT EXISTS supported_strategies JSONB;
-- Independent account telemetry, not strategy-owned position records.
CREATE TABLE IF NOT EXISTS worker_account_snapshots (
  worker_id TEXT PRIMARY KEY REFERENCES workers(id),
  account_login TEXT NOT NULL, account_server TEXT NOT NULL, account_mode INTEGER NOT NULL, currency TEXT NOT NULL,
  observed_at TIMESTAMPTZ NOT NULL, floating_profit NUMERIC,
  position_count INTEGER, positions JSONB
);
CREATE TABLE IF NOT EXISTS account_equity_samples (
  account_login TEXT NOT NULL, account_server TEXT NOT NULL, account_mode INTEGER NOT NULL, currency TEXT NOT NULL,
  sample_time TIMESTAMPTZ NOT NULL, balance NUMERIC NOT NULL, equity NUMERIC NOT NULL,
  PRIMARY KEY(account_login,account_server,account_mode,currency,sample_time)
);
CREATE TABLE IF NOT EXISTS bot_runs (
  id TEXT PRIMARY KEY, worker_id TEXT NOT NULL REFERENCES workers(id),
  strategy_version_id TEXT NOT NULL REFERENCES strategy_versions(id),
  symbol TEXT NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('signals','demo','real')),
  account_login TEXT NOT NULL, account_server TEXT NOT NULL, account_currency TEXT NOT NULL,
  risk_money NUMERIC, max_lots NUMERIC, max_spread NUMERIC, max_slippage NUMERIC,
  desired_state TEXT NOT NULL CHECK(desired_state IN ('running','paused','stopped')),
  actual_state TEXT NOT NULL CHECK(actual_state IN ('requested','starting','running','paused','draining','stopped','error')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  detail TEXT
);
-- Exactly one non-drained run per worker, even with concurrent dashboard requests.
CREATE UNIQUE INDEX IF NOT EXISTS worker_one_active_run ON bot_runs(worker_id) WHERE actual_state <> 'stopped';
CREATE TABLE IF NOT EXISTS events (
  event_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES bot_runs(id),
  worker_id TEXT NOT NULL REFERENCES workers(id), occurred_at TIMESTAMPTZ NOT NULL,
  event_type TEXT NOT NULL, payload JSONB NOT NULL, received_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS events_run_time ON events(run_id,occurred_at DESC);
CREATE INDEX IF NOT EXISTS events_type_time ON events(event_type,occurred_at DESC);
CREATE TABLE IF NOT EXISTS trades (
  run_id TEXT NOT NULL REFERENCES bot_runs(id), ticket TEXT NOT NULL,
  opened_at TIMESTAMPTZ, closed_at TIMESTAMPTZ, side TEXT, entry NUMERIC,
  sl NUMERIC, tp NUMERIC, volume NUMERIC, initial_risk NUMERIC, net_profit NUMERIC,
  currency TEXT, protection_verified BOOLEAN NOT NULL DEFAULT FALSE,
  PRIMARY KEY(run_id,ticket)
);
CREATE TABLE IF NOT EXISTS audit_log (
  id BIGSERIAL PRIMARY KEY, occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  actor TEXT NOT NULL, action TEXT NOT NULL, run_id TEXT, detail JSONB NOT NULL DEFAULT '{}'
);
INSERT INTO strategies(id,name,description) VALUES ('sniper','Sniper','Nested fair value gap retest') ON CONFLICT DO NOTHING;
INSERT INTO strategy_versions(id,strategy_id,version,engine_model,manifest)
VALUES ('sniper_v1','sniper','1','FULL_NESTED_ASYMMETRIC_V1',
'{"symbol":"XAUUSD","broker_symbols":["XAUUSD","XAUUSDm","XAUUSDc"],"setup":"M15","entry":"M5","sell_confirmation":["H1","H4"],"reward_risk":2,"max_hours":8,"cutoff_utc":"20:45"}')
ON CONFLICT DO NOTHING;

-- Multi-worker safety during signal-only rollout. Execution remains exclusive
-- for a broker account and symbol, irrespective of worker identity.
CREATE UNIQUE INDEX IF NOT EXISTS account_one_execution_run ON bot_runs(account_login,account_server,symbol) WHERE actual_state <> 'stopped' AND mode <> 'signals';
CREATE UNIQUE INDEX IF NOT EXISTS account_one_strategy_signal ON bot_runs(account_login,account_server,symbol,strategy_version_id) WHERE actual_state <> 'stopped' AND mode = 'signals';
INSERT INTO strategies(id,name,description) VALUES ('lowkey','Lowkey','Fresh higher-timeframe zone and M3 sweep/structure shift') ON CONFLICT DO NOTHING;
INSERT INTO strategy_versions(id,strategy_id,version,engine_model,manifest)
VALUES ('lowkey_v1','lowkey','1','C2_FRESH_SIGNALS_ONLY',
'{"symbol":"XAUUSD","broker_symbols":["XAUUSD","XAUUSDm","XAUUSDc"],"context":["H1","H4"],"confirmation":"M3","execution_enabled":false}')
ON CONFLICT DO NOTHING;

-- Moses 2024-inspired monitoring only. No execution modes enabled.
INSERT INTO strategies(id,name,description) VALUES ('moses_2024','Moses 2024','Higher-timeframe parent zone and lower-timeframe structure, liquidity and retest') ON CONFLICT DO NOTHING;
INSERT INTO strategy_versions(id,strategy_id,version,engine_model,manifest)
VALUES ('moses_2024_v1','moses_2024','1','MOSES_2024_PARENT_STRUCTURE_V1',
'{"symbol":"XAUUSD","broker_symbols":["XAUUSD","XAUUSDm","XAUUSDc"],"context":["M15","M30"],"confirmation":["M1","M5"],"execution_enabled":false,"execution_modes":["signals"]}')
ON CONFLICT DO NOTHING;

-- Synthetic execution diagnostic; deliberately not a market strategy.
INSERT INTO strategies(id,name,description) VALUES ('execution_probe','Execution Test','Synthetic random demonstration signals; demo only') ON CONFLICT DO NOTHING;
INSERT INTO strategy_versions(id,strategy_id,version,engine_model,manifest)
VALUES ('execution_probe_v1','execution_probe','1','SYNTHETIC_EXECUTION_TEST_V1',
'{"symbol":"XAUUSD","execution_modes":["signals","demo"],"interval_seconds":60,"maximum_attempts":3,"maximum_lots":0.01,"maximum_risk_account_currency":5,"hold_seconds":30,"synthetic":true}')
ON CONFLICT DO NOTHING;

-- A database-backed maintenance gate serializes starts against dashboard upgrades.
CREATE TABLE IF NOT EXISTS system_maintenance (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  active BOOLEAN NOT NULL DEFAULT FALSE
);
INSERT INTO system_maintenance(id,active) VALUES(1,FALSE) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS system_resync (
  worker_id TEXT PRIMARY KEY,
  requested_at TIMESTAMPTZ NOT NULL,
  baseline_at TIMESTAMPTZ,
  verified_at TIMESTAMPTZ
);

-- A configured machine may supervise isolated, demo-account signals-only children.
-- These rows contain identifiers and expected account identity, never credentials.
CREATE TABLE IF NOT EXISTS worker_slot_hosts (
  worker_id TEXT PRIMARY KEY REFERENCES workers(id),
  observed_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS managed_signal_slots (
  id TEXT PRIMARY KEY,
  parent_id TEXT NOT NULL REFERENCES workers(id),
  slot_number INTEGER NOT NULL CHECK(slot_number BETWEEN 2 AND 4),
  account_login TEXT NOT NULL,
  account_server TEXT NOT NULL,
  account_currency TEXT NOT NULL,
  symbol TEXT NOT NULL,
  pending_strategy TEXT REFERENCES strategy_versions(id),
  requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  assignment_state TEXT NOT NULL DEFAULT 'waiting',
  detail TEXT,
  UNIQUE(parent_id,slot_number)
);
