"""Lowkey Model B demo execution candidate. Never accepts a real account."""
import argparse
import math
import sys
import time
from pathlib import Path

import numpy as np

from .brokers.monitoring import account_snapshot
from .brokers.mt5 import check_request, deal_request, side_of
from .core.account_gate import account_lock_path, account_positions, account_orders, require_exclusive_account
from .core.common import NotReady, SafetyStop, stamp
from .core.risk import calc_risk, size_volume, same_price, rounded, valid_protection, dec
from .lowkey_signals import control_action, monitor_module, verify_demo
from .runtime import Store, Lock, fresh_tick, get_rates, nowms, validate_args

MAGIC = 26012192
GRID = .01
HOLD_MS = 8 * 3600000
WINDOW_MS = 10000


def protection(side, entry, stop):
    stop = rounded(stop, GRID, up=side == -1)
    d = side * (dec(entry)-dec(stop))
    if d <= 0:
        raise SafetyStop("Structural stop is on the wrong side")
    return stop, rounded(dec(entry) + side * 2 * d, GRID, up=side == 1)


def weighted_stop(side, legs, old):
    average=sum(dec(x["entry"])*dec(x["volume"]) for x in legs)/sum(dec(x["volume"]) for x in legs)
    level=rounded(average, GRID, up=side==1)
    return max(old,level) if side==1 else min(old,level)


def add_allowed(c, side, prev, current_exit, current_entry, direction):
    d=side*(c["entry"]-c["origin_stop"])
    return (d>0 and len(c["legs"])==1 and direction==side and
            side*(prev-c["entry"])>=.5*d and side*(current_exit-c["entry"])>=.5*d and
            side*(current_entry-c["legs"][-1]["entry"])>=GRID-1e-9 and
            side*(c["target"]-current_entry)>0 and side*(current_entry-c["origin_stop"])>0)


def closed_confirmation(mt5, symbol, close, side):
    """Read only completed native bars; previous exit quote uses lagged spread."""
    m1=get_rates(mt5,symbol,mt5.TIMEFRAME_M1,60,close,1)
    m3=get_rates(mt5,symbol,mt5.TIMEFRAME_M3,180,close,1)
    if len(m1)<2 or len(m3)<4 or not np.array_equal(m1["time"][-2:], [close-120,close-60]):
        raise NotReady("Recent M1 confirmation has gaps")
    if not np.array_equal(m3["time"][-4:],close-np.arange(4,0,-1)*180):
        raise NotReady("Recent M3 confirmation has gaps")
    point=float(mt5.symbol_info(symbol).point)
    prev=float(m1["close"][-1])+ (float(m1["spread"][-2])*point if side==-1 else 0)
    b=m3[-4:]
    direction=1 if b["close"][-1]>max(b["high"][:-1]) else -1 if b["close"][-1]<min(b["low"][:-1]) else 0
    return prev,direction


class Basket:
    def __init__(self, mt5, args, store):
        self.m,self.a,self.st=mt5,args,store
        self.s=store.data
        self.s.setdefault("reference",None)
        self.s.setdefault("last_management_bar",0)
        self.last_heartbeat=0
        self.last_action=None
        self.last_reason=None
        self._reference_seen=None

    def account(self, execute=False):
        ac,term=verify_demo(self.m,self.a)
        if ac is None:raise NotReady("Demo terminal disconnected")
        if int(ac.margin_mode)!=getattr(self.m,"ACCOUNT_MARGIN_MODE_RETAIL_HEDGING",2):
            raise SafetyStop("Lowkey basket requires a hedging demo account")
        if execute and not(ac.trade_allowed and ac.trade_expert and term.trade_allowed and not getattr(term,"tradeapi_disabled",False)):
            raise NotReady("Demo trading permissions disabled")
        return ac,term

    def info(self):
        info=self.m.symbol_info(self.a.symbol)
        if not info or info.point<=0 or info.trade_tick_size<=0 or not math.isclose(GRID/info.trade_tick_size,round(GRID/info.trade_tick_size),abs_tol=1e-7):
            raise SafetyStop("Broker price grid incompatible with frozen Lowkey grid")
        return info

    def action(self):
        return control_action(self.a.control_file,self.a.run_id)

    def tick(self):
        return fresh_tick(self.m,self.a.symbol)

    def halt(self,msg):
        if self.s.get("halt")!=msg:self.st.halt(msg)

    def own(self,p):
        return int(p.magic)==MAGIC and str(p.symbol)==self.a.symbol

    def match(self,p,leg,side):
        return self.own(p) and int(p.ticket)==int(leg["ticket"]) and side_of(self.m,p)==side

    def done(self,result):
        return result is not None and int(result.retcode) in (self.m.TRADE_RETCODE_DONE,self.m.TRADE_RETCODE_DONE_PARTIAL)

    def send(self, req, intent):
        """Persist before any order submission. One submission; no ambiguous retry."""
        self.account(True)
        if self.s["pending"]:raise SafetyStop("A broker request remains unresolved")
        if intent["kind"]=="entry" and self.action()!="RUN":
            raise NotReady("Entry lease expired")
        self.s["pending"]=intent;self.st.save()
        self.st.log("SEND_"+intent["kind"].upper(),request=req)
        result=self.m.order_send(req)
        self.st.log("RESULT_"+intent["kind"].upper(),result=str(result))
        if not self.done(result):
            self.halt("Uncertain Lowkey broker "+intent["kind"]+"; reconcile, never blindly retry")
        return result

    def close_event(self,leg):
        deals=self.m.history_deals_get(position=int(leg["identifier"]))
        if not deals:
            self.st.log("CLOSED_HISTORY_UNAVAILABLE",ticket=leg["ticket"],campaign=leg["campaign"])
            return
        self.st.log("POSITION_CLOSED",ticket=leg["ticket"],campaign=leg["campaign"],
                    initial_estimated_risk=leg["estimated_risk"],currency=self.account()[0].currency,
                    net_account_currency=sum(float(getattr(d,k,0)) for d in deals for k in ("profit","commission","swap","fee")))

    def attach(self,p,pending):
        c=self.s["active"]
        n=pending["leg"]
        if (not self.own(p) or side_of(self.m,p)!=pending["side"] or not str(p.comment).startswith(pending["comment"])
            or int(p.time_msc)<pending["submitted_ms"]-3000):
            self.halt("Unexpected fill identity");return
        side=pending["side"];entry=float(p.price_open);volume=float(p.volume)
        # Persist ticket before amendments, exits or monetary validation.
        if n==0:
            c=dict(id=pending["campaign"],side=side,entry=entry,origin_stop=pending["origin_stop"],
                   stop=pending["stop"],target=pending["target"],deadline=pending["close_ms"]+HOLD_MS,
                   legs=[],armed=False,added=False,force_close=False,
                   risk_money=pending["risk_money"],max_lots=pending["max_lots"])
            self.s["active"]=c
        if not c or len(c["legs"])!=n:
            self.halt("Fill inconsistent with persisted campaign");return
        leg=dict(ticket=int(p.ticket),identifier=int(getattr(p,"identifier",p.ticket)),entry=entry,volume=volume,
                 campaign=c["id"],estimated_risk=None,sl=float(p.sl),tp=float(p.tp),closed=False)
        c["legs"].append(leg);c["added"]=n==1;self.s["pending"]=None;self.st.save()
        try:
            info=self.info()
            if n==0:c["origin_stop"],c["target"]=protection(side,entry,c["origin_stop"])
            leg["estimated_risk"]=calc_risk(self.m,self.a.symbol,side,volume,entry,c["origin_stop"])
            self.st.save()
            self.st.log("FILL_CONFIRMED",ticket=leg["ticket"],campaign=c["id"],side="BUY" if side==1 else "SELL",
                        actual_entry=entry,volume=volume,stop=c["stop"],target=c["target"],estimated_risk=leg["estimated_risk"],currency=self.account()[0].currency)
            if (leg["estimated_risk"]>c["risk_money"]*.5+1e-8 or volume>pending["volume"]+1e-9 or
                    sum(x["volume"] for x in c["legs"])>c["max_lots"]+1e-9 or
                    sum(x["estimated_risk"] for x in c["legs"])>c["risk_money"]+1e-8):
                raise SafetyStop("Filled basket exceeds configured risk or volume")
            if n==1 and (side*(entry-c["legs"][0]["entry"])<GRID-1e-8 or side*(c["target"]-entry)<=0):
                raise SafetyStop("Add fill was not favourable or crossed target")
            if not same_price(p.sl,c["stop"],info.trade_tick_size) or not p.tp:
                raise SafetyStop("Broker did not confirm protective levels")
            if c["armed"]:
                c["stop"]=weighted_stop(side,c["legs"],c["stop"])
            self.st.save()
            if same_price(p.sl,c["stop"],info.trade_tick_size) and same_price(p.tp,c["target"],info.trade_tick_size):
                self.st.log("PROTECTION_VERIFIED",ticket=leg["ticket"],sl=p.sl,tp=p.tp,campaign=c["id"])
        except (NotReady,SafetyStop) as e:
            c["force_close"]=True;self.st.save();self.halt(str(e))
        # Reconciliation verifies/sets the actual first-fill target before any further entry.

    def request_close(self,p,leg,reason):
        info=self.info();tick=self.tick();c=self.s["active"]
        if not self.match(p,leg,c["side"]):raise SafetyStop("Refusing foreign close")
        req=deal_request(self.m,self.a.symbol,info,-c["side"],p.volume,tick,self.a.max_slippage,
                         "LK_EXIT",position=p.ticket);req["magic"]=MAGIC
        req=check_request(self.m,req,info)
        r=self.send(req,dict(kind="close",ticket=leg["ticket"],volume=float(p.volume),reason=reason))
        if self.done(r):
            self.s["pending"]["ack"]=True;self.st.save()

    def amend(self,p,leg,c):
        info=self.info();tick=self.tick();side=c["side"]
        if not self.match(p,leg,side):raise SafetyStop("Refusing foreign modification")
        if not valid_protection(side,c["stop"],c["target"],tick,info,True):
            c["force_close"]=True;self.st.save();self.halt("Basket stop/target crossed or frozen")
            return
        req=dict(action=self.m.TRADE_ACTION_SLTP,symbol=self.a.symbol,position=int(p.ticket),
                 sl=c["stop"],tp=c["target"],magic=MAGIC)
        req=check_request(self.m,req,info,False)
        self.send(req,dict(kind="amend",ticket=leg["ticket"],sl=c["stop"],tp=c["target"],submitted_ms=nowms()))

    def reconcile(self):
        """Return whether flat, unambiguous and eligible for new exposure."""
        self.account()
        rows=account_positions(self.m)
        ours=[p for p in rows if self.own(p)]
        pending=self.s.get("pending");c=self.s.get("active")
        if pending and pending["kind"]=="entry":
            found=[p for p in ours if str(p.comment).startswith(pending["comment"])]
            if len(found)==1:
                self.attach(found[0],pending)
            else:self.halt("Entry unresolved; inspect MT5 history before clearing")
            return False
        if not c:
            if ours:self.halt("Untracked Lowkey ticket on account")
            return not self.s.get("halt") and not pending and not rows and not account_orders(self.m)
        live={int(p.ticket):p for p in ours}
        known={x["ticket"] for x in c["legs"] if not x["closed"]}
        if set(live)-known:
            self.halt("Unexpected Lowkey ticket; no automatic modification of unknown positions")
            return False
        for leg in c["legs"]:
            if leg["closed"]:continue
            p=live.get(leg["ticket"])
            if p is None:
                self.close_event(leg);leg["closed"]=True;c["force_close"]=True
                if pending and pending.get("ticket")==leg["ticket"]:
                    self.s["pending"]=None;pending=None
                self.st.save()
            elif not self.match(p,leg,c["side"]):
                self.halt("Position identity changed");return False
        if all(x["closed"] for x in c["legs"]):
            if self.s.get("pending"):return False
            self.st.log("CAMPAIGN_CLOSED",campaign=c["id"],legs=len(c["legs"]))
            self.s["active"]=None;self.st.save();return False
        if pending:
            p=live.get(pending["ticket"])
            if p is None:return False
            leg=next(x for x in c["legs"] if x["ticket"]==pending["ticket"])
            if pending["kind"]=="amend":
                if same_price(p.sl,pending["sl"],self.info().trade_tick_size) and same_price(p.tp,pending["tp"],self.info().trade_tick_size):
                    leg.update(sl=float(p.sl),tp=float(p.tp));self.s["pending"]=None;self.st.save()
                    self.st.log("PROTECTION_VERIFIED",ticket=leg["ticket"],sl=p.sl,tp=p.tp,campaign=c["id"])
                else:
                    # Never resend the uncertain modification. Existing protection may still be in place.
                    self.halt("Unconfirmed basket amendment; inspect broker position")
                    if nowms()-pending.get("submitted_ms",nowms())>10000:
                        # A ticket-specific SLTP request cannot create a new
                        # position; stop further amendments and flatten known legs.
                        c["force_close"]=True;self.s["pending"]=None;self.st.save()
                return False
            if pending["kind"]=="close":
                if float(p.volume)<pending["volume"]-1e-9:
                    leg["volume"]=float(p.volume);self.s["pending"]=None;self.st.save()
                else:self.halt("Unconfirmed close; no repeated submission")
                return False
        for leg in c["legs"]:
            if leg["closed"]:continue
            p=live[leg["ticket"]]
            if abs(p.volume-leg["volume"])>1e-9:
                c["force_close"]=True;self.halt("Basket volume changed outside managed workflow")
            if not p.sl or not p.tp:
                c["force_close"]=True;self.halt("Missing broker protection")
            if c["force_close"] or nowms()>=c["deadline"]:
                self.st.save();self.request_close(p,leg,"TIME_OR_BASKET_EXIT");return False
            step=self.info().trade_tick_size
            if not same_price(p.sl,c["stop"],step) or not same_price(p.tp,c["target"],step):
                # Do not silently accept outside changes. A known difference from
                # the last verified levels is only valid during a managed transition.
                if not same_price(p.sl,leg["sl"],step) or not same_price(p.tp,leg["tp"],step):
                    c["force_close"]=True;self.st.save();self.halt("Broker protection changed externally");return False
                self.amend(p,leg,c);return False
        return False

    def open_leg(self,side,stop,close_ms,c=None):
        if self.action()!="RUN" or self.s.get("halt"):raise NotReady("Entries paused")
        self.account(True);info=self.info();tick=self.tick()
        if nowms()-close_ms>WINDOW_MS or int(tick.time_msc)<close_ms:raise NotReady("Entry window expired")
        entry=float(tick.ask if side==1 else tick.bid)
        if tick.ask-tick.bid>self.a.max_spread:raise NotReady("Spread cap")
        if c:
            origin=c["origin_stop"];stop=c["stop"];target=c["target"];n=1
            budget=c["risk_money"];cap=c["max_lots"]-sum(l["volume"] for l in c["legs"])
            owned=[l["ticket"] for l in c["legs"] if not l["closed"]]
        else:
            origin,target=protection(side,entry,stop);stop=origin;n=0
            budget=self.a.risk_money;cap=self.a.max_lots;owned=[]
        require_exclusive_account(self.m,owned)
        if not valid_protection(side,stop,target,tick,info):raise NotReady("Broker protection invalid")
        vol,est=size_volume(self.m,self.a.symbol,info,side,entry,origin,budget*.5,cap,self.a.max_slippage)
        if vol<=0:raise NotReady("Minimum lot exceeds tranche risk/volume cap")
        campaign=c["id"] if c else str(close_ms//1000)
        comment="LK"+campaign+str(n)
        req=deal_request(self.m,self.a.symbol,info,side,vol,tick,self.a.max_slippage,comment,sl=stop,tp=target)
        req["magic"]=MAGIC;req=check_request(self.m,req,info)
        q=self.tick();qentry=float(q.ask if side==1 else q.bid)
        if (nowms()-close_ms>WINDOW_MS or q.ask-q.bid>self.a.max_spread or abs(qentry-entry)>self.a.max_slippage
            or not valid_protection(side,stop,target,q,info) or calc_risk(self.m,self.a.symbol,side,vol,qentry+side*self.a.max_slippage,origin)>budget*.5+1e-8):
            raise NotReady("Entry changed during validation")
        if c and (side*(qentry-c["entry"])<GRID or side*(target-qentry)<=0 or side*(float(q.bid if side==1 else q.ask)-c["entry"])<.5*side*(c["entry"]-origin)):
            raise NotReady("Add condition no longer holds")
        require_exclusive_account(self.m,owned)
        self.send(req,dict(kind="entry",leg=n,side=side,comment=comment,campaign=campaign,
                           origin_stop=origin,stop=stop,target=target,volume=vol,close_ms=close_ms,
                           risk_money=budget,max_lots=self.a.max_lots,submitted_ms=nowms()))

    def reference(self,tick):
        """Static virtual baseline; while unknown after an outage, conservatively reserve to deadline."""
        ref=self.s.get("reference")
        if not ref:return False
        now=int(tick.time_msc)
        if now>=ref["deadline"]:
            self.s["reference"]=None;self._reference_seen=None;self.st.save();return False
        last=self._reference_seen if self._reference_seen is not None else ref["seen"]
        if now-last>60000 and not ref["gap"]:
            ref["gap"]=True;self.st.save()
        self._reference_seen=now
        q=float(tick.bid if ref["side"]==1 else tick.ask)
        if not ref["gap"] and (ref["side"]*(q-ref["stop"])<=0 or ref["side"]*(q-ref["target"])>=0):
            ref["deadline"]=(now//60000+1)*60000
            ref["gap"]=True;self.st.save()
        if now//60000>ref["seen"]//60000:
            ref["seen"]=now;self.st.save()
        return True

    def step(self,monitor):
        ready=self.reconcile()
        ac,term=self.account();action=self.action()
        if action!=self.last_action:self.st.log("CONTROL_STATE",action=action);self.last_action=action
        now=nowms()
        if now-self.last_heartbeat>=15000:
            self.st.log("ENGINE_HEARTBEAT",connected=True,account=account_snapshot(self.m,ac),
                        algo_allowed=bool(term.trade_allowed and ac.trade_allowed and ac.trade_expert and not getattr(term,"tradeapi_disabled",False)),
                        control=action,active=self.s["active"],pending=self.s["pending"],halt=self.s["halt"])
            self.last_heartbeat=now
        if action=="DRAIN" and not self.s.get("active") and not self.s.get("pending") and not any(self.own(p) for p in account_positions(self.m)):
            self.st.log("DRAINED",reason="Lowkey basket flat and no unresolved submission");return False
        tick=self.tick();reserved=self.reference(tick);close=int(tick.time_msc)//180000*180000
        if now-close>WINDOW_MS:return True
        c=self.s.get("active")
        if c and not self.s["pending"] and not c["force_close"] and now< c["deadline"] and close>self.s["last_management_bar"]:
            if self.s["halt"]:return True
            # If any ticket still needs a protection amendment, wait.
            live={int(p.ticket):p for p in account_positions(self.m) if self.own(p)}
            if any(l["closed"] or l["ticket"] not in live or not same_price(live[l["ticket"]].sl,c["stop"],self.info().trade_tick_size)
                   or not same_price(live[l["ticket"]].tp,c["target"],self.info().trade_tick_size) for l in c["legs"]):return True
            if close<=int(c["id"])*1000:return True
            side=c["side"];prev,direction=closed_confirmation(self.m,self.a.symbol,close//1000,side)
            self.s["last_management_bar"]=close;self.st.save()
            q=float(tick.bid if side==1 else tick.ask);entry=float(tick.ask if side==1 else tick.bid)
            if side*(q-c["stop"])<=0 or side*(q-c["target"])>=0:
                c["force_close"]=True;self.st.save();return True
            d=side*(c["entry"]-c["origin_stop"])
            if action=="RUN" and not c["added"] and add_allowed(c,side,prev,q,entry,direction):
                try:self.open_leg(side,c["stop"],close,c)
                except (NotReady,SafetyStop) as e:self.st.log("ADD_SKIPPED",reason=str(e))
            if side*(prev-c["entry"])>=d:c["armed"]=True;self.st.save()
            if c["armed"] and not self.s.get("pending"):
                c["stop"]=weighted_stop(side,c["legs"],c["stop"]);self.st.save()
                if side*(q-c["stop"])<=0:c["force_close"]=True;self.st.save()
            return True
        if not ready or reserved or action!="RUN" or close<=self.s["last_bar"]:return True
        try:decision=monitor.snapshot(self.m,self.a.symbol,self.a.server,30,self.s["last_bar"]//1000)
        except monitor.NotReady as e:raise NotReady(str(e))
        if not decision or decision["bar_close_epoch"]*1000!=close:return True
        self.s["last_bar"]=close;self.st.save()
        self.st.log("BAR_DECISION",strategy="lowkey_v1",stage="C2_FRESH",outcome=decision["outcome"],bar_close_utc=decision["bar_close"])
        for e in decision["signal"]:
            side=int(e["side"]);tick=self.tick();entry=float(tick.ask if side==1 else tick.bid)
            try:stop,target=protection(side,entry,float(e["stop_bid"])+(float(tick.ask-tick.bid) if side==-1 else 0))
            except SafetyStop as ex:self.st.log("SIGNAL_SKIPPED",reason=str(ex));continue
            self.s["reference"]=dict(side=side,stop=stop,target=target,deadline=close+HOLD_MS,seen=int(tick.time_msc),gap=False)
            self._reference_seen=int(tick.time_msc);self.st.save()
            try:self.open_leg(side,stop,close)
            except (NotReady,SafetyStop) as ex:self.st.log("SIGNAL_SKIPPED",reason=str(ex))
            break
        return True

    def run(self,monitor):
        while True:
            try:
                if not self.step(monitor):return
                self.last_reason=None
            except NotReady as e:
                if str(e)!=self.last_reason:self.st.log("WAIT",reason=str(e));self.last_reason=str(e)
            time.sleep(.25)


def main():
    # Signals retain the original read-only runner and state folder.
    if "--mode" in sys.argv and sys.argv[sys.argv.index("--mode")+1]=="signals":
        from .lowkey_signals import main as signals_main
        return signals_main()
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--strategy",choices=["lowkey_v1"],required=True)
    p.add_argument("--mode",choices=["demo"],required=True)
    p.add_argument("--symbol",choices=["XAUUSD","XAUUSDm","XAUUSDc"],required=True)
    p.add_argument("--account",type=int,required=True);p.add_argument("--server",required=True)
    p.add_argument("--run-id",required=True);p.add_argument("--control-file",required=True);p.add_argument("--telemetry-file",required=True)
    p.add_argument("--terminal")
    for key in ("risk-money","max-lots","max-spread","max-slippage"):p.add_argument("--"+key,type=float,required=True)
    a=p.parse_args()
    import MetaTrader5 as mt5
    if not (mt5.initialize(a.terminal) if a.terminal else mt5.initialize()):
        raise SystemExit("MT5 initialize failed")
    st=lock=None
    try:
        ac,_=verify_demo(mt5,a)
        if ac is None:raise SafetyStop("No assigned demo account")
        validate_args(mt5,a,ac)
        if not mt5.symbol_select(a.symbol,True):raise SafetyStop("Cannot select symbol")
        lock=Lock(account_lock_path(ac.login,ac.server))
        root=Path.home()/"soros_lowkey_demo"/f"{a.account}_{account_lock_path(ac.login,ac.server).stem}_{a.symbol}"
        st=Store(root,a.telemetry_file)
        if (st.data.get("active") or st.data.get("pending")) and st.data.get("managed_run_id")!=a.run_id:
            raise SafetyStop("Prior Lowkey basket not reconciled")
        st.data["managed_run_id"]=a.run_id;st.save()
        st.log("START",mode="demo",strategy="lowkey_v1",model="C2_FRESH_B_ONE_ADD_BASKET_BE_2R",run_id=a.run_id,symbol=a.symbol)
        Basket(mt5,a,st).run(monitor_module())
    except (SafetyStop,NotReady) as ex:
        if st:st.log("ENGINE_STOPPED",reason=str(ex))
        raise SystemExit(str(ex))
    finally:
        if st:st.lock.close()
        if lock:lock.close()
        mt5.shutdown()


if __name__=="__main__":main()
