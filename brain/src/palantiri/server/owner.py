"""Owner handshake: the app that started the brain proves it with an HMAC over
a one-time nonce, so the secret never crosses the socket."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading

ENV_VAR = "PALANTIRI_OWNER_TOKEN"
APP_ROLE = b"palantiri owner app\n"
BRAIN_ROLE = b"palantiri owner brain\n"
NONCE_RE = re.compile(r"^[A-Za-z0-9]{32,128}$")
PROOF_RE = re.compile(r"^[0-9a-f]{64}$")


def proof(token: str, role: bytes, nonce: str) -> str:
    return hmac.new(token.encode(), role + nonce.encode(), hashlib.sha256).hexdigest()


class Owner:
    def __init__(self, token: str | None):
        self._token = token if token and len(token) >= 32 else None
        self._used: set[str] = set()
        self._lock = threading.Lock()

    @classmethod
    def from_environment(cls) -> "Owner":
        # Read once and remove, so no child process inherits it.
        return cls(os.environ.pop(ENV_VAR, None))

    @property
    def required(self) -> bool:
        return self._token is not None

    def check(self, data: dict) -> str | None:
        """Strip the handshake fields from `data`; return the brain's proof if valid."""
        nonce = data.pop("owner_nonce", None)
        given = data.pop("owner_proof", None)
        data.pop("owner_token", None)  # a raw token is never accepted
        if self._token is None or not isinstance(nonce, str) or not isinstance(given, str):
            return None
        if not NONCE_RE.match(nonce) or not PROOF_RE.match(given):
            return None
        with self._lock:
            if nonce in self._used:
                return None
            if not hmac.compare_digest(given, proof(self._token, APP_ROLE, nonce)):
                return None
            self._used.add(nonce)
        return proof(self._token, BRAIN_ROLE, nonce)
