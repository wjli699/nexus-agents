"""Local LLM (Ollama) helpers.

`complete_json(prompt)` is the shared primitive used by every classifier
(top-level router, app command picker, family sub-router): one `/api/generate`
call with `"think": false` (JOURNAL.md #10) and a defensive parse that
recovers JSON from the `thinking` field and from surrounding prose. Returns
a dict, or None if nothing parseable came back.
"""

from __future__ import annotations

import json
import re

import httpx

from .config import get_settings

async def complete_json(prompt: str) -> dict | None:
    """Ask the local model for a JSON object. Returns the parsed dict or None."""
    settings = get_settings()
    body = {
        "model": settings.llm_model,
        "prompt": prompt,
        "stream": False,
        "think": False,  # JOURNAL.md #10
        "format": "json",
        # Every caller here is structured classification/extraction, not
        # creative generation — we want the model's most-confident answer
        # every time, not sampling variance across identical prompts.
        "options": {"temperature": 0},
    }
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{settings.llm_base_url}/api/generate", json=body)
        resp.raise_for_status()
        data = resp.json()
        parsed = _extract_json(data)
        # Temporary visibility while chasing inconsistent extraction —
        # `docker compose logs nexus-backend` shows exactly what the model
        # actually said, instead of guessing from the parsed result alone.
        print(
            f"[llm.complete_json] response={data.get('response')!r} "
            f"thinking={(data.get('thinking') or '')[:300]!r} parsed={parsed!r}",
            flush=True,
        )
        return parsed


def _extract_json(data: dict) -> dict | None:
    raw = (data.get("response") or "").strip() or (data.get("thinking") or "")
    match = re.search(r"\{[\s\S]*\}", raw or "")
    try:
        parsed = json.loads(match.group(0) if match else raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None

