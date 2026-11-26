"""BYO-key model call, read-only, no framework (ponytail: two HTTP shapes, pydantic-ai when a tool loop is really needed).
Key comes from the browser (X-AI-Key, kept in sessionStorage) or STEROID_AI_* env for single-user installs. Never logged, never stored."""
from __future__ import annotations

import os
from dataclasses import dataclass

import httpx

DEFAULTS = {"anthropic": "claude-haiku-5-5", "openai": "gpt-6-luna", "compatible": "llama3.1"}
SYSTEM = ("You are flag-steroid's explainer for a self-hosted Flagsmith. Answer ONLY from the JSON data given; if something is not in the data, say so. "
          "Never invent flag states, allocations, identities or numbers; quote numbers exactly as given. Be short: at most three lines, plain text, no markdown headers. "
          "Flagsmith gaps are 'pending' or 'not yet', never 'broken'.")


@dataclass(slots=True)
class AIConfig:
    key: str
    provider: str = "anthropic"
    model: str | None = None
    base_url: str | None = None

    @classmethod
    def from_headers(cls, h) -> AIConfig | None:
        key = h.get("x-ai-key") or os.environ.get("STEROID_AI_KEY")
        if not key:
            return None
        return cls(key=key, provider=(h.get("x-ai-provider") or os.environ.get("STEROID_AI_PROVIDER") or "anthropic").lower(),
                   model=h.get("x-ai-model") or os.environ.get("STEROID_AI_MODEL") or None, base_url=h.get("x-ai-base-url") or os.environ.get("STEROID_AI_BASE_URL") or None)


async def complete(cfg: AIConfig, user: str, system: str = SYSTEM, max_tokens: int = 400) -> tuple[str, dict]:
    """Returns (text, usage{input, output}). Raises httpx.HTTPStatusError on provider errors (caller renders the twin + the error line)."""
    model = cfg.model or DEFAULTS.get(cfg.provider, DEFAULTS["compatible"])
    async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10)) as c:
        if cfg.provider == "anthropic":
            r = await c.post((cfg.base_url or "https://api.anthropic.com").rstrip("/") + "/v1/messages",
                             headers={"x-api-key": cfg.key, "anthropic-version": "2023-06-01"},
                             json={"model": model, "max_tokens": max_tokens, "system": system, "messages": [{"role": "user", "content": user}]})
            r.raise_for_status()
            d = r.json()
            return "".join(b.get("text", "") for b in d.get("content", [])).strip(), {"input": d.get("usage", {}).get("input_tokens"), "output": d.get("usage", {}).get("output_tokens"), "model": model}
        base = (cfg.base_url or "https://api.openai.com/v1").rstrip("/")
        r = await c.post(base + "/chat/completions", headers={"authorization": f"Bearer {cfg.key}"},
                         json={"model": model, "max_tokens": max_tokens, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        r.raise_for_status()
        d = r.json()
        u = d.get("usage", {})
        return (d["choices"][0]["message"]["content"] or "").strip(), {"input": u.get("prompt_tokens"), "output": u.get("completion_tokens"), "model": model}
