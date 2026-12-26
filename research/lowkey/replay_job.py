"""Offline historical lab for the frozen Lowkey Pyramid V1.

No broker API, no live trading. Uses exactly the original research functions.
Dates are UTC, end exclusive; original 25h entry cutoff, seven-day warm-up.
"""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import zipfile

import numpy as np
import pandas as pd
import mt5_lowkey_historical_research as base
import lowkey_pyramid_v1 as pyramid


def file_hash(p):
    with open(p, "rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def run(source, start, end):
    a, b = base.stamp(start), base.stamp(end)
    if not 2 * 86400 <= b-a <= 366 * 86400:
        raise ValueError("Select a range of 2–366 days (end exclusive).")
    source = Path(source)
    digest = file_hash(source)
    pyramid.selftest()
    base.self_test()
    with zipfile.ZipFile(source) as z:
        # No extraction; accept only known archive names and bounded decompressed size.
        required = {"metadata.json", *["XAUUSD_" + tf + ".csv" for tf in ("M1", "M3", "H1", "H4")]}
        if any(z.namelist().count(n) != 1 for n in required):
            raise ValueError("Missing or duplicate required candle files.")
        if sum(z.getinfo(n).file_size for n in required) > 300_000_000:
            raise ValueError("Dataset exceeds the replay import limit.")
        metadata = json.loads(z.read("metadata.json"))
        if metadata.get("server") != "DerivBVI-Server" or not any(
            x.get("symbol") == "XAUUSD" and x.get("point") == .01 and x.get("contract_size") == 100
            for x in metadata.get("symbols", [])
        ):
            raise ValueError("This frozen replay supports verified Deriv XAUUSD point=.01, contract=100 only.")
        bars = {tf: base.Series(z, "XAUUSD", tf) for tf in ("M1", "M3", "H1", "H4")}
    m = bars["M1"]
    if m.t[0] > a-7*86400 or m.t[-1]+60 < b-3*86400:
        raise ValueError("Missing seven-day warm-up or end coverage. Choose another dataset/date range.")
    # Audit calendar month coverage and compare native M3 to complete M1 aggregations.
    relevant = (m.t >= a) & (m.t < b)
    times = pd.to_datetime(m.t[relevant], unit="s", utc=True)
    months = pd.Series(times.strftime("%Y-%m")).value_counts().sort_index()
    wanted = pd.date_range(pd.Timestamp(start).to_period("M").start_time,
                           (pd.Timestamp(end)-pd.Timedelta(days=1)).to_period("M").start_time, freq="MS")
    if any(d.strftime("%Y-%m") not in months for d in wanted):
        raise ValueError("A requested calendar month has no M1 data.")
    if np.any(m.sp < 0):
        raise ValueError("Invalid negative historical spread.")
    data = pd.DataFrame(dict(t=m.t, o=m.o, h=m.h, l=m.l, c=m.c))
    data["bucket"] = data.t//180*180
    ag = data.groupby("bucket").agg(n=("t","size"), first=("t","min"), last=("t","max"),
                                    o=("o","first"), h=("h","max"), l=("l","min"), c=("c","last"))
    ref = bars["M3"]
    native = pd.DataFrame(dict(o=ref.o,h=ref.h,l=ref.l,c=ref.c), index=ref.t)
    valid = ag[(ag.n==3)&(ag["first"]==ag.index)&(ag["last"]==ag.index+120)].join(
        native, how="inner", lsuffix="_m1", rsuffix="_m3")
    delta = np.max(np.abs(np.column_stack([valid[k+"_m1"]-valid[k+"_m3"] for k in "ohlc"])),axis=1)
    if len(delta)<100 or (delta>.011).mean()>.01:
        raise ValueError("Native M3 and M1 quotes do not match reliably.")
    zones = {tf:base.zone_list(bars[tf], m) for tf in ("H1","H4")}
    cut = b-25*3600
    candidates = [e for e in base.make_events(bars,zones,"C2_HTF_M3_ENGINEERING",a,cut,.01) if e["fresh"]]
    rows=[]
    if candidates:
        events = pd.DataFrame(candidates).sort_values("t")
        feed = pyramid.Feed(source)
        for e, _ in pyramid.select_events(events,feed,2.):
            r = pyramid.simulate(e,feed,pyramid.PLANS["B_ONE_ADD"],2.,True)
            rows.append(dict(t=int(e.t),side="BUY" if e.side==1 else "SELL",zone_tf=e.zone_tf,**r))
    equity=peak=dd=0.
    wins=resolved=unknown=0
    trades=[]
    for r in rows:
        status=r["status"]
        net=(r["R"]-.05*r["budget_used"]) if status=="RESOLVED" else (-1.05*r["budget_used"] if status=="FILLED_UNKNOWN" else 0.)
        equity+=net;peak=max(peak,equity);dd=max(dd,peak-equity)
        resolved+=status=="RESOLVED";unknown+=status=="FILLED_UNKNOWN";wins+=status=="RESOLVED" and net>0
        def val(v):
            if isinstance(v,(float,np.floating)) and not math.isfinite(v):return None
            if isinstance(v,np.generic):return v.item()
            return v
        trades.append({k:val(v) for k,v in dict(r,time=base.iso(r["t"]),exit_utc=base.iso(r["exit_time"]) if math.isfinite(r["exit_time"]) else None,stress_R=net,cumulative_R=equity).items()})
    if file_hash(source) != digest:
        raise ValueError("Historical dataset changed during replay.")
    return dict(model="C2_FRESH / B_ONE_ADD / BASKET_BE_2R",mode="OFFLINE_OHLC_RESEARCH",
                start_utc=base.iso(a),end_exclusive_utc=base.iso(b),signal_cutoff_utc=base.iso(cut),
                broker=metadata["server"],symbol="XAUUSD",dataset_sha256=digest,
                code_sha256={Path(p).name:file_hash(p) for p in (base.__file__,pyramid.__file__,__file__)},
                coverage={str(k):int(v) for k,v in months.items()},
                compared_M3=len(delta),matched_M3=int(sum(delta<.011)),
                candidates=len(candidates),scheduled=len(rows),resolved=resolved,unknown=unknown,
                win_pct=round(100*wins/resolved,2) if resolved else None,
                stress_R=equity,max_drawdown_R=dd,trades=trades)


def write_tape(source, start, end, out):
    """Immutable, minute-close playback for the offline report (not tick simulation)."""
    a,b=base.stamp(start),base.stamp(end)
    directory=Path(out).parent/"tape"
    directory.mkdir(parents=True,exist_ok=True)
    chunk=[];index=[];count=0
    def flush():
        if not chunk:return
        k=len(index)
        (directory/f"chunk-{k:05d}.json").write_text(json.dumps(chunk,separators=(",",":"),allow_nan=False),encoding="utf8")
        index.append(dict(chunk=k,first=chunk[0][0],last=chunk[-1][0],count=len(chunk)))
        chunk.clear()
    with zipfile.ZipFile(source) as z:
        import io
        with io.TextIOWrapper(z.open("XAUUSD_M1.csv"),encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                t=int(row["time"])
                if a<=t<b:
                    chunk.append([t+60,*[float(row[k]) for k in ("open","high","low","close")]])
                    count+=1
                    if len(chunk)==720:flush()
    flush()
    (directory/"index.json").write_text(json.dumps(dict(chunks=index,count=count,time_basis="UTC_M1_CLOSE"),separators=(",",":")),encoding="utf8")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--zip",required=True)
    p.add_argument("--start",required=True)
    p.add_argument("--end",required=True)
    p.add_argument("--out",required=True)
    a=p.parse_args()
    result=run(a.zip,a.start,a.end)
    out=Path(a.out)
    write_tape(a.zip,a.start,a.end,out)
    if file_hash(a.zip)!=result["dataset_sha256"]:raise ValueError("Dataset changed while preparing playback")
    tmp=out.with_suffix(".tmp")
    tmp.write_text(json.dumps(result,allow_nan=False,indent=2),encoding="utf8")
    tmp.replace(out)


if __name__=="__main__":
    main()
