"""Sealing a run's agent credential (DS-53, DS-59).

The agent's refresh token is stored in the run's row, encrypted with AES-GCM under the run key
(``DEPSCOUT_RUN_KEY``), which the App API and the agent workers hold and the database doesn't.
The run's ID is bound into the seal, so a credential copied into another run's row won't open.
It's a different key from the one sealing web sessions: the agent workers can open run
credentials, never web sessions.
"""

import os
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class CredentialError(Exception):
    """The credential couldn't be opened: another run's, altered, or another key."""


def seal(key: bytes, run_id: uuid.UUID, credential: str) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, credential.encode(), run_id.bytes)


def open_sealed(key: bytes, run_id: uuid.UUID, sealed: bytes) -> str:
    try:
        return AESGCM(key).decrypt(sealed[:12], sealed[12:], run_id.bytes).decode()
    except (InvalidTag, ValueError) as error:
        raise CredentialError("the run's credential couldn't be opened") from error
