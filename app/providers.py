"""Talk to OpenAI-compatible endpoints: list models, test a model, probe reasoning."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import requests

import endpoints
from engine_patches import UA, google_translate_once, quota_error
from endpoints import is_anthropic

NON_CHAT = re.compile(
    r"(embed|tts|whisper|dall-e|davinci|babbage|moderation|image|audio|realtime|"
    r"transcribe|search|rerank|computer-use|sora|speech|vision-preview|codex|deep-research|"
    r"-pro\b|instruct)",
    re.I,
)
REASONING_HINT = re.compile(
    r"^(o\d|gpt-[5-9]|gpt-oss|deepseek-r|deepseek-reasoner|deepseek-v[4-9]|gemini-([3-9]|2\.5)|"
    r"qwen3|qwq|grok-3-mini|kimi-k2|glm-4\.[5-9])",
    re.I,
)

SAMPLE = "Implementations that comply with this standard shall employ approved algorithms."

# Vertex AI has no model listing for API keys; countTokens is free and tells
# whether a model exists for the key's project.
VERTEX_CANDIDATES = [
    f"gemini-{v}-{t}{s}"
    for v in ("4", "3.8", "3.5", "3.1", "3", "2.5")
    for t in ("pro", "flash", "flash-lite")
    for s in ("", "-preview")
]


def _client(base_url: str, api_key: str | None, timeout: float = 30) -> httpx.Client:
    headers = {"User-Agent": "pdf-bilingual-translator/1.0", **endpoints.auth_headers(base_url, api_key)}
    return httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout)


def _error_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, list) and data:  # Google wraps errors in a one-item list
            data = data[0]
        if resp.status_code == 429 and (message := quota_error(data)):
            return message
        err = data.get("error", data)
        if isinstance(err, dict):
            return str(err.get("message") or err)[:300]
        return str(err)[:300]
    except Exception:
        return resp.text[:300]


def explain_http(status: int, detail: str) -> str:
    if status == 401:
        return "API Key 無效或已過期（401）。請確認金鑰是否正確。"
    if status == 403:
        return f"服務拒絕存取（403）：{detail}"
    if status == 404:
        if "model" in detail.lower():
            return f"找不到這個模型，或這把金鑰不能用它（404）：{detail}"
        return "找不到這個端點（404）。API 網址通常要以 /v1 結尾。"
    if status == 429 and detail.startswith(("已達 API", "API 帳戶")):
        return detail
    if status == 429:
        return f"請求太頻繁，被暫時限流（429）：{detail}"
    return f"服務回應錯誤（{status}）：{detail}"


def resolve_base(base_url: str, api_key: str | None) -> tuple[str, str | None]:
    """Pick the Google endpoint that matches the key. Returns (base_url, problem)."""
    base = base_url.strip().rstrip("/")
    if not endpoints.is_google(base) or not api_key:
        return base, None
    if not endpoints.is_vertex_express_key(api_key):
        return endpoints.AI_STUDIO_BASE, None
    if endpoints.is_vertex(base) and "/projects/" in base:
        return base, None
    # The project number is only reported back in the error for an unknown model.
    try:
        resp = httpx.post(
            f"https://{endpoints.VERTEX_HOST}/v1/publishers/google/models/__probe__:countTokens",
            json={"contents": [{"role": "user", "parts": [{"text": "x"}]}]},
            headers={"x-goog-api-key": api_key, "User-Agent": "pdf-bilingual-translator/1.0"}, timeout=20)
    except httpx.HTTPError as exc:
        return base, f"連不上 Vertex AI：{exc.__class__.__name__}"
    m = re.search(r"projects/(\d+)/", resp.text)
    if not m:
        return base, explain_http(resp.status_code, _error_text(resp))
    return f"https://{endpoints.VERTEX_HOST}/v1/projects/{m.group(1)}/locations/global/endpoints/openapi", None


def _vertex_models(base_url: str, api_key: str) -> dict:
    root = base_url.split("/endpoints/")[0]
    body = {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}

    def exists(model: str) -> bool:
        try:
            return httpx.post(f"{root}/publishers/google/models/{model}:countTokens", json=body,
                              headers={"x-goog-api-key": api_key}, timeout=20).status_code == 200
        except httpx.HTTPError:
            return False

    with ThreadPoolExecutor(8) as pool:
        found = [m for m, ok in zip(VERTEX_CANDIDATES, pool.map(exists, VERTEX_CANDIDATES)) if ok]
    if not found:
        return {"ok": False, "error": "這把 Vertex AI 金鑰沒有可用的 Gemini 模型，請確認專案已啟用 Vertex AI API。"}
    ids = ["google/" + m for m in found]
    names = {"google/" + m: " ".join(p.capitalize() for p in m.split("-")) for m in found}
    return {"ok": True, "models": ids, "all_models": ids, "names": names, "base_url": base_url}


def list_models(base_url: str, api_key: str | None) -> dict:
    base_url, problem = resolve_base(base_url, api_key)
    if problem:
        return {"ok": False, "error": problem}
    if endpoints.is_vertex(base_url) and api_key:
        return _vertex_models(base_url, api_key)
    try:
        with _client(base_url, api_key, 20) as c:
            resp = c.get("/models", params={"limit": 1000} if is_anthropic(base_url) else None)
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"連不上 {base_url}：{exc.__class__.__name__}"}
    if resp.status_code != 200:
        return {"ok": False, "error": explain_http(resp.status_code, _error_text(resp))}
    try:
        payload = resp.json()
        items = payload.get("data", payload.get("models"))
        if not isinstance(items, list):
            raise ValueError
    except Exception:
        return {"ok": False, "error": "回應不是模型清單格式"}
    names = {}
    for m in items:
        if isinstance(m, str):
            m = {"id": m}
        if not isinstance(m, dict):
            continue
        mid = m.get("id") or m.get("name")
        if isinstance(mid, str) and mid.strip():
            mid = mid.strip()
            if endpoints.host(base_url) == endpoints.AI_STUDIO_HOST:
                mid = mid.removeprefix("models/")
            # AI Studio puts the id in "name" (models/...); only a separate label is a display name.
            name = m.get("display_name") or (m.get("name") if m.get("id") else None)
            names[mid] = name.strip() if isinstance(name, str) else ""
    ids = sorted(names, key=str.casefold)
    if not ids:
        return {"ok": False, "error": "服務沒有列出模型，請確認存取權限或手動輸入模型 ID。"}
    chat = [m for m in ids if not NON_CHAT.search(m)]
    return {"ok": True, "models": chat, "all_models": ids, "names": names, "base_url": base_url}


def _chat(c: httpx.Client, model: str, extra: dict) -> httpx.Response:
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": "Translate the user's text into Traditional Chinese (Taiwan). Output only the translation."},
            {"role": "user", "content": SAMPLE},
        ],
        **extra,
    }
    return c.post("/chat/completions", json=body)


def _reasoning_tokens(resp: httpx.Response) -> int | None:
    try:
        usage = resp.json().get("usage") or {}
        return (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    except (ValueError, AttributeError):
        return None


def test_model(base_url: str, api_key: str | None, model: str, effort: str | None = None) -> dict:
    """One real translation request, then thinking-level probes."""
    base_url, problem = resolve_base(base_url, api_key)
    if problem:
        return {"ok": False, "error": problem}
    model = endpoints.normalize_model(base_url, model)
    t0 = time.perf_counter()
    try:
        with _client(base_url, api_key, 90) as c:
            resp = _chat(c, model, {})
            latency = round(time.perf_counter() - t0, 2)
            if resp.status_code != 200:
                return {"ok": False, "error": explain_http(resp.status_code, _error_text(resp))}
            try:
                sample = resp.json()["choices"][0]["message"]["content"].strip()
            except Exception:
                return {"ok": False, "error": "模型有回應，但格式不是 chat completions"}
            sample = re.sub(r"(?s)<think>.*?</think>", "", sample).strip()
            if not sample:
                return {"ok": False, "error": "模型沒有回傳譯文，請換一個對話模型。"}

            reasoning = False
            reasoning_note = ""
            none_ok = False
            if is_anthropic(base_url):
                # The compatibility layer accepts reasoning_effort but ignores it.
                r2 = None
                reasoning_note = "Claude 的相容介面會忽略思考強度參數，由模型自行決定。"
            else:
                r2 = _chat(c, model, endpoints.effort_fields(base_url, "low"))
            if r2 is not None and r2.status_code == 200:
                reasoning = True
                r_none = _chat(c, model, endpoints.effort_fields(base_url, "none"))
                none_ok = r_none.status_code == 200 and not _reasoning_tokens(r_none)
            elif r2 is not None:
                reasoning_note = _error_text(r2)
            effort_ok, effort_note = True, ""
            if reasoning and effort and effort not in ("off", "low", "none"):
                r3 = _chat(c, model, endpoints.effort_fields(base_url, effort))
                if r3.status_code != 200:
                    effort_ok, effort_note = False, _error_text(r3)
            elif effort == "none" and reasoning and not none_ok:
                effort_ok, effort_note = False, "這個模型無法關閉思考。"
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"連不上 {base_url}：{exc.__class__.__name__}"}
    # Some gateways accept and silently ignore unknown fields; the name hint lets
    # the UI warn that the setting may have no effect.
    likely = bool(REASONING_HINT.search(model.split("/")[-1]))
    return {
        "ok": True,
        "base_url": base_url,
        "model": model,
        "latency": latency,
        "sample": sample[:200],
        "reasoning_supported": reasoning,
        "reasoning_likely": likely,
        "reasoning_off_supported": none_ok,
        "reasoning_note": reasoning_note[:200],
        "effort_ok": effort_ok,
        "effort_note": effort_note[:300],
    }


def preflight(base_url: str, api_key: str | None, model: str, reasoning_effort: str | None) -> str | None:
    """One small request with the exact job parameters. Returns a problem or None."""
    extra = endpoints.effort_fields(base_url, reasoning_effort)
    model = endpoints.normalize_model(base_url, model)
    try:
        with _client(base_url, api_key, 90) as c:
            resp = _chat(c, model, extra)
    except httpx.HTTPError as exc:
        return f"連不上翻譯服務 {base_url}（{exc.__class__.__name__}）。請確認網路或本機模型是否已啟動。"
    if resp.status_code == 200:
        try:
            if resp.json()["choices"][0]["message"]["content"].strip():
                return None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            pass
        return "服務沒有回傳有效的譯文，請確認模型支援 Chat Completions。"
    detail = _error_text(resp)
    if resp.status_code == 429:
        try:
            problem = quota_error(resp.json())
        except ValueError:
            problem = quota_error(detail)
        if problem:
            return problem
        return None  # transient rate limit; the engine retries with backoff
    return explain_http(resp.status_code, detail)


def test_free(engine: str) -> dict:
    t0 = time.perf_counter()
    if engine == "google":
        s = requests.Session()
        s.headers["User-Agent"] = UA
        try:
            out = google_translate_once(SAMPLE, "en", "zh-TW", s)
        except Exception as exc:
            return {"ok": False, "error": f"Google 渠道目前無法使用：{exc}"}
        return {"ok": True, "latency": round(time.perf_counter() - t0, 2), "sample": out}
    if engine == "siliconflowfree":
        return {"ok": True, "latency": None, "sample": "",
                "note": "這個渠道由 pdf2zh 專案提供，尖峰時段常被限流，無法事先測試。"}
    return {"ok": False, "error": "未知的渠道"}
