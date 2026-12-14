"""Provider-agnostic LLM access for the knowledge extraction engine.

The universal interface is the OpenAI-compatible `/chat/completions` HTTP
endpoint, which Ollama, vLLM, llama.cpp's server, and hosted APIs all expose.
We speak it with stdlib urllib only — no vendor SDK dependency — so swapping
the backend is purely a matter of GRAP_LLM_BASE_URL / GRAP_LLM_MODEL env vars.

`StubProvider` backs deterministic, offline tests and demo runs.
"""

from __future__ import annotations

import copy
import json
import os
import time
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Iterator, List, Optional, Protocol, runtime_checkable

# Numeric IPv4 avoids Windows' ~2-second failed ::1 connection before every
# request to the local IPv4-only Ollama server. Explicit endpoints still win.
DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"
DEFAULT_MODEL = "llama3.1"


@runtime_checkable
class LLMProvider(Protocol):
    """Single-turn completion: a system + user prompt in, text out."""

    name: str

    def complete(self, system: str, user: str) -> str:
        ...


class StubProvider:
    """Deterministic provider for tests / offline demo.

    Pass `responses` (returned in order, last one repeats), a `handler`
    callable, or rely on `default`. Records `.calls` for assertions.
    """

    name = "stub"

    def __init__(self, responses: Optional[List[str]] = None,
                 handler: Optional[Callable[[str, str], str]] = None,
                 default: str = "{}") -> None:
        self._responses = list(responses) if responses else None
        self._handler = handler
        self._default = default
        self._i = 0
        self.calls: List[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        if self._handler is not None:
            return self._handler(system, user)
        if self._responses:
            r = self._responses[min(self._i, len(self._responses) - 1)]
            self._i += 1
            return r
        return self._default

    def stream(self, system: str, user: str):
        """Yield the canned response in pieces (so offline UIs still animate)."""
        text = self.complete(system, user)
        for piece in re.findall(r"\S+\s*", text) or [text]:
            yield piece


def _extra_body_from_env() -> dict:
    """Optional JSON dict merged into every request payload (GRAP_LLM_EXTRA_BODY).

    Lets deployments pass server-specific fields without code changes — e.g.
    llama.cpp reasoning models (Bonsai, Qwen3):
    GRAP_LLM_EXTRA_BODY='{"chat_template_kwargs": {"enable_thinking": false}}'
    turns off thinking for fast batch extraction."""
    raw = os.environ.get("GRAP_LLM_EXTRA_BODY", "")
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def _completion_usage(body: object) -> Optional[dict]:
    """Map an OpenAI ``usage`` object to ``{"prompt", "completion"}``.

    ``None`` when the server sends no integer prompt and completion counts.
    """
    if not isinstance(body, dict):
        return None
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return None
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    if (isinstance(prompt, bool) or isinstance(completion, bool)
            or not isinstance(prompt, int) or not isinstance(completion, int)):
        return None
    return {"prompt": prompt, "completion": completion}


def _check_finish_reason(choice: dict) -> None:
    # Some compatible servers omit this field. Honor explicit failure signals:
    # valid-looking partial JSON must never replace previously extracted claims.
    reason = choice.get("finish_reason")
    if reason is not None and reason != "stop":
        raise RuntimeError(f"LLM completion is incomplete (finish_reason={reason!r}); "
                           "no extraction should be committed. For length limits, "
                           "reduce the source chunk or increase GRAP_LLM_MAX_TOKENS.")


class OpenAICompatProvider:
    """Talks to any OpenAI-compatible /chat/completions server via urllib."""

    name = "openai-compat"

    def __init__(self, base_url: Optional[str] = None, model: Optional[str] = None,
                 api_key: Optional[str] = None, timeout: Optional[float] = None,
                 temperature: float = 0.0, extra_body: Optional[dict] = None) -> None:
        self.base_url = (base_url or os.environ.get("GRAP_LLM_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")
        self.model = model or os.environ.get("GRAP_LLM_MODEL", DEFAULT_MODEL)
        self.api_key = api_key or os.environ.get("GRAP_LLM_API_KEY")
        if timeout is None:
            # Long legal/technical chunks on slow local hardware can exceed the
            # old fixed 120s (law-ro pilot lost 6 chunks to it).
            try:
                timeout = float(os.environ.get("GRAP_LLM_TIMEOUT", "120"))
            except ValueError:
                timeout = 120.0
        self.timeout = timeout
        self.temperature = temperature
        self.extra_body = extra_body if extra_body is not None else _extra_body_from_env()
        # Safety cap on generation length. Extraction emitted no max_tokens at
        # all, so a degenerating model could decode until it hit the context
        # limit: across 717 real law-ro generations the median was 524 tokens
        # but the tail reached 3768 — runaway repetition that is garbage anyway.
        # 2048 bounds that (truncates ~2% of chunks) without cutting legitimate
        # output (p95 = 1612). Lower it to trade extraction completeness for
        # speed: savings track truncation ~1:1, since decode time is in the bulk
        # of generations, not the tail. 0 disables the cap.
        try:
            self.max_tokens = int(os.environ.get("GRAP_LLM_MAX_TOKENS", "2048"))
        except ValueError:
            self.max_tokens = 2048

        # Retry transient failures (timeouts, HTTP 5xx) with exponential backoff.
        # Without this, a momentary GPU/slot contention on a shared local server
        # permanently drops the chunk (law-ro 200-doc run lost ~155 chunks this
        # way). Client errors (4xx) are NOT retried — they won't fix themselves.
        try:
            self.retries = int(os.environ.get("GRAP_LLM_RETRIES", "4"))
        except ValueError:
            self.retries = 4
        try:
            self.retry_backoff = float(os.environ.get("GRAP_LLM_RETRY_BACKOFF", "2.0"))
        except ValueError:
            self.retry_backoff = 2.0

    def _open(self, request):
        return urllib.request.urlopen(request, timeout=self.timeout)

    def with_json_schema(self, schema: dict) -> OpenAICompatProvider:
        """A request-scoped configuration; the shared provider remains unchanged."""
        configured = copy.copy(self)
        configured.extra_body = {**self.extra_body, "response_format": {
            "type": "json_schema", "json_schema": {
                "name": "document_claims", "strict": True, "schema": schema}}}
        return configured

    def _payload(self, system: str, user: str, stream: bool) -> dict:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.temperature,   # low for reproducibility
            "stream": stream,
        }
        if self.max_tokens:
            payload["max_tokens"] = self.max_tokens
        if self.extra_body:
            payload.update(self.extra_body)
        return payload

    def generation_config(self) -> dict:
        """Actual client generation fields after overrides, not server defaults.

        Excludes credentials, messages and arbitrary extra-body data. Runtime
        defaults and model weights must be recorded separately by evaluations.
        """
        payload = self._payload("", "", stream=False)
        keys = ("model", "temperature", "top_p", "seed", "max_tokens",
                "frequency_penalty", "presence_penalty", "reasoning_effort")
        return {key: copy.deepcopy(payload[key]) for key in keys if key in payload}

    def complete(self, system: str, user: str) -> str:
        # Drop the previous call before this one can fail or omit usage.
        self.last_usage = None
        url = f"{self.base_url}/chat/completions"
        data = json.dumps(self._payload(system, user, stream=False)).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        last_exc: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            try:
                with self._open(req) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                choice = body["choices"][0]
                _check_finish_reason(choice)
                content = choice["message"]["content"]
                if not isinstance(content, str):
                    raise TypeError("completion content must be text")
                self.last_usage = _completion_usage(body)
                return content
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code < 500:          # client error: retrying won't help
                    raise RuntimeError(
                        f"LLM request to {url} failed: {exc}. Is the server "
                        f"running and is model '{self.model}' available?") from exc
                # 5xx is transient (e.g. GPU/slot contention) -> fall through to retry
            except (urllib.error.URLError, OSError) as exc:   # timeout, conn reset
                last_exc = exc
            except (KeyError, IndexError, TypeError) as exc:
                raise RuntimeError(f"unexpected LLM response shape: {body!r}") from exc
            if attempt < self.retries:
                time.sleep(self.retry_backoff * (2 ** attempt))

        raise RuntimeError(
            f"LLM request to {url} failed after {self.retries + 1} attempts: "
            f"{last_exc}. Is the server (e.g. Ollama) running and is model "
            f"'{self.model}' available?") from last_exc

    def stream(self, system: str, user: str) -> Iterator[str]:
        """Yield content deltas as the model generates them (stream:true).

        Each yielded piece corresponds to tokens the model actually produced —
        the honest 'it's working right now' signal for a progress UI.
        """
        url = f"{self.base_url}/chat/completions"
        payload = self._payload(system, user, stream=True)
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     headers=headers, method="POST")
        try:
            resp = self._open(req)
        except (urllib.error.URLError, OSError) as exc:
            raise RuntimeError(
                f"LLM stream to {url} failed: {exc}. Is the server (e.g. Ollama) "
                f"running and is model '{self.model}' available?") from exc
        try:
            finished = False
            for raw in resp:                       # iterate the chunked response by line
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                if line.startswith("data:"):       # SSE framing used by OpenAI/Ollama
                    line = line[len("data:"):].strip()
                if line == "[DONE]":
                    finished = True
                    break
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                _check_finish_reason(choices[0])
                if choices[0].get("finish_reason") == "stop":
                    finished = True
                delta = (choices[0].get("delta") or {}).get("content")
                if delta:
                    yield delta
            if not finished:
                raise RuntimeError("LLM stream ended without a completion marker; extraction is incomplete.")
        finally:
            resp.close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LocalModelError(ValueError):
    """The configured model endpoint is not a local HTTP server."""


class LoopbackProvider(OpenAICompatProvider):
    """A local-only completion provider for the automotive runbook.

    Never send prompts through an environment proxy or follow a redirect.
    """

    def __init__(self):
        super().__init__()
        try:
            url = urllib.parse.urlsplit(self.base_url)
            if (url.scheme not in {"http", "https"} or url.username is not None
                    or url.hostname not in {"localhost", "127.0.0.1", "::1"}
                    or url.query or url.fragment or url.port == 0):
                raise ValueError
        except ValueError as exc:
            raise LocalModelError("GRAP_LLM_BASE_URL must use a loopback HTTP endpoint") from exc
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _open(self, request):
        return self._opener.open(request, timeout=self.timeout)


def list_models(base_url: Optional[str] = None, api_key: Optional[str] = None,
                timeout: float = 5.0) -> List[str]:
    """List model ids from an OpenAI-compatible `/models` endpoint (e.g. Ollama)."""
    base = (base_url or os.environ.get("GRAP_LLM_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")
    key = api_key or os.environ.get("GRAP_LLM_API_KEY")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    req = urllib.request.Request(f"{base}/models", headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return [m["id"] for m in body.get("data", [])
            if isinstance(m, dict) and isinstance(m.get("id"), str)]


def get_provider(model: Optional[str] = None) -> LLMProvider:
    """Return the configured provider.

    `GRAP_LLM_STUB=1` forces the offline stub; otherwise an OpenAI-compatible
    HTTP provider pointed at GRAP_LLM_BASE_URL (default local Ollama). An
    explicit `model` overrides GRAP_LLM_MODEL (lets the UI pick a model).
    """
    if os.environ.get("GRAP_LLM_STUB"):
        return StubProvider(default='{"outcomes":[],"relations":[]}')
    return OpenAICompatProvider(model=model or None)
