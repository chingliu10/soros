import json, tempfile, time, unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace
from soros_engine import runtime
from soros_engine.agent import spool_batch, atomic, real_arm
from soros_engine.strategies.registry import load_strategy
from soros_engine.core.common import NotReady
from soros_engine.brokers.monitoring import account_snapshot
from soros_engine import lowkey_signals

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
    def test_lowkey_signal_run_control_and_drain(self):
        self.assertTrue(load_strategy('lowkey_v1').SIGNALS_ONLY)
        ac=SimpleNamespace(login=1,server='demo',trade_mode=0,currency='USD',balance=100,equity=100,profit=0,trade_allowed=True,trade_expert=True)
        term=SimpleNamespace(connected=True,trade_allowed=False)
        mt5=SimpleNamespace(ACCOUNT_TRADE_MODE_DEMO=0,account_info=lambda:ac,terminal_info=lambda:term,positions_get=lambda:())
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'control.json'
            a=SimpleNamespace(account=1,server='demo',symbol='XAUUSDm',control_file=str(p),run_id='r')
            atomic(p,dict(run_id='r',action='RUN',updated_ms=runtime.nowms()))
            records=[]
            store=SimpleNamespace(data={'last_bar':0},save=lambda:None,log=lambda e,**kw:records.append((e,kw)))
            monitor=SimpleNamespace(snapshot=lambda *args:dict(event='BAR_DECISION',strategy='C2_FRESH',bar_close='2026-12-23T21:00:00+00:00',
                bar_close_epoch=1798059600,symbol='XAUUSDm',outcome='SIGNAL',signal=[dict(model='C2_HTF_M3_ENGINEERING',side=1,t=1798059600)]))
            def drain(_):
                atomic(p,dict(run_id='r',action='DRAIN',updated_ms=runtime.nowms()))
            with patch.object(lowkey_signals.time,'sleep',drain):
                lowkey_signals.run(mt5,a,store,monitor)
            self.assertIn('SIGNAL',[e for e,p in records])
            self.assertEqual(records[-1][0],'DRAINED')
            self.assertEqual(store.data['last_bar'],1798059600)
            self.assertFalse(hasattr(mt5,'order_send'))
            atomic(p,dict(run_id='wrong',action='RUN',updated_ms=runtime.nowms()))
            self.assertEqual(lowkey_signals.control_action(p,'r'),'PAUSE')
            ac.trade_mode=2
            with self.assertRaises(runtime.SafetyStop):lowkey_signals.verify_demo(mt5,a)
    def test_drain_unlaunched_tracking_without_launching_old_strategy(self):
        from soros_engine.agent import Agent
        import uuid
        with tempfile.TemporaryDirectory() as d:
            a=Agent('http://127.0.0.1:4080','mt5-01','a'*32,'XAUUSDm',d)
            try:
                r=dict(id=str(uuid.uuid4()),mode='signals',strategy_version_id='execution_probe_v1',
                    symbol='XAUUSDm',account_login='1',account_server='demo',account_currency='USD',desired_state='stopped')
                a.account=dict(login='1',server='demo',mode=0,currency='USD');a.online=True
                a.adopt_run(r)
                with patch.object(a,'running',return_value=False),patch.object(a,'update_health'),patch.object(a,'launch') as launch,patch('soros_engine.agent.api_call',return_value={'accepted':0,'run':r}) as api:
                    a.cycle()
                    self.assertTrue(a.state['drained'])
                    launch.assert_not_called()
                    a.cycle()
                    self.assertEqual(api.call_args.args[3]['run']['state'],'stopped')
                    self.assertIn('execution_probe_v1',api.call_args.args[3]['supported_strategies'])
            finally:a.lock.close()
    def test_legacy_execution(self):
        runtime.tests()
if __name__=='__main__':unittest.main()
