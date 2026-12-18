"""Per-provider quirks of OpenAI-compatible endpoints.

Shared by the settings page (providers.py) and the translation engine
(engine_patches.py) so both send the same headers and thinking parameters.
"""

from __future__ import annotations

from urllib.parse import urlsplit

AI_STUDIO_HOST = "generativelanguage.googleapis.com"
VERTEX_HOST = "aiplatform.googleapis.com"
AI_STUDIO_BASE = f"https://{AI_STUDIO_HOST}/v1beta/openai"
OPENCODE_SESSION = "pdf-bilingual-translator"


def host(base_url: str | None) -> str:
    return (urlsplit((base_url or "").strip()).hostname or "").lower()


def is_anthropic(base_url: str | None) -> bool:
    return host(base_url) == "api.anthropic.com"


def is_vertex(base_url: str | None) -> bool:
    h = host(base_url)
    return h == VERTEX_HOST or h.endswith("-" + VERTEX_HOST)


def is_google(base_url: str | None) -> bool:
    return host(base_url) == AI_STUDIO_HOST or is_vertex(base_url)


def is_vertex_express_key(api_key: str | None) -> bool:
    """Vertex AI express-mode keys start with AQ.; AI Studio keys start with AIza."""
    return bool(api_key) and api_key.startswith("AQ.")


def normalize_model(base_url: str | None, model: str) -> str:
    """Vertex's OpenAI layer wants publisher/model; AI Studio wants the bare id."""
    model = (model or "").strip()
    if is_vertex(base_url) and model and "/" not in model:
        return "google/" + model
    if host(base_url) == AI_STUDIO_HOST:
        return model.removeprefix("models/").removeprefix("google/")
    return model


def auth_headers(base_url: str | None, api_key: str | None) -> dict[str, str]:
    """Credentials plus any header the endpoint requires besides Bearer auth."""
    headers: dict[str, str] = {}
    if api_key:
        if is_vertex(base_url):
            # Vertex rejects an API key sent as Bearer (401); it wants x-goog-api-key only.
            headers["x-goog-api-key"] = api_key
        else:
            headers["Authorization"] = f"Bearer {api_key}"
        if is_anthropic(base_url):
            # Claude's OpenAI layer takes Bearer for chat, but GET /v1/models is the
            # native endpoint and only accepts x-api-key with a version header.
            headers["x-api-key"] = api_key
            headers["anthropic-version"] = "2023-06-01"
    if host(base_url) == "opencode.ai":
        # OpenCode Go answers 400 MissingSessionID without it.
        headers["x-opencode-session"] = OPENCODE_SESSION
    return headers


def effort_fields(base_url: str | None, effort: str | None) -> dict:
    """JSON fields that select a thinking level. "none" turns thinking off.

    Google's OpenAI layer accepts reasoning_effort="none" but keeps thinking,
    so it gets a thinking budget of 0 through Google's own extension field.
    """
    if not effort or effort == "off":
        return {}
    if effort == "none" and is_google(base_url):
        return {"extra_body": {"google": {"thinking_config": {"thinking_budget": 0}}}}
    return {"reasoning_effort": effort}


def sdk_options(fields: dict) -> dict:
    """Map effort_fields() to openai-python keyword arguments."""
    options = {}
    if "reasoning_effort" in fields:
        options["reasoning_effort"] = fields["reasoning_effort"]
    rest = {k: v for k, v in fields.items() if k != "reasoning_effort"}
    if rest:
        options["extra_body"] = rest
    return options
