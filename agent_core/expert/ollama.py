"""Minimal client for Ollama on this machine only (native API, no streaming)."""
import ipaddress
import json
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .. import config


class OllamaError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                 # the 3xx then surfaces as HTTPError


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
        self.base = loopback_base(config.CFG["llm"]["base_url"] if base_url is None else base_url)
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
            "options": {"temperature": 0, "seed": 0, "num_gpu": 0, "num_ctx": 8192, "num_predict": 900}})
        return (r.get("message") or {}).get("content") or ""

    def embed(self, model, texts):
        self._check_local(model)
        out = []
        for i in range(0, len(texts), 16):
            batch = texts[i:i + 16]
            vecs = self._post("/api/embed", {"model": model, "input": batch,
                                             "options": {"num_gpu": 0}}).get("embeddings") or []
            if len(vecs) != len(batch):
                raise OllamaError(f"{model} returned {len(vecs)} embeddings for {len(batch)} texts.")
            out += vecs
        return out
