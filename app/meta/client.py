"""Client per la Instagram Graph API (Instagram API with Instagram Login).

- retry con backoff esponenziale su errori transitori e rate limit;
- lettura degli header di utilizzo (X-App-Usage / X-Business-Use-Case-Usage);
- errori tipizzati (token non valido, permessi, metrica non supportata);
- "capability probing" per le metriche: se una richiesta multi-metrica fallisce per una
  metrica non supportata, le metriche vengono provate singolarmente.
Il transport httpx è iniettabile: nei test si usa un simulatore della Graph API.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

import httpx

from app.config import get_settings
from app.security import redact

log = logging.getLogger("alchimia.meta")
# httpx registra a livello INFO l'URL completo di ogni richiesta, access_token compreso: mai nei log
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class MetaAPIError(Exception):
    def __init__(self, message: str, code: int | None = None, subcode: int | None = None,
                 status: int | None = None, fbtrace_id: str | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.subcode = subcode
        self.status = status
        self.fbtrace_id = fbtrace_id

    def __str__(self) -> str:
        return f"[{self.code}/{self.subcode}] {self.message}"


class TokenInvalidError(MetaAPIError):
    """Codice 190: token scaduto/revocato -> serve un nuovo collegamento del cliente."""


class PermissionDeniedError(MetaAPIError):
    """Codici 10 / 200-299: permesso mancante (es. instagram_business_manage_insights)."""


class RateLimitError(MetaAPIError):
    """Codici 4, 17, 32, 613: limite di chiamate raggiunto."""


class MetricUnsupportedError(MetaAPIError):
    """Codice 100 su una metrica: non supportata per quel media/account o deprecata."""


RATE_LIMIT_CODES = {4, 17, 32, 613, 80001, 80002}
TRANSIENT_CODES = {1, 2}


def _classify(status: int, payload: dict) -> MetaAPIError:
    err = (payload or {}).get("error", {}) if isinstance(payload, dict) else {}
    msg = redact(err.get("message") or f"HTTP {status}")
    code = err.get("code")
    sub = err.get("error_subcode")
    trace = err.get("fbtrace_id")
    kw = dict(code=code, subcode=sub, status=status, fbtrace_id=trace)
    if code == 190:
        return TokenInvalidError(msg, **kw)
    if code in RATE_LIMIT_CODES:
        return RateLimitError(msg, **kw)
    if code == 10 or (isinstance(code, int) and 200 <= code <= 299):
        return PermissionDeniedError(msg, **kw)
    if code == 100 and re.search(r"metric|insight|not supported|does not support|invalid", msg, re.I):
        return MetricUnsupportedError(msg, **kw)
    return MetaAPIError(msg, **kw)


@dataclass
class CallStats:
    calls: int = 0
    last_app_usage: dict = field(default_factory=dict)
    last_buc_usage: dict = field(default_factory=dict)

    @property
    def max_usage_pct(self) -> float:
        vals: list[float] = []
        for d in [self.last_app_usage] + [x for v in self.last_buc_usage.values() for x in (v if isinstance(v, list) else [v])]:
            if isinstance(d, dict):
                vals += [float(d.get(k, 0) or 0) for k in ("call_count", "total_cputime", "total_time")]
        return max(vals) if vals else 0.0


class InstagramClient:
    def __init__(self, access_token: str, *, transport: httpx.BaseTransport | None = None,
                 max_retries: int = 4, backoff_base: float = 2.0, sleep=time.sleep, kind: str = "instagram_login"):
        s = get_settings()
        self.token = access_token
        self.kind = kind
        host = s.meta_fb_graph_host if kind == "facebook_login" else s.meta_graph_host
        self.base = f"{host.rstrip('/')}/{s.meta_graph_version}"
        self.http = httpx.Client(transport=transport, timeout=httpx.Timeout(30.0, connect=10.0))
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.sleep = sleep
        self.stats = CallStats()

    def close(self):
        self.http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------ core
    def get(self, path_or_url: str, params: dict | None = None) -> dict:
        url = path_or_url if path_or_url.startswith("http") else f"{self.base}/{path_or_url.lstrip('/')}"
        params = dict(params or {})
        if "access_token=" not in url:
            params["access_token"] = self.token
        attempt = 0
        while True:
            attempt += 1
            try:
                # attenzione: passare params a httpx sostituisce la query già presente nell'URL (paging.next)
                resp = self.http.get(url, params=params or None)
            except httpx.TransportError as e:
                if attempt > self.max_retries:
                    raise MetaAPIError(f"Errore di rete verso Meta: {e.__class__.__name__}") from e
                self.sleep(self.backoff_base ** attempt)
                continue
            self.stats.calls += 1
            self._read_usage(resp)
            try:
                payload = resp.json()
            except (json.JSONDecodeError, ValueError):
                payload = {}
            if resp.status_code == 200 and "error" not in payload:
                if self.stats.max_usage_pct >= 90:
                    log.warning("Utilizzo API Meta al %.0f%%: rallento", self.stats.max_usage_pct)
                    self.sleep(30)
                return payload
            err = _classify(resp.status_code, payload)
            retryable = isinstance(err, RateLimitError) or resp.status_code >= 500 or err.code in TRANSIENT_CODES
            if retryable and attempt <= self.max_retries:
                wait = self.backoff_base ** attempt * (15 if isinstance(err, RateLimitError) else 1)
                log.info("Meta %s, ritento tra %.0fs (tentativo %d)", err, wait, attempt)
                self.sleep(wait)
                continue
            raise err

    def _read_usage(self, resp: httpx.Response):
        for header, attr in (("x-app-usage", "last_app_usage"), ("x-business-use-case-usage", "last_buc_usage")):
            raw = resp.headers.get(header)
            if raw:
                try:
                    setattr(self.stats, attr, json.loads(raw))
                except ValueError:
                    pass

    def paginate(self, path: str, params: dict | None = None, max_items: int | None = None) -> Iterable[dict]:
        page = self.get(path, params)
        n = 0
        while True:
            for item in page.get("data", []):
                yield item
                n += 1
                if max_items and n >= max_items:
                    return
            nxt = (page.get("paging") or {}).get("next")
            if not nxt:
                return
            page = self.get(nxt)

    # ------------------------------------------------------------- endpoints
    def me(self, fields: str) -> dict:
        return self.get("me", {"fields": fields})

    def media_list(self, ig_user_id: str, fields: str, max_items: int | None = None) -> Iterable[dict]:
        return self.paginate(f"{ig_user_id}/media", {"fields": fields, "limit": 50}, max_items=max_items)

    def stories(self, ig_user_id: str, fields: str) -> list[dict]:
        return list(self.paginate(f"{ig_user_id}/stories", {"fields": fields}))

    def insights_with_probe(self, object_id: str, metrics: list[str], params: dict,
                            known_unsupported: set[str] | None = None) -> tuple[dict[str, Any], dict[str, str]]:
        """Richiede più metriche insieme; se Meta rifiuta per metrica non supportata, prova una a una.

        Ritorna (valori_per_metrica, metriche_non_supportate{nome: motivo}).
        """
        known_unsupported = known_unsupported or set()
        wanted = [m for m in metrics if m not in known_unsupported]
        if not wanted:
            return {}, {}
        try:
            data = self.get(f"{object_id}/insights", {**params, "metric": ",".join(wanted)})
            return parse_insights(data), {}
        except MetricUnsupportedError as first:
            if len(wanted) == 1:
                return {}, {wanted[0]: first.message}
        values: dict[str, Any] = {}
        unsupported: dict[str, str] = {}
        for m in wanted:
            try:
                data = self.get(f"{object_id}/insights", {**params, "metric": m})
                values.update(parse_insights(data))
            except MetricUnsupportedError as e:
                unsupported[m] = e.message
        return values, unsupported


def parse_insights(payload: dict) -> dict[str, Any]:
    """Normalizza la risposta /insights.

    - total_value: {"name":..., "total_value": {"value": N, "breakdowns": [...]}}
        -> N, oppure dict {dimension_value: N} se presenti breakdown
    - time_series / lifetime: {"name":..., "values": [{"value": N, "end_time": ...}]}
        -> N se un solo valore, altrimenti lista [(end_time, value)]
    """
    out: dict[str, Any] = {}
    for item in payload.get("data", []) or []:
        name = item.get("name")
        if "total_value" in item:
            tv = item.get("total_value") or {}
            bds = tv.get("breakdowns") or []
            if bds:
                res: dict[str, int] = {}
                for bd in bds:
                    for r in bd.get("results", []) or []:
                        key = "|".join(r.get("dimension_values") or [])
                        res[key] = res.get(key, 0) + int(r.get("value") or 0)
                out[name] = {"total": tv.get("value"), "breakdown": res}
            else:
                out[name] = tv.get("value")
        elif "values" in item:
            vals = item.get("values") or []
            if len(vals) == 1 and "end_time" not in vals[0]:
                out[name] = vals[0].get("value")
            elif len(vals) == 1 and item.get("period") == "lifetime":
                out[name] = vals[0].get("value")
            else:
                out[name] = [(v.get("end_time"), v.get("value")) for v in vals]
    return out
