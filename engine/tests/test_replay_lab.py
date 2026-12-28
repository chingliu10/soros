import unittest
import numpy as np
from soros_engine.replay_lab import paper, coverage
from soros_engine.strategies.moses import v1

def rows(values):
    return np.array(values,dtype=v1.DTYPE)

class TestReplayLab(unittest.TestCase):
    def test_next_open_and_stop_first(self):
        m=rows([(0,100,101,99,100),(60,101,105,98,103),(120,103,104,102,103)])
        # Confirmation at the 60-second close; cannot enter on the earlier opening.
        e={'stage':'CONFIRMED','ts':60,'direction':'BUY','ob_lo':99,'ob_hi':100,'setup_id':'a'}
        result,events,trades=paper({'M1':m},[e],0,180,100,1,1,.2,0)
        self.assertEqual(trades[0]['entry_ts'],60)
        self.assertAlmostEqual(trades[0]['entry'],101.2)
        self.assertEqual(trades[0]['reason'],'STOP_FIRST_AMBIGUOUS')
        self.assertAlmostEqual(result['ending_balance'],99)
        self.assertEqual(events[1]['ts'],120) # exit only revealed when bar closes
    def test_sell_ask_stop_and_no_carry_across_missing_entry(self):
        m=rows([(0,100,101,99,100),(120,100,102,98,99),(180,99,100,95,96)])
        e={'stage':'CONFIRMED','ts':60,'direction':'SELL','ob_hi':101,'ob_lo':99,'setup_id':'test'}
        r,events,trades=paper({'M1':m},[e],0,240,100,1,2,.2,0)
        self.assertEqual(r['trades'],0);self.assertEqual(r['skipped']['missing_contiguous_entry_bar'],1)
        e['ts']=180
        r,events,trades=paper({'M1':m},[e],0,240,100,1,1,.2,0)
        self.assertEqual(trades[0]['entry'],99);self.assertAlmostEqual(trades[0]['stop'],101.2)
        self.assertAlmostEqual(trades[0]['pnl'],1)
    def test_conflicting_and_unconfirmed_signals(self):
        m=rows([(0,100,101,99,100),(60,100,101,99,100)])
        base={'stage':'CONFIRMED','ts':60,'direction':'BUY','ob_lo':99,'ob_hi':101,'setup_id':'a'}
        r,_,_=paper({'M1':m},[base,{**base,'direction':'SELL'},{**base,'stage':'CANDIDATE'}],0,120,100,1,4,.2,0)
        self.assertEqual(r['trades'],0);self.assertEqual(r['skipped']['conflicting_signals'],2)
    def test_fee_is_in_fixed_risk(self):
        m=rows([(0,100,101,99,100),(60,101,102,98,100)])
        e={'stage':'CONFIRMED','ts':60,'direction':'BUY','ob_lo':99,'ob_hi':101,'setup_id':'a'}
        r,_,_=paper({'M1':m},[e],0,120,100,1,4,.2,.25)
        self.assertAlmostEqual(r['ending_balance'],99)

if __name__=='__main__':unittest.main()
