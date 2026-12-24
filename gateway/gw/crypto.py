"""Bonus 3: End-to-End AES-256-GCM authenticated payload encryption.

Wire format (placed inside the 4-byte TCP frame or MQTT relay payload):
    [0..1]       MAGIC   = 0xAE 0x51  (authenticated as GCM AAD)
    [2..13]      NONCE   = 12 random bytes per message
    [14..14+N-1] CIPHER  = AES-256-GCM ciphertext (N bytes)
    [14+N..end]  TAG     = 16-byte GCM authentication tag

Total overhead is 30 bytes per message. Plaintext JSON never appears on the wire,
and any modified or unencrypted frame fails authentication and is dropped.
"""
from __future__ import annotations

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"\xAE\x51"
NONCE_LEN = 12
TAG_LEN = 16
OVERHEAD = len(MAGIC) + NONCE_LEN + TAG_LEN


class CryptoError(Exception):
    """Raised when a frame is unencrypted, malformed, or fails GCM authentication."""


class PayloadCipher:
    def __init__(self, key_hex: str) -> None:
        cleaned = key_hex.strip().replace(" ", "")
        try:
            key = bytes.fromhex(cleaned)
        except ValueError as e:
            raise ValueError("AES key must be valid hex") from e
        if len(key) != 32:
            raise ValueError(f"AES-256-GCM requires a 32-byte (64-hex-char) key, got {len(key)} bytes")
        self._aesgcm = AESGCM(key)

    @staticmethod
    def is_encrypted(data: bytes) -> bool:
        return len(data) >= OVERHEAD and data[:2] == MAGIC

    def encrypt(self, plaintext: bytes) -> bytes:
        nonce = os.urandom(NONCE_LEN)
        ct_and_tag = self._aesgcm.encrypt(nonce, plaintext, MAGIC)
        return MAGIC + nonce + ct_and_tag

    def decrypt(self, frame: bytes) -> bytes:
        if len(frame) < OVERHEAD:
            raise CryptoError(f"frame too short for AES-GCM ({len(frame)} bytes)")
        if frame[:2] != MAGIC:
            raise CryptoError("plaintext or invalid magic header rejected")
        nonce = frame[2:2 + NONCE_LEN]
        ct_and_tag = frame[2 + NONCE_LEN:]
        try:
            return self._aesgcm.decrypt(nonce, ct_and_tag, MAGIC)
        except InvalidTag as e:
            raise CryptoError("AES-256-GCM authentication tag verification failed") from e
