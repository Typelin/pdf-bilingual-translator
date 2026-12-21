"""Runtime patches for pdf2zh-next translators.

Imported at module level by server.py. pdf2zh-next runs every translation in a
multiprocessing child (spawn on Windows) that re-imports the main module as
``__mp_main__``, so these patches also take effect inside that child.
"""

from __future__ import annotations

import functools
import html
import logging
import os
import re
import threading

import requests

import batching
import endpoints
import layout_fix

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)

class FatalTranslationError(RuntimeError):
    """An error that retrying cannot fix (bad key, no quota, unknown model)."""


# Bump whenever prompt/post-processing guards change so stale cached LLM replies
# (for example, invented tags or formula placeholders wrapped inside <style>)
# are not served again on normal ignore_cache=False runs.
CACHE_REV = "20261221-v15"
FAIL_FILE_ENV = "PDF_TRANSLATOR_FAIL_FILE"
_fatal_message: str | None = None


def _report_fatal(message: str) -> None:
    """Remember the first fatal error and tell the parent process through a file."""
    global _fatal_message
    if _fatal_message is None:
        _fatal_message = message
        path = os.environ.get(FAIL_FILE_ENV)
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(message)
            except OSError:
                pass


GOOGLE_ENDPOINT = "https://clients5.google.com/translate_a/t"
_GOOGLE_LANG = {"zh": "zh-CN", "zh-cn": "zh-CN", "zh-tw": "zh-TW", "zh-hk": "zh-TW"}


def _google_lang(code: str) -> str:
    return _GOOGLE_LANG.get(code.lower(), code)


def google_translate_once(text: str, sl: str, tl: str, session: requests.Session) -> str:
    """Translate one text block with the free Google endpoint."""
    resp = session.post(
        GOOGLE_ENDPOINT,
        params={"client": "dict-chrome-ex", "sl": _google_lang(sl), "tl": _google_lang(tl)},
        data={"q": text},
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    item = data[0] if isinstance(data, list) and data else data
    # sl=auto answers [[translation, detected_lang]]; a fixed sl answers [translation]
    if isinstance(item, list):
        item = item[0]
    if not isinstance(item, str):
        raise ValueError(f"unexpected google response: {str(data)[:200]}")
    return batching.soft_break_urls(html.unescape(item))


def _fail_loudly(attempt, message: str):
    """Turn exhausted retries of a free engine into a reported fatal error."""

    def do_translate(self, text, rate_limit_params: dict | None = None):
        if _fatal_message:
            raise FatalTranslationError(_fatal_message)
        try:
            return attempt(self, text)
        except Exception as exc:
            _report_fatal(f"{message}（{exc.__class__.__name__}）")
            raise FatalTranslationError(_fatal_message) from None

    return do_translate


_GOOGLE_PH_SPACE = re.compile(r"\{\s*v\s*(\d+)\s*\}", re.I)


def _protect_google_placeholders(source: str, out: str, retry_fn) -> str:
    """Ensure free Google output keeps every {vN} math placeholder intact."""
    if not batching.PLACEHOLDER.search(source):
        return out
    def _clean(raw: str) -> str:
        s = _GOOGLE_PH_SPACE.sub(lambda m: f"{{v{m.group(1)}}}", raw or "")
        s = batching.strip_unknown_tags(source, s)
        s = batching.unwrap_style_placeholders(source, s)
        s = batching.clean_output_punctuation(source, s)
        return s
    cleaned = _clean(out)
    if batching.placeholders_match(source, cleaned):
        return cleaned
    try:
        cleaned2 = _clean(retry_fn())
        if batching.placeholders_match(source, cleaned2):
            return cleaned2
    except Exception:  # noqa: BLE001 - fall back to repairing the first reply
        pass
    return batching.repair_placeholders(source, cleaned)


def _patch_google() -> None:
    # translate.google.com/m answers scripted traffic with a captcha redirect.
    # The Chrome dictionary endpoint still works and keeps {v1} / <b> placeholders.
    from pdf2zh_next.translator.translator_impl import google as gmod
    from tenacity import before_sleep_log, retry, stop_after_attempt, wait_exponential

    local = threading.local()

    def session() -> requests.Session:
        s = getattr(local, "s", None)
        if s is None:
            s = requests.Session()
            s.headers["User-Agent"] = UA
            local.s = s
        return s

    @retry(
        stop=stop_after_attempt(6),
        wait=wait_exponential(multiplier=2, min=2, max=60),
        before_sleep=before_sleep_log(gmod.logger, logging.WARNING),
        reraise=True,
    )
    def attempt(self, text):
        chunk = text[:5000]
        out = google_translate_once(chunk, self.lang_in, self.lang_out, session())
        out = _protect_google_placeholders(
            chunk, out, lambda: google_translate_once(chunk, self.lang_in, self.lang_out, session()))
        return gmod.remove_control_characters(out)

    gmod.GoogleTranslator.do_translate = _fail_loudly(
        attempt, "Google 渠道連續失敗，可能暫時限制了這台電腦的請求。請稍後再試，或改用其他渠道。")


def quota_error(body) -> str | None:
    err = body.get("error", body) if isinstance(body, dict) else body
    if not isinstance(err, dict):
        err = {"message": str(err)}
    code = str(err.get("code") or "")
    if code.endswith(("_spend_limit_exceeded", "_usage_limit_exceeded")):
        return f"已達 API 使用或消費上限（429 {code}），請確認服務商的預算設定。"
    if code == "insufficient_quota" or err.get("type") == "insufficient_quota" or (
        not code and "quota" in str(err.get("message", "")).lower()
    ):
        return "API 帳戶沒有可用額度（429 insufficient_quota）。請到服務商後台確認餘額或預付額度是否過期。"
    return None


def _api_error_message(exc) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])[:300]
    return str(exc)[:300]


def _patch_openai() -> None:
    """Retry what is transient, stop at once on what is not.

    Upstream retries every 429 up to 100 times, so an account without credit
    (429 insufficient_quota) would stall a job for about 25 minutes.
    """
    import openai
    from pdf2zh_next.translator.translator_impl import openai as omod
    from tenacity import (before_sleep_log, retry, retry_if_exception,
                          stop_after_attempt, wait_exponential)

    def classify(exc: Exception) -> str | None:
        if isinstance(exc, openai.RateLimitError):
            return quota_error(getattr(exc, "body", None)) or quota_error({"code": getattr(exc, "code", None)})
        if isinstance(exc, openai.AuthenticationError):
            return "API Key 無效或已被停用（401）。"
        if isinstance(exc, openai.PermissionDeniedError):
            return f"沒有使用這個模型的權限（403）：{_api_error_message(exc)}"
        if isinstance(exc, openai.NotFoundError):
            return f"找不到這個模型或端點（404）：{_api_error_message(exc)}"
        if isinstance(exc, openai.BadRequestError):
            return f"服務拒絕了請求參數（400）：{_api_error_message(exc)}"
        return None

    def transient(exc: BaseException) -> bool:
        return isinstance(exc, (openai.RateLimitError, openai.APITimeoutError,
                                openai.APIConnectionError, openai.InternalServerError))

    def guard(fn):
        @functools.wraps(fn)
        def inner(self, *args, **kwargs):
            if _fatal_message:
                raise FatalTranslationError(_fatal_message)
            try:
                return fn(self, *args, **kwargs)
            except openai.APIError as exc:
                message = classify(exc)
                if message:
                    _report_fatal(message)
                    raise FatalTranslationError(message) from None
                raise
        return inner

    for name in ("do_translate", "do_llm_translate"):
        original = getattr(omod.OpenAITranslator, name)
        raw = getattr(original, "__wrapped__", original)
        wrapped = retry(
            retry=retry_if_exception(transient),
            stop=stop_after_attempt(10),
            wait=wait_exponential(multiplier=2, min=2, max=60),
            before_sleep=before_sleep_log(omod.logger, logging.WARNING),
            reraise=True,
        )(guard(raw))
        setattr(omod.OpenAITranslator, name, wrapped)

    def send_merged(self, prompt):
        """One merged request from batching.Coalescer: returns (content, finish_reason)."""
        response = self.client.chat.completions.create(
            model=self.model, **self.options.copy(),
            messages=[{"role": "user", "content": prompt}])
        _count_usage(self, getattr(response, "usage", None))
        choice = response.choices[0]
        content = self._remove_cot_content((choice.message.content or "").strip())
        return content, getattr(choice, "finish_reason", None)

    omod.OpenAITranslator._send_merged = retry(
        retry=retry_if_exception(transient),
        stop=stop_after_attempt(10),
        wait=wait_exponential(multiplier=2, min=2, max=60),
        before_sleep=before_sleep_log(omod.logger, logging.WARNING),
        reraise=True,
    )(guard(send_merged))

    # Paragraph prompts from the engine's worker threads are merged into a few
    # large requests (batching.py). Cache lookups and writes stay per prompt.
    single_request = omod.OpenAITranslator.do_llm_translate

    def do_llm_translate(self, text, rate_limit_params: dict = None):
        # BabelDOC marks its own paragraph batches with request_json_mode; the
        # merged prompt asks for a JSON array itself, so those merge too.
        if text is None:
            return single_request(self, text, rate_limit_params)
        coalescer = getattr(self, "_coalescer", None)
        if coalescer is None:
            return single_request(self, text, rate_limit_params)
        return coalescer.submit(text)

    omod.OpenAITranslator.do_llm_translate = do_llm_translate

    # Upstream caches by model name and prompt only, so two providers serving a
    # model with the same name would share (possibly wrong) cached translations.
    original_init = omod.OpenAITranslator.__init__

    @functools.wraps(original_init)
    def __init__(self, settings, *args, **kwargs):
        original_init(self, settings, *args, **kwargs)
        configure_translator(self, settings.translate_engine_settings)
        if os.environ.get(batching.CONCURRENCY_ENV):
            from pdf2zh_next.translator.base_rate_limiter import BaseRateLimiter
            concurrency, batch_chars, title = batching.settings_from_env()
            # The coalescer caps requests in flight; a per-paragraph rate limit
            # would only delay collecting paragraphs into a batch.
            self.rate_limiter = BaseRateLimiter()
            self._coalescer = batching.Coalescer(
                lambda prompt: self._send_merged(prompt),
                lambda prompt: single_request(self, prompt, None),
                concurrency, batch_chars, title)

    omod.OpenAITranslator.__init__ = __init__


def _count_usage(translator, usage) -> None:
    if not usage:
        return
    try:
        if getattr(usage, "total_tokens", None):
            translator.token_count.inc(usage.total_tokens)
        if getattr(usage, "prompt_tokens", None):
            translator.prompt_token_count.inc(usage.prompt_tokens)
        if getattr(usage, "completion_tokens", None):
            translator.completion_token_count.inc(usage.completion_tokens)
        cached = getattr(usage, "prompt_cache_hit_tokens", None)
        if cached is None:
            cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", None)
        if cached:
            translator.cache_hit_prompt_token_count.inc(cached)
    except Exception:  # noqa: BLE001 - usage numbers are informational
        logging.getLogger(__name__).debug("token usage unavailable", exc_info=True)


def configure_translator(translator, engine) -> None:
    """Apply endpoint quirks to an upstream OpenAITranslator after its own __init__."""
    import openai

    base_url = getattr(engine, "openai_base_url", None) or "default"
    translator.add_cache_impact_parameters("base_url", str(base_url).rstrip("/"))
    translator.add_cache_impact_parameters("pdf_translator_cache_rev", CACHE_REV)
    import hashlib, word_boundaries
    gaps = os.environ.get(word_boundaries.ENV)
    if gaps:
        translator.add_cache_impact_parameters("source_gaps", hashlib.sha256(gaps.encode()).hexdigest())
    us_pairs = os.environ.get(word_boundaries.ENV_UNDERSCORES)
    if us_pairs is not None:
        translator.add_cache_impact_parameters("source_underscores", hashlib.sha256(us_pairs.encode()).hexdigest())
    # Same headers and thinking fields as the settings page test (endpoints.py).
    headers = endpoints.auth_headers(base_url, getattr(engine, "openai_api_key", None))
    extra = {k: v for k, v in headers.items() if k.lower() != "authorization"}
    if "Authorization" not in headers:
        extra["Authorization"] = openai.Omit()  # Vertex answers 401 to a Bearer API key
    if extra:
        translator.options["extra_headers"] = extra
    effort = translator.options.pop("reasoning_effort", None)
    translator.options.update(endpoints.sdk_options(endpoints.effort_fields(base_url, effort)))
    translator.model = endpoints.normalize_model(base_url, translator.model)


def _quiet_engine_logs() -> None:
    # A fatal error makes every queued paragraph fail; babeldoc would print a
    # full traceback for each of them. One clear message is enough.
    for name in ("babeldoc.utils.priority_thread_pool_executor",
                 "babeldoc.format.pdf.translation_config"):
        logging.getLogger(name).setLevel(logging.ERROR)
    # Per-job call-count summaries; useful for upstream debugging, noise here.
    for name in ("pdf2zh_next.translator.base_translator", "babeldoc.translator.translator"):
        logging.getLogger(name).setLevel(logging.WARNING)


def apply() -> None:
    import engine_aliases
    _quiet_engine_logs()
    for patch in (_patch_google, _patch_openai, layout_fix.patch, engine_aliases.patch):
        try:
            patch()
        except Exception:  # a broken patch must not stop the app from starting
            logging.getLogger(__name__).exception("patch %s failed", patch.__name__)
