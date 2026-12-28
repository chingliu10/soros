"""Synthetic diagnostic, not a market strategy. Demo account only."""
import secrets

STRATEGY_ID = 'execution_probe_v1'
DISPLAY_NAME = 'Execution Test'
RUNNER_MODULE = 'soros_engine.runtime'
DEMO_ONLY = True
SIGNALS_ONLY = False
MODEL_VERSION = 'SYNTHETIC_EXECUTION_TEST_V1'
COMMENT_PREFIX = 'TEST'
REWARD_RISK = 1.0
MAX_HOURS = 30 / 3600
INTERVAL_MS = 60_000
MAX_ATTEMPTS = 3
MAX_LOTS = 0.01
MAX_RISK = 5.0

def policy_deadline(open_ms, max_hours=None, for_entry=True):
    return int(open_ms) + 30_000

def synthetic_plan(tick, info, side=None):
    side = secrets.choice((-1, 1)) if side is None else side
    if side not in (-1, 1):
        raise ValueError('Invalid synthetic side')
    entry = float(tick.ask if side == 1 else tick.bid)
    spread = float(tick.ask - tick.bid)
    step = float(info.trade_tick_size)
    broker_distance = float(info.trade_stops_level) * float(info.point)
    distance = max(1.0, spread + broker_distance + 4 * step)
    return dict(direction=side, side='BUY' if side == 1 else 'SELL',
                raw_stop=entry-side*distance, decision_ms=int(tick.time_msc),
                decision_bid=float(tick.bid), decision_ask=float(tick.ask),
                synthetic=True, strategy=STRATEGY_ID)
