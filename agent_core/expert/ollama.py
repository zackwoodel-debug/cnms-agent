"""Minimal client for Ollama on this machine only (native API, no streaming)."""
import ipaddress
import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .. import config


class OllamaError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                 # the 3xx then surfaces as HTTPError


def _cpu():
    """CPU only, as on the ORNL server, unless CNMS_EXPERT_GPU=1 (set on a machine with a GPU for ~3x faster answers)."""
    return {} if os.environ.get("CNMS_EXPERT_GPU") == "1" else {"num_gpu": 0}


def loopback_base(url):
    """Normalized http://<loopback ip>:<port>, or OllamaError."""
    try:
        u = urlsplit(url or "")
        host, port = u.hostname or "", u.port or 11434
        # never ask DNS or /etc/hosts what "localhost" means
        ip = ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)
    except ValueError:
        ip = None
    if ip is None or not ip.is_loopback or u.scheme != "http" or "@" in u.netloc:
        raise OllamaError(f"Expert mode only talks to Ollama on this computer; llm.base_url is {url!r}. "
                          "Use http://localhost:11434/v1.")
    return f"http://{f'[{ip}]' if ip.version == 6 else ip}:{port}"


class Ollama:
    def __init__(self, base_url=None):
        self.base = loopback_base((config.CFG["expert"].get("ollama_url") or config.CFG["llm"]["base_url"])
                                  if base_url is None else base_url)
        # no proxies: an http_proxy variable would carry prompts off this machine
        self._open = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect).open
        self._local = set()

    def _post(self, path, body):
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with self._open(req, timeout=600) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise OllamaError(f"Model {body['model']} is not installed: run `ollama pull {body['model']}`.") from None
            detail = e.read(500).decode(errors="replace")
            raise OllamaError(f"Ollama answered HTTP {e.code} for {path}: {detail}") from None
        except (OSError, ValueError) as e:
            raise OllamaError(f"Cannot use Ollama at {self.base} ({e}). Start it with `ollama serve`.") from None

    def _check_local(self, model):
        """A local Ollama can forward 'cloud' models to ollama.com; refuse them before sending text."""
        if model in self._local:
            return
        if model.lower().endswith("cloud"):
            raise OllamaError(f"{model} is an Ollama cloud model; Expert mode is local only.")
        info = self._post("/api/show", {"model": model})
        if info.get("remote_host") or info.get("remote_model"):
            raise OllamaError(f"{model} runs in the Ollama cloud ({info.get('remote_host')}); Expert mode is local only.")
        self._local.add(model)

    def chat_json(self, model, system, payload, schema):
        """One completion constrained to a JSON schema; returns the raw text."""
        self._check_local(model)
        r = self._post("/api/chat", {
            "model": model, "stream": False, "format": schema,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            # 4000: reasoning models (gpt-oss) think before the JSON and the thinking counts against this limit
            "options": {"temperature": 0, "seed": 0, **_cpu(), "num_ctx": 8192, "num_predict": 4000}})
        if r.get("done_reason") == "length":
            raise OllamaError(f"{model} ran out of tokens before finishing its answer.")
        return (r.get("message") or {}).get("content") or ""

    def embed(self, model, texts):
        self._check_local(model)
        out = []
        for i in range(0, len(texts), 16):
            batch = texts[i:i + 16]
            vecs = self._post("/api/embed", {"model": model, "input": batch,
                                             "options": _cpu()}).get("embeddings") or []
            if len(vecs) != len(batch):
                raise OllamaError(f"{model} returned {len(vecs)} embeddings for {len(batch)} texts.")
            out += vecs
        return out


class Remote(Ollama):
    """Answers from an approved server with an OpenAI-compatible API (e.g. CNMS vLLM); embeddings stay on local Ollama.
    Opt-in: only used when expert.chat_base_url is set. The API key comes from CNMS_VLLM_API_KEY and is never logged."""

    def __init__(self, url, model):
        super().__init__()
        u = urlsplit(url)
        trusted = {"localhost", "127.0.0.1", "::1"} | {h.strip() for h in os.environ.get("CNMS_TRUSTED_HTTP_HOSTS", "").split(",") if h.strip()}
        tunnel = u.scheme == "http" and u.hostname in trusted   # ssh -L encrypts loopback; named hosts: ORNL-internal on the VM
        if not (u.scheme == "https" or tunnel) or not u.hostname or "@" in u.netloc:
            raise OllamaError(f"expert.chat_base_url must be an https:// address of an approved server, "
                              f"or http://localhost:<port> through an SSH tunnel, "
                              f"or a host listed in CNMS_TRUSTED_HTTP_HOSTS, not {url!r}.")
        self.url, self.model = url.rstrip("/"), model
        self._remote_open = urllib.request.build_opener(_NoRedirect).open    # proxies allowed: ORNL may need one

    def chat_json(self, model, system, payload, schema):
        body = {"model": self.model, "temperature": 0, "seed": 0,                      # reasoning models think first: leave room
                "max_tokens": int(config.CFG["expert"].get("max_tokens") or 4000),
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}}
        headers = {"Content-Type": "application/json"}
        if os.environ.get("CNMS_VLLM_API_KEY"):
            headers["Authorization"] = "Bearer " + os.environ["CNMS_VLLM_API_KEY"]
        req = urllib.request.Request(self.url + "/chat/completions", json.dumps(body).encode(), headers)
        host = urlsplit(self.url).hostname
        try:
            with self._remote_open(req, timeout=600) as r:
                choice = json.loads(r.read())["choices"][0]
        except urllib.error.HTTPError as e:
            raise OllamaError(f"{host} answered HTTP {e.code}: {e.read(300).decode(errors='replace')}") from None
        except (OSError, ValueError, KeyError, IndexError) as e:
            raise OllamaError(f"Cannot use the server at {host} ({e}).") from None
        if choice.get("finish_reason") == "length":
            raise OllamaError(f"{self.model} ran out of tokens before finishing its answer.")
        return choice["message"]["content"]


def client():
    """The approved server when expert.chat_base_url is set, otherwise Ollama on this computer."""
    url = config.CFG["expert"].get("chat_base_url")
    return Remote(url, config.CFG["expert"].get("chat_model") or "") if url else Ollama()
