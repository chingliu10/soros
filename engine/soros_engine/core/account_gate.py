"""Conservative account-wide admission guard shared by all order runners."""
import hashlib
from pathlib import Path
from .common import NotReady, SafetyStop


def account_lock_path(login, server, home=None):
    key = hashlib.sha256(f"{login}\n{server}".encode()).hexdigest()[:32]
    root = Path(home or Path.home()) / "soros_execution_locks"
    root.mkdir(parents=True, exist_ok=True)
    return root / (key + ".lock")


def account_positions(mt5):
    rows = mt5.positions_get()
    if rows is None:
        raise NotReady("Account positions unavailable")
    return list(rows)


def account_orders(mt5):
    rows = mt5.orders_get()
    if rows is None:
        raise NotReady("Account orders unavailable")
    return list(rows)


def require_exclusive_account(mt5, owned=()):
    allowed = {int(x) for x in owned}
    if any(int(p.ticket) not in allowed for p in account_positions(mt5)):
        raise SafetyStop("Unmanaged account position blocks new exposure")
    if account_orders(mt5):
        raise SafetyStop("Active account order blocks new exposure")
