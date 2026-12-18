"""Local stand-in for the OpenAI API, for testing without paid credit.

It mirrors the behaviour the app depends on, as documented by OpenAI:
  * GET  /v1/models            list shape, 401 for unknown keys
  * POST /v1/chat/completions  error body shape {"error": {message, type, param, code}}
      - 401 invalid_api_key
      - 429 insufficient_quota (account without credit)
      - 429 rate_limit_exceeded (transient)
      - 404 model_not_found
      - 400 unsupported_parameter: reasoning_effort on non-reasoning models,
            max_tokens on reasoning models
      - 400 unsupported_value: temperature != 1 on reasoning models,
            reasoning_effort values a model does not accept
Responses are deterministic and never forward test content to a third party.

Keys:
  sk-test-ok            works
  sk-test-noquota       valid key, no credit (models list works, chat -> 429 quota)
  sk-test-ratelimit     first 3 chat calls -> 429 rate_limit_exceeded, then works
  sk-test-quota-after   quota runs out after 12 chat calls

Run:  python mock_openai.py [port]   (default 8899)
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MERGE_SLEEP = float(__import__("os").environ.get("MOCK_MERGE_SLEEP") or 0)
KEYS = {"sk-test-ok", "sk-test-noquota", "sk-test-ratelimit", "sk-test-quota-after"}

# model -> accepted reasoning_effort values (None = not a reasoning model)
MODELS = {
    "demo/flash": None,
    "gpt-5": ("minimal", "low", "medium", "high"),
    "gpt-5-mini": ("minimal", "low", "medium", "high"),
    "gpt-5-nano": ("minimal", "low", "medium", "high"),
    "gpt-5.1": ("none", "low", "medium", "high"),
    "o4-mini": ("low", "medium", "high"),
    "gpt-4.1-mini": None,
    "gpt-4o-mini": None,
}
OTHER_MODELS = ["text-embedding-3-small", "tts-1", "whisper-1", "dall-e-3", "gpt-image-1",
                "gpt-5-codex", "gpt-realtime", "omni-moderation-latest", "gpt-5-pro"]

lock = threading.Lock()
calls: dict[str, int] = {}
stats = {"chat": 0, "errors": {}, "kinds": {}}


def kind_of(prompt: str) -> str:
    if "building a translation glossary" in prompt:
        return "glossary"
    if "translated in different ways" in prompt:
        return "glossary_resolve"
    if "terminologist" in prompt:
        return "term_upstream"
    if "one object per input item" in prompt:
        return "merged"
    if "## Here is the input:" in prompt:
        return "batch_upstream"
    return "single"


def err(status: int, message: str, etype: str, code: str | None, param: str | None = None):
    return status, {"error": {"message": message, "type": etype, "param": param, "code": code}}


def answer(prompt: str) -> str:
    if "terminologist" in prompt and "JSON array" in prompt:
        return "[]"
    if "building a translation glossary" in prompt:
        return json.dumps([{"src": "approved algorithm", "tgt": "核准的演算法"},
                           {"src": "MA", "tgt": "麻薩諸塞州"}], ensure_ascii=False)
    if "translated in different ways" in prompt:
        return "[]"
    if "one object per input item" in prompt:
        items = json.loads(prompt.rsplit("\nInput:\n", 1)[1])
        if MERGE_SLEEP:
            time.sleep(MERGE_SLEEP)
        return json.dumps([{"id": d["id"], "output": "符合本標準的實作應使用核准的演算法。" if "comply with this standard" in d["text"]
                            else "測試譯文 " + d["text"]} for d in items], ensure_ascii=False)
    m = re.search(r"Now translate the following text:\s*\n\n(.*)\Z", prompt, re.S)
    if not m:
        m = re.search(r"Input:\s*\n\n(.*)\Z", prompt, re.S)
    if not m:
        m = re.search(r"\A.*?\n\n(.*)\Z", prompt, re.S)
    text = (m.group(1) if m else prompt).strip()
    return "符合本標準的實作應使用核准的演算法。" if "comply with this standard" in text else "測試譯文 " + text


def chat(key: str, body: dict):
    model = body.get("model")
    with lock:
        calls[key] = calls.get(key, 0) + 1
        n = calls[key]
    if key == "sk-test-noquota" or (key == "sk-test-quota-after" and n > 12):
        return err(429, "You exceeded your current quota, please check your plan and billing details. "
                   "For more information on this error, read the docs: "
                   "https://platform.openai.com/docs/guides/error-codes/api-errors.",
                   "insufficient_quota", "insufficient_quota")
    if key == "sk-test-ratelimit" and n <= 3:
        return err(429, f"Rate limit reached for {model} on requests per min (RPM): Limit 3, Used 3. "
                   "Please try again in 20ms.", "requests", "rate_limit_exceeded")
    if model not in MODELS:
        return err(404, f"The model `{model}` does not exist or you do not have access to it.",
                   "invalid_request_error", "model_not_found")
    efforts = MODELS[model]
    if efforts is None and "reasoning_effort" in body:
        return err(400, "Unsupported parameter: 'reasoning_effort' is not supported with this model.",
                   "invalid_request_error", "unsupported_parameter", "reasoning_effort")
    if efforts is not None:
        if "max_tokens" in body:
            return err(400, "Unsupported parameter: 'max_tokens' is not supported with this model. "
                       "Use 'max_completion_tokens' instead.", "invalid_request_error",
                       "unsupported_parameter", "max_tokens")
        if "temperature" in body and body["temperature"] != 1:
            return err(400, "Unsupported value: 'temperature' does not support 0.0 with this model. "
                       "Only the default (1) value is supported.", "invalid_request_error",
                       "unsupported_value", "temperature")
        eff = body.get("reasoning_effort")
        if eff is not None and eff not in efforts:
            allowed = ", ".join(f"'{e}'" for e in efforts)
            return err(400, f"Unsupported value: 'reasoning_effort' does not support '{eff}' with this "
                       f"model. Supported values are: {allowed}.", "invalid_request_error",
                       "unsupported_value", "reasoning_effort")
    prompt = "\n".join(str(m.get("content", "")) for m in body.get("messages", []) if m.get("role") == "user")
    content = answer(prompt)
    if body.get("response_format", {}).get("type") == "json_object" and not content.lstrip().startswith(("{", "[")):
        content = json.dumps({"translation": content}, ensure_ascii=False)
    ptok, ctok = max(1, len(prompt) // 4), max(1, len(content) // 2)
    return 200, {
        "id": f"chatcmpl-mock{int(time.time() * 1000)}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": content, "refusal": None}}],
        "usage": {"prompt_tokens": ptok, "completion_tokens": ctok, "total_tokens": ptok + ctok,
                  "prompt_tokens_details": {"cached_tokens": 0}},
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, payload: dict):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if status == 429:
            self.send_header("retry-after-ms", "50")
        self.end_headers()
        self.wfile.write(data)
        with lock:
            if status != 200:
                stats["errors"][str(status)] = stats["errors"].get(str(status), 0) + 1

    def _key(self):
        auth = self.headers.get("Authorization", "")
        key = auth[7:] if auth.startswith("Bearer ") else ""
        if key not in KEYS:
            masked = (key[:3] + "*" * 6 + key[-4:]) if len(key) > 8 else "***"
            self._send(*err(401, f"Incorrect API key provided: {masked}. You can find your API key at "
                            "https://platform.openai.com/account/api-keys.", "invalid_request_error",
                            "invalid_api_key"))
            return None
        return key

    def do_GET(self):
        if self.path.rstrip("/") == "/stats":
            return self._send(200, {"calls": calls, **stats})
        if self.path.rstrip("/") != "/v1/models":
            return self._send(*err(404, "Not found", "invalid_request_error", None))
        if self._key() is None:
            return
        data = [{"id": m, "object": "model", "created": 1700000000, "owned_by": "system"}
                for m in list(MODELS) + OTHER_MODELS]
        data[0]["name"] = "Flash 1214"
        self._send(200, {"object": "list", "data": data})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if self.path.rstrip("/") != "/v1/chat/completions":
            return self._send(*err(404, "Not found", "invalid_request_error", None))
        key = self._key()
        if key is None:
            return
        try:
            body = json.loads(raw)
        except Exception:
            return self._send(*err(400, "We could not parse the JSON body of your request.",
                                   "invalid_request_error", None))
        with lock:
            stats["chat"] += 1
            prompt = "\n".join(str(m.get("content", "")) for m in body.get("messages", []) if m.get("role") == "user")
            k = kind_of(prompt)
            stats["kinds"][k] = stats["kinds"].get(k, 0) + 1
        self._send(*chat(key, body))

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8899
    print(f"mock OpenAI on http://127.0.0.1:{port}/v1", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
