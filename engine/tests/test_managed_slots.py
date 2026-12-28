import hashlib,hmac,os,tempfile,unittest
from unittest.mock import patch,MagicMock
from soros_engine.managed_slots import slot_credentials,same_demo,ManagedSignalSlots
from soros_engine.agent import Agent

TOKEN='test-worker-token-with-more-than-32-characters'
ACCOUNT={'login':'1234','server':'Test-Demo','mode':0,'currency':'USD'}
EXPECTED={'login':'1234','server':'Test-Demo','currency':'USD','symbol':'XAUUSDm'}

class ManagedSlotsTest(unittest.TestCase):
    def test_identity_compatible_and_bounded(self):
        ident,secret=slot_credentials('mt5-01',TOKEN,2)
        self.assertEqual(ident,'mt5-01__slot2')
        self.assertEqual(secret,hmac.new(TOKEN.encode(),b'soros-slot-v1:mt5-01__slot2',hashlib.sha256).hexdigest())
        for invalid in [1,5,'2',True]:
            with self.assertRaises(ValueError):slot_credentials('mt5-01',TOKEN,invalid)
        self.assertTrue(same_demo(ACCOUNT,EXPECTED,'XAUUSDm'))
        self.assertFalse(same_demo({**ACCOUNT,'mode':2},EXPECTED,'XAUUSDm'))
        self.assertFalse(same_demo({**ACCOUNT,'login':'different'},EXPECTED,'XAUUSDm'))

    def test_spawn_isolated_read_only_and_no_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp,patch('soros_engine.managed_slots.subprocess.Popen') as spawn,patch.dict(os.environ,{'SOROS_REAL_ARM':'LIVE secret','SOROS_REAL_MAX_RISK':'10','SOROS_WORKER_TOKEN':TOKEN}):
            child=MagicMock();child.poll.return_value=None;spawn.return_value=child
            manager=ManagedSignalSlots('mt5-01','http://127.0.0.1:4080',TOKEN,'XAUUSDm',None,tmp)
            row={'id':'mt5-01__slot2','slot_number':2,**EXPECTED}
            manager.sync([row],{**ACCOUNT,'mode':2},True);spawn.assert_not_called()
            manager.sync([row],ACCOUNT,False);spawn.assert_not_called()
            manager.sync([row],ACCOUNT,True);manager.sync([row],ACCOUNT,True)
            self.assertEqual(spawn.call_count,1)
            args,kwargs=spawn.call_args;self.assertIn('--managed-child',args[0])
            self.assertNotEqual(kwargs['env']['SOROS_WORKER_TOKEN'],TOKEN)
            self.assertEqual(kwargs['env']['SOROS_WORKER_ID'],'mt5-01__slot2')
            self.assertNotIn('SOROS_REAL_ARM',kwargs['env'])
            self.assertNotIn('SOROS_REAL_MAX_RISK',kwargs['env'])
            manager.close();child.terminate.assert_called_once()

    def test_managed_agent_local_execution_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=Agent('http://127.0.0.1:4080','mt5-01__slot2',TOKEN,'XAUUSDm',tmp,managed_expected=EXPECTED)
            try:
                a.account=ACCOUNT;a.online=True
                run={'mode':'demo','account_login':'1234','account_server':'Test-Demo','account_currency':'USD'}
                self.assertFalse(a.account_matches(run))
                with self.assertRaisesRegex(RuntimeError,'restricted'):a.launch(run)
                self.assertTrue(a.account_matches({**run,'mode':'signals'}))
                a.account={**ACCOUNT,'mode':2}
                self.assertFalse(a.account_matches({**run,'mode':'signals'}))
            finally:a.lock.close()

if __name__=='__main__':unittest.main()
