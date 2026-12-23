import json, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from soros_engine import runtime
from soros_engine.agent import spool_batch, atomic, real_arm
from soros_engine.strategies.registry import load_strategy
from soros_engine.core.common import NotReady
from soros_engine.brokers.monitoring import account_snapshot

class Tests(unittest.TestCase):
    def test_registry(self):
        s=load_strategy('sniper_v1')
        self.assertEqual(s.REWARD_RISK,2.0)
        self.assertEqual(s.MAX_HOURS,8)
        with self.assertRaises(ValueError):load_strategy('not_installed')
    def test_lease_pause_on_stale_or_wrong_run(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'control.json';a=SimpleNamespace(symbol='XAUUSDm',mode='signals',strategy='sniper_v1',control_file=str(p),run_id='run-1')
            b=runtime.Bot(None,a,SimpleNamespace(login=1,server='test',currency='USD',trade_mode=0),None)
            self.assertEqual(b.control(),'PAUSE')
            atomic(p,dict(run_id='run-1',action='RUN',updated_ms=runtime.nowms()))
            self.assertEqual(b.control(),'RUN')
            atomic(p,dict(run_id='run-2',action='RUN',updated_ms=runtime.nowms()))
            self.assertEqual(b.control(),'PAUSE')
            atomic(p,dict(run_id='run-1',action='RUN',updated_ms=runtime.nowms()-20000))
            with self.assertRaises(NotReady):b.require_entry_enabled()
            atomic(p,dict(run_id='run-1',action='DRAIN',updated_ms=runtime.nowms()))
            self.assertEqual(b.control(),'DRAIN')
    def test_spool_ack_replay(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'telemetry.jsonl'
            p.write_bytes(b'{"utc":"2026-12-20T09:00:00+00:00","event":"SIGNAL"}\n{"incomplete"')
            batch,offset=spool_batch(p,0,'run-1')
            self.assertEqual(len(batch),1)
            same,_=spool_batch(p,0,'run-1')
            self.assertEqual(batch,same)
            remaining,_=spool_batch(p,offset,'run-1')
            self.assertEqual(remaining,[])
    def test_real_default_off(self):
        self.assertFalse(real_arm(dict(mode=0,login='123',server='demo')))
    def test_read_only_account_monitoring(self):
        acct=SimpleNamespace(login=1,server='demo',trade_mode=0,currency='USD',balance=100,equity=103,profit=3)
        pos=SimpleNamespace(ticket=7,symbol='XAUUSDm',type=0,volume=.01,price_open=2000,price_current=2003,sl=1999,tp=2010,profit=3,swap=0,magic=0,time=1700000000)
        api=SimpleNamespace(POSITION_TYPE_BUY=0,POSITION_TYPE_SELL=1,positions_get=lambda:(pos,),account_info=lambda:acct)
        snap=account_snapshot(api,acct)
        self.assertEqual(snap['position_count'],1)
        self.assertEqual(snap['positions'][0]['ticket'],'7')
        self.assertEqual(snap['floating_profit'],3)
        api.positions_get=lambda:None
        self.assertIsNone(account_snapshot(api,acct)['position_count'])
        api.positions_get=lambda:()
        self.assertEqual(account_snapshot(api,acct)['positions'],[])
        api.account_info=lambda:SimpleNamespace(login=2,server='demo',trade_mode=0)
        self.assertIsNone(account_snapshot(api,acct)['positions'])
    def test_legacy_execution(self):
        runtime.tests()
if __name__=='__main__':unittest.main()
