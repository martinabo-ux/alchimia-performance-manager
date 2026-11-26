"""Wrapper per Claude (Anthropic API) con output strutturato e degradazione controllata.

Se la chiave API non è configurata o la chiamata fallisce, il chiamante usa il fallback a regole:
il sistema continua a funzionare (report numerici + commenti deterministici).
"""
from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from app.config import get_settings

log = logging.getLogger("alchimia.ai")
T = TypeVar("T", bound=BaseModel)

GUARDRAILS = """
REGOLE NON NEGOZIABILI
1. Usa SOLO i numeri presenti nei dati forniti. Non inventare metriche, percentuali, benchmark di settore o risultati.
   Se un dato manca (null) dillo esplicitamente o non citarlo.
2. Non attribuire causalità non dimostrate. Le analisi sono correlazioni osservate su pochi contenuti:
   usa formule come "è associato a", "sembra", "un'ipotesi è", "da verificare con un test".
   Cita sempre la numerosità (n) quando un'osservazione si basa su pochi contenuti (n < 5 = indizio debole).
3. Non valutare tutto in base alle visualizzazioni: distingui visibilità, interazione, interesse (salvataggi+condivisioni),
   visite al profilo e conversione (proxy: follow + click link in bio).
4. I suggerimenti devono essere specifici per questo cliente: settore, posizionamento, tono di voce, pilastri editoriali,
   obiettivi e temi da evitare indicati nel profilo. Niente consigli generici validi per chiunque.
5. Scrivi in italiano, tono professionale, chiaro, concreto. Niente gergo superfluo.
"""


class AIUnavailable(RuntimeError):
    pass


_client = None


def _get_client():
    global _client
    s = get_settings()
    if not s.ai_available:
        raise AIUnavailable("ANTHROPIC_API_KEY non configurata")
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic(api_key=s.anthropic_api_key, timeout=600.0, max_retries=3)
    return _client


def image_block(path: Path) -> dict | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) > 4_500_000:
        return None
    mt = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return {"type": "image", "source": {"type": "base64", "media_type": mt, "data": base64.b64encode(data).decode()}}


def generate(schema: type[T], system: str, content: list[dict] | str, *, effort: str | None = None,
             max_tokens: int = 16000) -> T:
    """Chiama Claude e restituisce un oggetto validato secondo `schema`. Solleva AIUnavailable in caso di problemi."""
    import anthropic

    s = get_settings()
    client = _get_client()
    try:
        resp = client.beta.messages.parse(
            model=s.ai_model,
            max_tokens=max_tokens,
            system=system + "\n" + GUARDRAILS,
            messages=[{"role": "user", "content": content}],
            output_format=schema,
            thinking={"type": "adaptive"},
            output_config={"effort": effort or s.ai_effort},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.RateLimitError as e:
        raise AIUnavailable(f"Rate limit Anthropic: {e}") from e
    except anthropic.APIStatusError as e:
        raise AIUnavailable(f"Errore API Anthropic {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise AIUnavailable(f"Connessione Anthropic non riuscita: {e}") from e
    if resp.stop_reason == "refusal":
        raise AIUnavailable("Richiesta rifiutata dal modello")
    if resp.stop_reason == "max_tokens":
        raise AIUnavailable("Risposta troncata (max_tokens)")
    parsed = resp.parsed_output
    if parsed is None:
        raise AIUnavailable("Output strutturato non valido")
    return parsed
