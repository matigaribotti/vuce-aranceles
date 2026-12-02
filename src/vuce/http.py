"""Cliente HTTP con limite de concurrencia, backoff y renovacion de token.

Sitio publico de gobierno: concurrencia acotada, User-Agent identificable y
backoff exponencial ante 429/5xx. El endpoint de intervenciones devuelve 500
intermitentes bajo uso sostenido y se recupera solo (RECON.md seccion 7), asi
que el 500 se trata como reintentable y se distingue del fallo definitivo.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from vuce.auth import TokenManager
from vuce.config import (
    BREAKER_ENFRIAMIENTO,
    BREAKER_ENFRIAMIENTO_MAX,
    BREAKER_FACTOR,
    BREAKER_MAX_APERTURAS,
    BREAKER_RECUPERACION,
    BREAKER_UMBRAL,
    MAX_ATTEMPTS,
    MAX_CONCURRENCY,
    MAX_RPS,
    REQUEST_TIMEOUT,
    RETRYABLE_STATUS,
    USER_AGENT,
    VUCE_BASE_URL,
)

log = logging.getLogger(__name__)


class LimitadorDeTasa:
    """Techo global de requests por segundo.

    Reparte turnos en el tiempo sin serializar las esperas: el turno se calcula
    bajo el lock y el sleep ocurre afuera, asi la concurrencia se mantiene y lo
    unico que se acota es el ritmo agregado.
    """

    def __init__(self, rps: float | None) -> None:
        self._intervalo = 1.0 / rps if rps else 0.0
        self._proximo = 0.0
        self._lock = asyncio.Lock()

    async def turno(self) -> None:
        if not self._intervalo:
            return
        async with self._lock:
            ahora = time.monotonic()
            turno = max(ahora, self._proximo)
            self._proximo = turno + self._intervalo
        espera = turno - time.monotonic()
        if espera > 0:
            await asyncio.sleep(espera)


class BloqueoIP(RuntimeError):
    """El sitio devolvio 403: la IP quedo bloqueada.

    No es un error de la request: es el WAF (openresty) cortando el acceso
    tras un volumen sostenido. Reintentar empeora las cosas, y marcar la
    request como fallo permanente seria peor todavia, porque al reanudar se
    saltearia para siempre. La corrida se aborta entera.
    """


class EndpointDegradado(RuntimeError):
    """El endpoint acumulo demasiadas aperturas consecutivas del breaker.

    Distinto de `BloqueoIP`: la IP sigue habilitada y los otros endpoints
    responden, pero este esta caido y no se recupera entre enfriamientos.
    Seguir insistiendo no consigue datos y si consigue un 403 del WAF, que es
    exactamente como perdimos el acceso el 2026-12-02. Se abandona el endpoint
    dejando lo pendiente como no terminal, asi la reejecucion lo retoma.
    """


class RetryableStatus(Exception):
    """Status que amerita reintento con backoff."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code} reintentable")
        self.status_code = status_code


@dataclass(frozen=True)
class Fetched:
    """Resultado de una request, con el cuerpo crudo tal cual vino."""

    url: str
    http_code: int
    body: str
    sha256: str
    fetched_at: str
    attempts: int

    @property
    def ok(self) -> bool:
        return self.http_code == 200


class VuceClient:
    """Cliente async sobre la API de VUCE.

    Nunca levanta por un error HTTP: devuelve un `Fetched` con el codigo y el
    cuerpo, para que el fetcher lo registre en `fetch_log` y el validador pueda
    reportar exactamente que fallo y por que.
    """

    def __init__(
        self,
        concurrency: int = MAX_CONCURRENCY,
        max_attempts: int = MAX_ATTEMPTS,
        max_rps: float | None = MAX_RPS,
    ) -> None:
        limits = httpx.Limits(
            max_connections=concurrency, max_keepalive_connections=concurrency
        )
        self._client = httpx.AsyncClient(
            limits=limits,
            timeout=httpx.Timeout(REQUEST_TIMEOUT),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
        )
        self._tokens = TokenManager(self._client)
        self._semaphore = asyncio.Semaphore(concurrency)
        self._max_attempts = max_attempts
        self._limitador = LimitadorDeTasa(max_rps)
        self._rachas_5xx = 0
        self._pausa_hasta = 0.0
        self._aperturas_seguidas = 0
        self._exitos_desde_apertura = 0
        self._breaker_lock = asyncio.Lock()
        self.stats: dict[str, int] = {}

    async def __aenter__(self) -> "VuceClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    def _count(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1

    async def _esperar_si_hay_pausa(self) -> None:
        while True:
            restante = self._pausa_hasta - time.monotonic()
            if restante <= 0:
                return
            await asyncio.sleep(min(restante, 5.0))

    async def _registrar_5xx(self) -> None:
        """Abre el breaker cuando la racha de 5xx indica caida del endpoint.

        El enfriamiento escala con cada apertura consecutiva, y pasado
        `BREAKER_MAX_APERTURAS` se abandona el endpoint.
        """
        async with self._breaker_lock:
            self._rachas_5xx += 1
            if self._rachas_5xx < BREAKER_UMBRAL:
                return
            if time.monotonic() < self._pausa_hasta:
                return
            self._aperturas_seguidas += 1
            self._exitos_desde_apertura = 0
            self._rachas_5xx = 0
            if self._aperturas_seguidas > BREAKER_MAX_APERTURAS:
                self._count("endpoint_degradado")
                raise EndpointDegradado(
                    f"El breaker se abrio {self._aperturas_seguidas} veces "
                    "consecutivas sin que el endpoint se recupere. Se abandona: "
                    "lo pendiente queda como no terminal y la reejecucion lo "
                    "retoma."
                )
            enfriamiento = min(
                BREAKER_ENFRIAMIENTO
                * BREAKER_FACTOR ** (self._aperturas_seguidas - 1),
                BREAKER_ENFRIAMIENTO_MAX,
            )
            self._pausa_hasta = time.monotonic() + enfriamiento
            self._count("breaker_abierto")
            log.warning(
                "Circuit breaker abierto (%d/%d) tras %d respuestas 5xx "
                "seguidas: se pausan todas las requests %.0f s",
                self._aperturas_seguidas,
                BREAKER_MAX_APERTURAS,
                BREAKER_UMBRAL,
                enfriamiento,
            )

    async def _registrar_exito(self) -> None:
        if not (self._rachas_5xx or self._aperturas_seguidas):
            return
        async with self._breaker_lock:
            self._rachas_5xx = 0
            if not self._aperturas_seguidas:
                return
            self._exitos_desde_apertura += 1
            if self._exitos_desde_apertura < BREAKER_RECUPERACION:
                return
            log.info(
                "Endpoint recuperado: %d exitos seguidos desde la ultima "
                "apertura del breaker",
                self._exitos_desde_apertura,
            )
            self._aperturas_seguidas = 0
            self._exitos_desde_apertura = 0

    async def get(self, path: str) -> Fetched:
        url = f"{VUCE_BASE_URL}{path}"
        attempts = 0

        async def _attempt() -> httpx.Response:
            nonlocal attempts
            attempts += 1
            await self._esperar_si_hay_pausa()
            await self._limitador.turno()
            token = await self._tokens.get()
            async with self._semaphore:
                response = await self._client.get(
                    url, headers={"x-api-key": token}
                )
            self._count(f"http_{response.status_code}")
            if response.status_code == 403:
                self._count("http_403")
                raise BloqueoIP(
                    "El sitio respondio 403 (WAF). La IP quedo bloqueada por "
                    "volumen sostenido. Se aborta la corrida; lo ya descargado "
                    "queda en fetch_log y la reejecucion retoma desde ahi."
                )
            if response.status_code == 401:
                # Token invalidado antes de tiempo: renovar y reintentar.
                await self._tokens.force_renew()
                raise RetryableStatus(401)
            if response.status_code in RETRYABLE_STATUS:
                if response.status_code >= 500:
                    await self._registrar_5xx()
                raise RetryableStatus(response.status_code)
            await self._registrar_exito()
            return response

        retrying = AsyncRetrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=wait_exponential_jitter(initial=2.0, max=120.0),
            retry=retry_if_exception_type(
                (RetryableStatus, httpx.TransportError)
            ),
            reraise=False,
        )

        try:
            response = await retrying(_attempt)
        except (BloqueoIP, EndpointDegradado):
            raise
        except RetryError as exc:
            last = exc.last_attempt.exception()
            self._count("agotado")
            if isinstance(last, RetryableStatus):
                code = last.status_code
                body = f"reintentos agotados tras HTTP {code}"
            else:
                code = -1
                body = f"reintentos agotados: {type(last).__name__}: {last}"
            log.warning("Agotados los reintentos para %s (%s)", url, body)
            return Fetched(
                url=url,
                http_code=code,
                body=body,
                sha256="",
                fetched_at=_now(),
                attempts=attempts,
            )

        raw = response.text
        return Fetched(
            url=url,
            http_code=response.status_code,
            body=raw,
            sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            fetched_at=_now(),
            attempts=attempts,
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
