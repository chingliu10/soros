"""Read-only account telemetry, shared by idle supervisor and running engine."""
import math
from datetime import datetime, timezone

MAX_POSITIONS = 200

def finite(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None

def account_snapshot(mt5, account):
    result = dict(login=str(account.login), server=str(account.server), mode=int(account.trade_mode),
                  currency=str(account.currency), balance=finite(getattr(account, 'balance', None)),
                  equity=finite(getattr(account, 'equity', None)),
                  observed_at=datetime.now(timezone.utc).isoformat(),
                  floating_profit=finite(getattr(account, 'profit', None)),
                  position_count=None, positions=None)
    # A positions_get failure is not an empty account. Keep monitoring failure
    # isolated from the execution loop and report unavailable data explicitly.
    try:
        positions = mt5.positions_get()
        if positions is None:
            return result
        rows = []
        for p in positions[:MAX_POSITIONS]:
            kind = int(p.type)
            side = 'BUY' if kind == mt5.POSITION_TYPE_BUY else 'SELL' if kind == mt5.POSITION_TYPE_SELL else 'UNKNOWN'
            rows.append(dict(ticket=str(p.ticket), symbol=str(p.symbol), side=side,
                             volume=finite(p.volume), entry=finite(p.price_open),
                             current=finite(p.price_current), sl=finite(p.sl), tp=finite(p.tp),
                             profit=finite(p.profit), swap=finite(p.swap), magic=str(p.magic),
                             opened_at=datetime.fromtimestamp(int(p.time),timezone.utc).isoformat()))
        # Fail closed if the operator changes the terminal's account mid-read.
        after = mt5.account_info()
        if after is None or (str(after.login),str(after.server),int(after.trade_mode)) != (result['login'],result['server'],result['mode']):
            return result
        result.update(position_count=len(positions), positions=rows)
    except Exception:
        pass
    return result
