"""Machine-level credentials: one primary executor, up to seven read-only agent slots.

The Windows processes are isolated because the MT5 Python connection is process-global.
Never starts an extra trading-enabled worker. Existing standalone agents remain supported.
"""
import argparse
import hashlib
import hmac
import os
from pathlib import Path
import subprocess
import sys
import time

from .agent import env_file
from .runtime import Lock


def slot_identity(base, token, number):
    if not 2 <= number <= 8 or "__slot" in base:
        raise ValueError("Invalid signal slot")
    identifier = f"{base}__slot{number}"
    derived = hmac.new(token.encode(), f"soros-slot-v1:{identifier}".encode(),
                       hashlib.sha256).hexdigest()
    return identifier, derived


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", default="worker.env")
    parser.add_argument("--slots", type=int, default=None)
    args = parser.parse_args()
    env_file(args.env)
    slots = args.slots if args.slots is not None else int(os.getenv("SOROS_WORKER_SLOTS", "1"))
    base, token = os.environ.get("SOROS_WORKER_ID", ""), os.environ.get("SOROS_WORKER_TOKEN", "")
    if not 1 <= slots <= 8 or not base or "__slot" in base or len(token) < 32 or "REPLACE_" in token:
        parser.error("Configure the existing primary worker credentials and 1–8 slots")
    root = Path(os.getenv("SOROS_DATA_DIR") or Path.home() / "soros_worker" / base)
    root.mkdir(parents=True, exist_ok=True)
    lock = Lock(root / "slots.lock")
    children = {}
    failures = {}
    try:
        while True:
            for n in range(1, slots + 1):
                if n in children and children[n].poll() is None:
                    continue
                if n in children:
                    failures[n] = failures.get(n, 0) + 1
                    if failures[n] > 3:
                        raise RuntimeError(f"Slot {n} repeatedly exited; inspect supervisor logs.")
                identifier, secret = (base, token) if n == 1 else slot_identity(base, token, n)
                env = os.environ.copy()
                env.update(SOROS_WORKER_ID=identifier, SOROS_WORKER_TOKEN=secret,
                           SOROS_DATA_DIR=str(root if n == 1 else root / "signal-slots" / str(n)))
                if n > 1:
                    for key in ("SOROS_REAL_ARM", "SOROS_REAL_MAX_RISK", "SOROS_REAL_MAX_LOTS"):
                        env.pop(key, None)
                    env["SOROS_SIGNAL_SLOT"] = "1"
                log = root / f"slot-{n}.log"
                with log.open("ab") as file:
                    children[n] = subprocess.Popen([sys.executable, "-m", "soros_engine.agent",
                                                    "--env", os.devnull],
                                                    env=env, stdin=subprocess.DEVNULL,
                                                    stdout=file, stderr=file)
                print(f"Started {identifier} ({'primary' if n == 1 else 'signals only'})", flush=True)
            time.sleep(5)
    except KeyboardInterrupt:
        pass
    finally:
        # Never terminate strategy children directly: they detect expired leases.
        # Stop supervisors, which in turn stops new-entry lease renewal.
        for p in children.values():
            if p.poll() is None:
                p.terminate()
        lock.close()


if __name__ == "__main__":
    main()
