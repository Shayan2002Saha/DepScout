"""Envelope encryption for users' provider API keys (DS-83; PLAN.md, "API key handling").

Each provider config gets its own random **data key**, which encrypts the user's API key; the
**master key** (``DEPSCOUT_SECRETS_MASTER_KEY``, never in the database) encrypts, "wraps", the data
key. Both layers are AES-GCM, and both bind the config's ID, so encrypted values copied into
another row won't open. Each row records which master key wrapped it (``master_key_id``: the first
bytes of the key's SHA-256, never the key), so the master key can be rotated later.

The App API seals keys and can't read them back (its database role can't select the encrypted
columns); only the agent workers open them, in memory, for a run.
"""

import base64
import binascii
import hashlib
import os
import uuid
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE = 12
LAST_SHOWN = 4  # characters of a key ever shown back: its last four


class SecretError(Exception):
    """A key couldn't be sealed or opened: another config's, altered, or another master key."""


@dataclass(frozen=True)
class MasterKey:
    key: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if len(self.key) != 32:
            raise SecretError("the master key must hold 32 bytes")

    @property
    def key_id(self) -> str:
        """Which master key wrapped a row: not secret, and never enough to recover the key."""
        return hashlib.sha256(b"depscout-master-key:" + self.key).hexdigest()[:16]

    @classmethod
    def from_text(cls, text: str) -> "MasterKey":
        """The key as ``depscout-setup`` writes it: URL-safe base64 of 32 bytes."""
        try:
            key = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        except (binascii.Error, ValueError):
            raise SecretError("the master key must be URL-safe base64") from None
        return cls(key)


@dataclass(frozen=True)
class SealedKey:
    encrypted_key: bytes
    data_key_wrapped: bytes
    master_key_id: str
    last4: str

    def __repr__(self) -> str:
        return f"SealedKey(master_key_id={self.master_key_id!r}, last4={self.last4!r})"


def last_four(secret: str) -> str:
    return secret[-LAST_SHOWN:] if len(secret) > LAST_SHOWN else ""


def seal_key(master: MasterKey, config_id: uuid.UUID, secret: str) -> SealedKey:
    data_key = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(NONCE)
    encrypted = nonce + AESGCM(data_key).encrypt(nonce, secret.encode(), config_id.bytes)
    wrap_nonce = os.urandom(NONCE)
    wrapped = wrap_nonce + AESGCM(master.key).encrypt(
        wrap_nonce, data_key, b"data-key:" + config_id.bytes
    )
    return SealedKey(encrypted, wrapped, master.key_id, last_four(secret))


def open_key(
    master: MasterKey,
    config_id: uuid.UUID,
    encrypted_key: bytes,
    data_key_wrapped: bytes,
    master_key_id: str,
) -> str:
    if master_key_id != master.key_id:
        raise SecretError("the key was sealed under another master key")
    try:
        data_key = AESGCM(master.key).decrypt(
            data_key_wrapped[:NONCE], data_key_wrapped[NONCE:], b"data-key:" + config_id.bytes
        )
        plain = AESGCM(data_key).decrypt(
            encrypted_key[:NONCE], encrypted_key[NONCE:], config_id.bytes
        )
    except (InvalidTag, ValueError) as error:
        raise SecretError("the provider key couldn't be opened") from error
    return plain.decode()
