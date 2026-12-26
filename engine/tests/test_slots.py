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
