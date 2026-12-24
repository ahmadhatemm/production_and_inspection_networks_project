"""Unit tests for Milestone 2+ Bonuses: AES-256-GCM encryption, OTA handling, and Deep Sleep events."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gw.config import Config
from gw.crypto import MAGIC, CryptoError, PayloadCipher
from tests.rig import Rig


class TestBonusCrypto(unittest.TestCase):
    def setUp(self):
        self.key_hex = Config().aes_key_hex
        self.cipher = PayloadCipher(self.key_hex)

    def test_roundtrip_and_unique_nonces(self):
        msg = b'{"type":"HEARTBEAT","seq":42}'
        c1 = self.cipher.encrypt(msg)
        c2 = self.cipher.encrypt(msg)
        self.assertTrue(PayloadCipher.is_encrypted(c1))
        self.assertTrue(c1.startswith(MAGIC))
        self.assertNotEqual(c1, c2)                 # unique random 12-byte nonce each time
        self.assertNotIn(b"HEARTBEAT", c1)          # zero plaintext on wire
        self.assertEqual(self.cipher.decrypt(c1), msg)
        self.assertEqual(self.cipher.decrypt(c2), msg)

    def test_rejects_plaintext_and_tampering(self):
        with self.assertRaises(CryptoError):
            self.cipher.decrypt(b'{"type":"HELLO","device":"esp32_b"}')

        ct = bytearray(self.cipher.encrypt(b'{"type":"JOB_REQ","job_id":1,"part_id":2}'))
        ct[-1] ^= 0x01                              # flip 1 bit in GCM auth tag
        with self.assertRaises(CryptoError):
            self.cipher.decrypt(bytes(ct))

        ct2 = bytearray(self.cipher.encrypt(b'{"type":"JOB_REQ","job_id":1,"part_id":2}'))
        ct2[15] ^= 0x80                             # flip 1 bit in ciphertext
        with self.assertRaises(CryptoError):
            self.cipher.decrypt(bytes(ct2))


class TestBonusEngineEvents(unittest.TestCase):
    def test_hello_fw_ota_and_sleep_events(self):
        rig = Rig()
        rig.b_send({"type": "HELLO", "device": "esp32_b", "fw": "1.1.0", "wake_count": 3})
        self.assertEqual(rig.eng.b_fw, "1.1.0")
        self.assertEqual(rig.eng.b_wake_count, 3)

        rig.b_send({"type": "OTA_STATUS", "status": "downloading", "version": "1.2.0"})
        rig.b_send({"type": "SLEEP", "reason": "inactivity", "wake_s": 10})
        self.assertEqual(rig.eng.stats["b_unexpected_type"], 0)
        types = [m["type"] for m in rig.events]
        self.assertIn("ota_status", types)
        self.assertIn("device_sleep", types)


if __name__ == "__main__":
    unittest.main()
