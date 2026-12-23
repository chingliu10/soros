"""Read-only Gold OHLC exporter for the frozen Lowkey Pyramid V1 holdout.
Run with the Deriv MT5 terminal open. Python 3.8+, MetaTrader5.
No orders, credentials, trade history, account IDs or ticks are exported.
"""
import argparse
import csv
import json
import math
import tempfile
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc
# History begins earlier than the trade sample for higher-timeframe context.
# (native timeframe, start UTC, request chunk days, nominal seconds)
SPECS = [
    ("M1", "2025-12-01", 7, 60),
    ("M3", "2025-12-01", 14, 180),
    ("H1", "2025-11-01", 30, 3600),
    ("H4", "2025-11-01", 60, 14400),
]
END = datetime(2026, 9, 1, tzinfo=UTC)  # exclusive cutoff
FIELDS = ("time", "open", "high", "low", "close", "tick_volume", "spread", "real_volume")
COVER = ("symbol", "timeframe", "requested_from_utc", "requested_to_exclusive_utc",
         "returned", "saved", "invalid", "excluded_unclosed", "status", "error",
         "first_bar_utc", "last_bar_utc")

def date(s):
    return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=UTC)

def iso(t):
    return datetime.fromtimestamp(int(t), UTC).isoformat()

def nominal_end(t, sec):
    if sec is not None:
        return int(t) + sec
    d = datetime.fromtimestamp(int(t), UTC)
    # Conservative monthly boundary for a native candle; preserve raw bar time.
    if d.month == 12:
        nxt = datetime(d.year + 1, 1, 1, tzinfo=UTC)
    else:
        nxt = datetime(d.year, d.month + 1, 1, tzinfo=UTC)
    # Allow a month bar beginning at a non-midnight broker offset to close
    # no earlier than the following month's calendar boundary.
    return int(nxt.timestamp()) + d.hour*3600 + d.minute*60 + d.second

def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(fields)
        w.writerows(rows)

def symbol_name(mt5, requested):
    info = mt5.symbol_info(requested)
    if info is None:
        available = mt5.symbols_get() or ()
        matches = [s.name for s in available if requested.lower() in s.name.lower()]
        raise RuntimeError("Exact symbol %s not found. Matches: %s" % (requested, matches))
    if not mt5.symbol_select(requested, True):
        raise RuntimeError("Cannot select %s: %s" % (requested, mt5.last_error()))
    return mt5.symbol_info(requested)

def export_frame(mt5, symbol, spec, folder, coverage):
    label, first, days, sec = spec
    tf = getattr(mt5, "TIMEFRAME_" + label)
    start = date(first)
    rows = {}
    d = start
    end_ts = int(END.timestamp())
    while d < END:
        e = min(d + timedelta(days=days), END)
        a, z = int(d.timestamp()), int(e.timestamp())
        quotes = None
        for attempt in range(3):
            # API range upper endpoint is inclusive; subtract one second.
            quotes = mt5.copy_rates_range(symbol, tf, d, e-timedelta(seconds=1))
            error = str(mt5.last_error())
            if quotes is not None and len(quotes):
                break
            if attempt < 2:
                time.sleep(0.75)
        n = 0 if quotes is None else len(quotes)
        kept = []
        invalid = partial = 0
        for r in (() if quotes is None else quotes):
            t = int(r["time"])
            if not a <= t < z:
                invalid += 1
                continue
            close_time = nominal_end(t, sec)
            # Exclude incomplete cutoff-spanning monthly, weekly and other bars.
            if close_time > end_ts:
                partial += 1
                continue
            o,h,l,c = (float(r[k]) for k in ("open","high","low","close"))
            if not all(math.isfinite(x) and x>0 for x in (o,h,l,c)) or h<max(o,l,c) or l>min(o,h,c):
                invalid += 1
                continue
            row = (t,o,h,l,c,int(r["tick_volume"]),int(r["spread"]),int(r["real_volume"]),iso(t),iso(close_time))
            rows[t] = row
            kept.append(t)
        status = ("ERROR" if quotes is None else "EMPTY" if not n else
                  "CUTOFF_ONLY" if not kept and partial == n else
                  "INVALID_OR_EMPTY" if not kept else "RECEIVED")
        coverage.append((symbol,label,d.isoformat(),e.isoformat(),n,len(kept),invalid,partial,status,error,
                         iso(min(kept)) if kept else "",iso(max(kept)) if kept else ""))
        print(symbol,label,d.date(),"to",e.date(),"| saved",len(kept),status,flush=True)
        d = e
    name = "".join(c if c.isalnum() or c in "-_" else "_" for c in symbol)
    out = folder / (name + "_" + label + ".csv")
    write_csv(out, FIELDS + ("bar_open_utc", "nominal_end_utc"), [rows[t] for t in sorted(rows)])
    return dict(symbol=symbol,timeframe=label,requested_start=start.isoformat(),
                requested_end=END.isoformat(),bars=len(rows),
                first_bar=iso(min(rows)) if rows else None,
                last_bar=iso(max(rows)) if rows else None,
                file=out.name)

def self_test():
    assert nominal_end(int(date("2026-12-01").timestamp()),None)==int(date("2027-01-01").timestamp())
    assert nominal_end(int(date("2026-08-31").timestamp()),86400)==int(END.timestamp())
    # Fake API verifies exclusive range, deduplication and partial-bar exclusion.
    class Fake:
        TIMEFRAME_MN1=1
        def copy_rates_range(self,s,tf,a,z):
            return [dict(time=int(date("2026-07-01").timestamp()),open=1,high=2,low=.5,close=1.5,tick_volume=2,spread=1,real_volume=0),
                    dict(time=int(date("2026-08-01").timestamp())+3600,open=1,high=2,low=.5,close=1.5,tick_volume=2,spread=1,real_volume=0)]
        def last_error(self): return (1,"Success")
    with tempfile.TemporaryDirectory() as tmp:
        cov=[]
        result=export_frame(Fake(),"TEST",("MN1","2026-07-01",90,None),Path(tmp),cov)
        assert result["bars"]==1 and cov[0][7]==1
        assert len((Path(tmp)/result["file"]).read_text().splitlines())==2
    print("Self-test passed.")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--gold", default="XAUUSD")
    p.add_argument("--server", default="DerivBVI-Server", help="Exact server from report; change only if verified appropriate")
    p.add_argument("--terminal", help="Optional full MT5 terminal64.exe path")
    p.add_argument("--out", default="lowkey_holdout_deriv.zip")
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    if a.self_test:
        self_test(); return
    out=Path(a.out).resolve()
    if out.suffix.lower()!=".zip" or out.exists():
        p.error("Choose a new ZIP filename using --out")
    import MetaTrader5 as mt5
    ok=mt5.initialize(a.terminal) if a.terminal else mt5.initialize()
    if not ok:
        raise SystemExit("MT5 initialization failed: %s" % (mt5.last_error(),))
    try:
        account=mt5.account_info()
        terminal=mt5.terminal_info()
        if account is None or terminal is None or not terminal.connected:
            raise SystemExit("Log in to Deriv MT5 and ensure terminal is connected.")
        print("CONNECTED SERVER:",account.server,"| Max bars:",terminal.maxbars,flush=True)
        if account.server!=a.server:
            raise SystemExit("Wrong broker server. Connect to "+a.server+"; no data exported.")
        if terminal.maxbars<500000:
            print("WARNING: Max bars is low for this period. Set Max bars in chart to 1000000 (or Unlimited), then restart MT5 if history is missing.",flush=True)
        with tempfile.TemporaryDirectory(prefix="lowkey_holdout_") as tmp:
            folder=Path(tmp); coverage=[]; results=[]; syminfo=[]; errors=[]
            for sym in (a.gold,):
                try:
                    info=symbol_name(mt5,sym)
                except RuntimeError as exc:
                    print(exc,flush=True); errors.append(str(exc));continue
                syminfo.append(dict(symbol=sym,point=info.point,digits=info.digits,
                                    tick_size=info.trade_tick_size,contract_size=info.trade_contract_size))
                print("Checking representative M1 days in each holdout month...",flush=True)
                for month in range(1,9):
                    d=datetime(2026,month,16,tzinfo=UTC)
                    while d.weekday()>=5:d+=timedelta(days=1)
                    q=mt5.copy_rates_range(sym,mt5.TIMEFRAME_M1,d,d+timedelta(days=1,seconds=-1))
                    print("PROBE",d.date(),"M1",0 if q is None else len(q),mt5.last_error(),flush=True)
                print("Exporting Gold warm-up and Jan-Aug holdout; a missing month is reported, not silently replaced.",flush=True)
                for spec in SPECS:
                    try:
                        results.append(export_frame(mt5,sym,spec,folder,coverage))
                    except Exception as exc:
                        msg="%s %s: %s"%(sym,spec[0],exc)
                        errors.append(msg); print("ERROR",msg,flush=True)
            write_csv(folder/"coverage.csv",COVER,coverage)
            missing=[r for r in results if not r["bars"]]
            issues=[dict(symbol=r[0],timeframe=r[1],start=r[2],end=r[3],status=r[8]) for r in coverage if r[8] not in ("RECEIVED","CUTOFF_ONLY")]
            metadata=dict(server=account.server,max_bars=terminal.maxbars,symbols=syminfo,
                 validation_start_utc="2026-01-01T00:00:00+00:00",validation_end_exclusive_utc=END.isoformat(),
                 cutoff_exclusive_utc=END.isoformat(),timeframes=results,errors=errors,
                 empty_timeframes=missing,coverage_issues=issues,
                 note="Native bars from MT5, UTC request dates and API raw timestamps. Nominal ends are a conservative availability approximation; validate broker time alignment and market gaps before using. No cutoff-spanning candles, no tick data, no trading account details.",
                 limitation="Received bars do not guarantee complete history; audit coverage and actual trade price matches.")
            (folder/"metadata.json").write_text(json.dumps(metadata,indent=2),encoding="utf-8")
            out.parent.mkdir(parents=True,exist_ok=True)
            with zipfile.ZipFile(out,"x",compression=zipfile.ZIP_DEFLATED) as z:
                for file in sorted(folder.iterdir()):z.write(file,file.name)
            print("SAVED:",out,flush=True)
            print("Nonempty timeframes:",sum(r["bars"]>0 for r in results),"/",len(SPECS),"| coverage issues:",len(issues),"| errors:",len(errors))
            if errors or missing or issues:
                print("WARNING: partial data possible. Send the ZIP even if it contains missing history reports.")
    finally:
        mt5.shutdown()

if __name__=="__main__":
    main()
