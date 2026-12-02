"""Manejo del token de la API de VUCE.

El token es un JWT con vigencia de 24 horas exactas que se obtiene sin
credenciales de usuario. Una corrida completa dura mas que eso, asi que hay
que renovarlo en vuelo.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import time
from dataclasses import dataclass

import httpx

from vuce.config import AUTH_EMAIL, USER_AGENT, VUCE_BASE_URL

log = logging.getLogger(__name__)

RENEW_MARGIN_SECONDS = 30 * 60


class AuthError(RuntimeError):
    """El servidor no devolvio un token utilizable."""


@dataclass
class Token:
    value: str
    expires_at: float

    @property
    def seconds_left(self) -> float:
        return self.expires_at - time.time()

    def needs_renewal(self, margin: float = RENEW_MARGIN_SECONDS) -> bool:
        return self.seconds_left <= margin


def _decode_exp(jwt: str) -> float:
    """Lee `exp` del payload del JWT. No valida la firma: no es nuestro token."""
    parts = jwt.split(".")
    if len(parts) != 3:
        raise AuthError(f"El token no tiene forma de JWT (partes={len(parts)})")
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise AuthError(f"No se pudo decodificar el payload del JWT: {exc}") from exc
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)):
        raise AuthError(f"El JWT no trae un claim `exp` numerico: {claims!r}")
    return float(exp)


class TokenManager:
    """Obtiene y renueva el token, serializando la renovacion entre corrutinas."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._token: Token | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> str:
        async with self._lock:
            if self._token is None or self._token.needs_renewal():
                self._token = await self._request_token()
            return self._token.value

    async def force_renew(self) -> str:
        """Renueva aunque el token no haya vencido. Se usa ante un 401."""
        async with self._lock:
            self._token = await self._request_token()
            return self._token.value

    async def _request_token(self) -> Token:
        response = await self._client.post(
            f"{VUCE_BASE_URL}/auth/generate",
            json={"email": AUTH_EMAIL},
            headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
            timeout=30.0,
        )
        response.raise_for_status()
        body = response.json()
        value = body.get("data")
        if not isinstance(value, str) or not value:
            raise AuthError(f"Respuesta de /auth/generate sin token: {body!r}")
        expires_at = _decode_exp(value)
        log.info(
            "Token renovado, vence en %.1f h", (expires_at - time.time()) / 3600
        )
        return Token(value=value, expires_at=expires_at)
