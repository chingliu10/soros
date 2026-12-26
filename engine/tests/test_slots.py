import hashlib
import hmac
import unittest
from soros_engine.slots import slot_identity

class SlotsTest(unittest.TestCase):
    def test_derivation_and_restrictions(self):
        parent, token = "mt5-01", "a"*64
        name, derived = slot_identity(parent, token, 2)
        assert name == "mt5-01__slot2"
        assert derived == hmac.new(token.encode(), b"soros-slot-v1:mt5-01__slot2", hashlib.sha256).hexdigest()
        assert derived != slot_identity(parent, token, 3)[1]
        for i in (0, 1, 9):
            with self.assertRaises(ValueError):
                slot_identity(parent, token, i)
        with self.assertRaises(ValueError):
            slot_identity(name, token, 2)

    def test_demo_role_and_distinct_terminals(self):
        import json
        import tempfile
        from pathlib import Path
        from soros_engine.slots import demo_config
        with tempfile.TemporaryDirectory() as d:
            t1=Path(d)/"primary.exe";t2=Path(d)/"demo.exe"
            t1.touch();t2.touch()
            row={"terminal":str(t2),"symbol":"XAUUSDm","login":"123","server":"Demo"}
            self.assertEqual(demo_config(json.dumps([row]),str(t1))[0]["login"],"123")
            for r,p in [([row,row],str(t1)),([row],str(t2)),([row],None)]:
                with self.assertRaises(ValueError):demo_config(json.dumps(r),p)
        self.assertNotEqual(slot_identity("mt5-01","x"*64,2)[1],slot_identity("mt5-01","x"*64,2,"demo")[1])
