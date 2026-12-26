"""Machine-level credentials and isolated signal/demo-account processes.

One registration per machine. Additional demo accounts use explicit independent
terminal paths and expected logins, never real mode. No password in this config.
"""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .agent import env_file
from .runtime import Lock


def slot_identity(base, token, number, role="slot"):
    if not 2 <= number <= 8 or any(x in base for x in ("__slot","__demo")) or role not in ("slot","demo"):
        raise ValueError("Invalid worker slot")
    identifier = f"{base}__{role}{number}"
    derived = hmac.new(token.encode(), f"soros-slot-v1:{identifier}".encode(),
                       hashlib.sha256).hexdigest()
    return identifier, derived


def demo_config(raw, primary_terminal):
    rows=json.loads(raw or "[]")
    if not isinstance(rows,list) or len(rows)>7:raise ValueError("Configure up to seven extra demo terminals")
    seen_paths={str(Path(primary_terminal).resolve()).casefold()} if primary_terminal else set()
    seen_accounts=set();out=[]
    for row in rows:
        if not isinstance(row,dict) or set(row)!={"terminal","symbol","login","server"}:raise ValueError("Demo terminal needs terminal, symbol, login, server")
        if not isinstance(row["terminal"],str) or not Path(row["terminal"]).is_absolute() or not Path(row["terminal"]).is_file():raise ValueError("Specify a distinct existing terminal64.exe path")
        path=str(Path(row["terminal"]).resolve());key=path.casefold()
        login=str(row["login"]);server=row["server"]
        if not login.isdigit() or not isinstance(server,str) or not server.strip():raise ValueError("Expected demo account identity required")
        if row["symbol"] not in ("XAUUSD","XAUUSDm","XAUUSDc"):raise ValueError("Unsupported symbol")
        if key in seen_paths or (login,server) in seen_accounts:raise ValueError("Duplicate terminal or account")
        seen_paths.add(key);seen_accounts.add((login,server))
        out.append(dict(terminal=path,symbol=row["symbol"],login=login,server=server))
    if out and not primary_terminal:raise ValueError("Set SOROS_TERMINAL explicitly for the primary before configuring extra terminals")
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", default="worker.env")
    parser.add_argument("--slots", type=int, default=None)
    args = parser.parse_args()
    env_file(args.env)
    slots = args.slots if args.slots is not None else int(os.getenv("SOROS_WORKER_SLOTS", "1"))
    base, token = os.environ.get("SOROS_WORKER_ID", ""), os.environ.get("SOROS_WORKER_TOKEN", "")
    if not 1 <= slots <= 8 or not base or any(x in base for x in ("__slot","__demo")) or len(token) < 32 or "REPLACE_" in token:
        parser.error("Configure the existing primary worker credentials and 1–8 slots")
    try:democfg=demo_config(os.getenv("SOROS_DEMO_TERMINALS_JSON"),os.getenv("SOROS_TERMINAL"))
    except (ValueError,OSError) as e:parser.error(str(e))
    specs=[("primary",1,None)]+[("slot",n,None) for n in range(2,slots+1)]+[("demo",n,c) for n,c in enumerate(democfg,2)]
    root = Path(os.getenv("SOROS_DATA_DIR") or Path.home() / "soros_worker" / base)
    root.mkdir(parents=True, exist_ok=True)
    lock = Lock(root / "slots.lock")
    children = {}
    failures = {}
    try:
        while True:
            for role,n,cfg in specs:
                key=f"{role}-{n}"
                if key in children and children[key].poll() is None:continue
                if key in children:
                    failures[key]=failures.get(key,0)+1
                    if failures[key]>=4:
                        if failures[key]==4:print(f"{key} stopped after repeated exits; other agents continue.",flush=True)
                        continue
                identifier,secret=(base,token) if role=="primary" else slot_identity(base,token,n,role)
                env=os.environ.copy()
                env.update(SOROS_WORKER_ID=identifier,SOROS_WORKER_TOKEN=secret,
                           SOROS_DATA_DIR=str(root if role=="primary" else root/role/str(n)))
                if role!="primary":
                    for k in ("SOROS_REAL_ARM","SOROS_REAL_MAX_RISK","SOROS_REAL_MAX_LOTS","SOROS_SIGNAL_SLOT","SOROS_DEMO_SLOT"):
                        env.pop(k,None)
                    if role=="slot":
                        env["SOROS_SIGNAL_SLOT"]="1"
                        env["SOROS_DATA_DIR"]=str(root/"signal-slots"/str(n))
                    else:
                        env.update(SOROS_DEMO_SLOT="1",SOROS_TERMINAL=cfg["terminal"],SOROS_SYMBOL=cfg["symbol"],
                                   SOROS_EXPECTED_LOGIN=cfg["login"],SOROS_EXPECTED_SERVER=cfg["server"])
                with (root/f"{key}.log").open("ab") as file:
                    children[key]=subprocess.Popen([sys.executable,"-m","soros_engine.agent","--env",os.devnull],
                                                    env=env,stdin=subprocess.DEVNULL,stdout=file,stderr=file)
                print(f"Started {identifier} ({role})",flush=True)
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
