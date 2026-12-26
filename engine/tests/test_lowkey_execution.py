import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from soros_engine import lowkey_execution as lk, runtime
from soros_engine.core.common import SafetyStop
from soros_engine.core.account_gate import require_exclusive_account


class Fake:
    ACCOUNT_TRADE_MODE_DEMO=0
    ACCOUNT_MARGIN_MODE_RETAIL_HEDGING=2
    ORDER_TYPE_BUY=POSITION_TYPE_BUY=0
    ORDER_TYPE_SELL=POSITION_TYPE_SELL=1
    ORDER_FILLING_FOK=0;ORDER_FILLING_IOC=1
    TRADE_ACTION_DEAL=1;TRADE_ACTION_SLTP=6
    TRADE_RETCODE_DONE=10009;TRADE_RETCODE_DONE_PARTIAL=10010
    SYMBOL_TRADE_EXECUTION_MARKET=2
    def __init__(self):
        self.clock=1800000000000
        self.ac=NS(login=1,server="demo",trade_mode=0,margin_mode=2,currency="USD",trade_allowed=True,trade_expert=True)
        self.term=NS(connected=True,trade_allowed=True,tradeapi_disabled=False)
        self.info=NS(point=.01,trade_tick_size=.01,digits=2,trade_stops_level=20,trade_freeze_level=10,
                     filling_mode=3,trade_exemode=2,volume_min=.01,volume_step=.01,volume_max=200.,volume_limit=0.,trade_mode=4)
        self.bid=2000.;self.ask=2000.2;self.ps=[];self.sent=[];self.ambiguous=False
        self.fill_shift=.1;self.no_sl=False;self.seq=100
    def account_info(self):return self.ac
    def terminal_info(self):return self.term
    def symbol_info(self,s):return self.info
    def symbol_info_tick(self,s):return NS(bid=self.bid,ask=self.ask,time_msc=self.clock,time=self.clock//1000)
    def positions_get(self,**kw):return tuple(self.ps)
    def orders_get(self,**kw):return ()
    def order_calc_profit(self,t,s,v,e,x):return (x-e)*(1 if t==0 else -1)*v*100
    def order_check(self,q):return NS(retcode=0)
    def history_deals_get(self,**q):return [NS(profit=1,commission=-.1,swap=0,fee=0)]
    def order_send(self,q):
        self.sent.append(dict(q))
        if self.ambiguous:return None
        if q["action"]==6:
            p=next(p for p in self.ps if p.ticket==q["position"]);p.sl=q["sl"];p.tp=q["tp"]
        elif "position" in q:
            self.ps=[p for p in self.ps if p.ticket!=q["position"]]
        else:
            self.seq+=1;side=1 if q["type"]==0 else -1
            self.ps.append(NS(ticket=self.seq,identifier=self.seq,magic=q["magic"],type=q["type"],symbol=q["symbol"],comment=q["comment"],
                              price_open=round((self.ask if side==1 else self.bid)+side*self.fill_shift,2),volume=q["volume"],
                              time_msc=self.clock,sl=0 if self.no_sl else q["sl"],tp=q["tp"]))
        return NS(retcode=self.TRADE_RETCODE_DONE)


class BasketTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.m=Fake()
        self.store=runtime.Store(self.tmp.name)
        self.a=NS(account=1,server="demo",symbol="XAUUSDm",mode="demo",risk_money=100.,max_lots=.2,
                  max_spread=.5,max_slippage=.2,control_file="unused",run_id="run")
        self.patches=[patch.object(lk,"nowms",lambda:self.m.clock),patch.object(runtime,"nowms",lambda:self.m.clock),patch.object(lk,"control_action",return_value="RUN")]
        for p in self.patches:p.start()
        self.b=lk.Basket(self.m,self.a,self.store)
    def tearDown(self):
        self.store.lock.close()
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def first(self):
        self.b.open_leg(1,1990.,self.m.clock)
        self.assertEqual(len(self.m.sent),1)
        self.b.reconcile() # attach
        self.b.reconcile() # amend actual-fill target
        self.b.reconcile() # verify amend
        c=self.store.data["active"]
        self.assertAlmostEqual(c["entry"],2000.3)
        self.assertAlmostEqual(c["target"],2020.9)
        self.assertLessEqual(c["legs"][0]["estimated_risk"],50)
        self.assertFalse(self.store.data["pending"])
        return c
    def test_two_legs_weighted_be_and_restart(self):
        c=self.first()
        self.m.clock+=180000;self.m.bid=2006.;self.m.ask=2006.2
        self.assertTrue(lk.add_allowed(c,1,2006.,2006.,2006.2,1))
        self.b.open_leg(1,c["stop"],self.m.clock,c)
        self.b.reconcile()
        self.assertEqual(len(c["legs"]),2)
        self.assertLessEqual(sum(i["estimated_risk"] for i in c["legs"]),100)
        self.assertLessEqual(sum(i["volume"] for i in c["legs"]),.2)
        self.assertFalse(lk.add_allowed(c,1,2006.,2006.,2006.2,1))
        # Restart must preserve the two tickets and not submit another entry.
        self.store.lock.close();self.store=runtime.Store(self.tmp.name)
        self.b=lk.Basket(self.m,self.a,self.store);c=self.store.data["active"]
        count=len(self.m.sent);self.b.reconcile();self.assertEqual(len(self.m.sent),count)
        self.m.bid=2012.;self.m.ask=2012.2
        c["armed"]=True;c["stop"]=lk.weighted_stop(1,c["legs"],c["stop"]);self.store.save()
        for _ in range(5):self.b.reconcile()
        self.assertTrue(all(abs(p.sl-c["stop"])<.001 for p in self.m.ps))
        self.assertTrue(all(abs(p.tp-c["target"])<.001 for p in self.m.ps))
        # One broker-side exit should cause the other leg to exit, never a new add.
        self.m.ps.pop(0)
        for _ in range(4):self.b.reconcile()
        self.assertEqual(self.m.ps,[])
        self.assertIsNone(self.store.data["active"])
        self.assertIsNone(self.store.data["pending"])
        self.assertTrue(all(q.get("magic")==lk.MAGIC for q in self.m.sent))
    def test_unknown_entry_never_retry(self):
        self.m.ambiguous=True
        self.b.open_leg(1,1990.,self.m.clock)
        for _ in range(3):self.b.reconcile()
        self.assertEqual(len(self.m.sent),1)
        self.assertTrue(self.store.data["pending"])
        self.assertTrue(self.store.data["halt"])
    def test_missing_protection_flattens(self):
        self.m.no_sl=True;self.b.open_leg(1,1990.,self.m.clock)
        for _ in range(4):self.b.reconcile()
        self.assertEqual(self.m.ps,[])
        self.assertTrue(self.store.data["halt"])
    def test_foreign_account_and_real_refused(self):
        self.m.ps=[NS(ticket=7,magic=0,symbol="EURUSD")]
        with self.assertRaises(SafetyStop):require_exclusive_account(self.m)
        with self.assertRaises(SafetyStop):self.b.open_leg(1,1990.,self.m.clock)
        self.assertFalse(self.m.sent)
        self.m.ac.trade_mode=2
        with self.assertRaises(SafetyStop):self.b.account(True)
    def test_armed_stop_and_sell_mirror(self):
        self.assertEqual(lk.protection(-1,2000.,2010.),(2010.,1980.))
        self.assertEqual(lk.weighted_stop(-1,[dict(entry=2000.,volume=1),dict(entry=1996.,volume=1)],2010.),1998.)
        c=dict(entry=2000.,origin_stop=2010.,target=1980.,legs=[dict(entry=2000.)])
        self.assertTrue(lk.add_allowed(c,-1,1994.,1994.,1993.8,-1))
        self.assertFalse(lk.add_allowed(c,-1,1996.,1994.,1993.8,-1))
    def test_min_lot_and_timeout(self):
        self.a.risk_money=.01
        with self.assertRaises(runtime.NotReady):self.b.open_leg(1,1990.,self.m.clock)
        self.assertFalse(self.m.sent)
        self.a.risk_money=100.
        c=self.first();self.m.clock=c["deadline"]+1
        self.b.reconcile();self.b.reconcile()
        self.assertFalse(self.m.ps)
        self.assertIsNone(self.store.data["active"])


if __name__=="__main__":unittest.main()
