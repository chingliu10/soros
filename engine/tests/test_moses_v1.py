import unittest
from datetime import datetime,timezone
from types import SimpleNamespace
import numpy as np
from soros_engine.strategies.registry import load_strategy
from soros_engine.strategies.moses import v1
from soros_engine.moses_signals import verify
from soros_engine.core.common import SafetyStop

def bars(t,step,c):
    a=np.empty(len(c),dtype=v1.DTYPE);a['time']=t+np.arange(len(c))*step
    a['open']=c;a['close']=c;a['low']=np.asarray(c)-.5;a['high']=np.asarray(c)+.5
    return a

class TestMoses(unittest.TestCase):
    def test_registered_and_read_only(self):
        s=load_strategy('moses_2024_v1')
        self.assertTrue(s.SIGNALS_ONLY);self.assertTrue(s.DEMO_ONLY)
        self.assertEqual(s.RUNNER_MODULE,'soros_engine.moses_signals')

    def test_pivot_confirmation_and_parent_invalidation(self):
        a=bars(0,900,[10,9,7,9,10,11])
        m=bars(0,60,np.repeat(9.,120))
        m['low'][76:80]=6.8;m['close'][79]=6.;m['open'][79]=6.;m['low'][79]=5.9
        zones,choice,contact=v1.parent_context(a,900,m,'M15')
        z=next(z for z in zones if z['parent_id'].endswith(':1'))
        self.assertEqual(z['parent_born'],4500)
        self.assertTrue(np.all(choice[1][:75]==-1))
        self.assertEqual(z['end_exclusive'],4800)
        self.assertEqual(choice[1][79],-1)

    def test_m30_pairs_not_partial(self):
        a=bars(0,900,[10,11,12]);self.assertEqual(len(v1.m30_from_m15(a)),1)
        self.assertEqual(len(v1.m30_from_m15(a[[0,2]])),0)

    def test_prefix_invariance(self):
        t=1725321600
        rng=np.random.default_rng(8);x=2500+rng.normal(0,.5,1800).cumsum()
        m=bars(t,60,x)
        def agg(step):
            n=step//60;part=m[:len(m)//n*n].reshape(-1,n)
            a=np.empty(len(part),dtype=v1.DTYPE)
            a['time']=part['time'][:,0];a['open']=part['open'][:,0];a['close']=part['close'][:,-1]
            a['low']=part['low'].min(axis=1);a['high']=part['high'].max(axis=1)
            return a
        data={'M1':m,'M5':agg(300),'M15':agg(900)}
        cut=t+900*60;end=t+1800*60
        full=v1.scan(data,t+3600,end);short=v1.scan(data,t+3600,cut)
        self.assertTrue(len(full)>0)
        self.assertEqual([r for r in full if r['ts']<=cut],short)
        for event in full:
            self.assertLessEqual(event['parent_born'],event['contact_ts'])
            self.assertLessEqual(event['contact_ts'],event['break_ts'])
            if event['stage']=='CONFIRMED':
                self.assertLess(event['sweep_ts'],event['break_ts'])
                self.assertLess(event['break_ts'],event['ts'])
                self.assertEqual(event['classification'],'CHOCH')

    def test_live_account_guard(self):
        a=SimpleNamespace(account=123,server='demo')
        m=SimpleNamespace(ACCOUNT_TRADE_MODE_DEMO=0,account_info=lambda:SimpleNamespace(login=123,server='demo',trade_mode=2),terminal_info=lambda:SimpleNamespace(connected=True))
        with self.assertRaises(SafetyStop):verify(m,a)

if __name__=='__main__':unittest.main()
