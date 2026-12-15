"""Write side of the document index: manifest -> text -> chunks -> embeddings.

Only the operator's `python -m agent_core.expert index` uses this module."""
import ast
import datetime
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import textwrap
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import yaml

from .. import config
from .corpus import APP_ID, OWN_CODE, embed_input, file_revision, norm
from .ollama import Ollama, OllamaError

CHUNK, OVERLAP = 1200, 150
PIPELINE = "1"               # bump when extraction or chunking changes: forces a re-read
CODE = {".py", ".js", ".json"}
SUFFIXES = {".pdf", ".md", ".txt", ".html", ".htm"} | CODE
TECHNIQUES = {"XRR", "NR", "QCM", "SE", "SPR", "general"}
REQUIRED = ("id", "file", "title", "source_type", "collection", "technique", "revision")
OPTIONAL = ("manufacturer", "instrument_model", "software_package", "software_version", "url",
            "accessed", "scope", "review_status", "parts")     # parts: the functions, headings or paragraphs to index

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, root TEXT, fingerprint TEXT, meta TEXT);
CREATE TABLE IF NOT EXISTS chunks(n INTEGER PRIMARY KEY, id TEXT UNIQUE, source_id TEXT, locator TEXT, text TEXT, embed_sha TEXT);
CREATE INDEX IF NOT EXISTS chunks_source ON chunks(source_id);
CREATE TABLE IF NOT EXISTS embeddings(sha TEXT, model TEXT, vec BLOB, PRIMARY KEY(sha, model));
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(body, tokenize='porter unicode61');
"""


class Unreadable(Exception):
    pass


# ── manifest ─────────────────────────────────────────────────────────────────
def load_manifest(path, folder):
    """Validated source list; raises ValueError naming every problem."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    entries = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError(f"{path}: needs a top-level 'sources:' list")
    out, problems, ids = [], [], set()
    for i, e in enumerate(entries):
        e = {k: v for k, v in e.items() if v not in (None, "")} if isinstance(e, dict) else {}
        name = e.get("id") or f"entry {i + 1}"
        own = norm(e.get("software_package", "")) == OWN_CODE       # no version of its own: the file's hash is recorded instead
        bad = [f"missing {k}" for k in REQUIRED if not e.get(k) and not (own and k == "revision")]
        bad += [f"unknown field {k}" for k in e if k not in REQUIRED + OPTIONAL]
        for k in ("revision", "accessed"):
            if isinstance(e.get(k), datetime.date):
                e[k] = e[k].isoformat()
        for k in ("technique", "instrument_model", "parts"):
            if k in e:
                e[k] = e[k] if isinstance(e[k], list) else [e[k]]
        for k, v in e.items():
            if not all(isinstance(x, str) for x in (v if isinstance(v, list) else [v])):
                bad.append(f"{k} must be quoted text (YAML turns an unquoted 6.50 into 6.5)")
        if not bad:
            if not re.fullmatch(r"[\w.\-]{1,80}", e["id"]):
                bad.append("id may only use letters, digits, '.', '_' and '-'")
            if e["id"] in ids:
                bad.append("duplicate id")
            if e["collection"] not in ("literature", "physics_software"):
                bad.append("collection must be literature or physics_software")
            if not set(e["technique"]) <= TECHNIQUES:
                bad.append(f"technique must be from {sorted(TECHNIQUES)}")
            if e.get("software_version") and not e.get("software_package"):
                bad.append("software_version needs software_package")
            target = (folder / e["file"]).resolve()
            if not target.is_relative_to(folder):
                bad.append("file must stay inside the indexed folder")
            elif target.suffix.lower() not in SUFFIXES:
                bad.append(f"file type must be one of {sorted(SUFFIXES)}")
            elif target.suffix.lower() in (".py", ".js") and not e.get("parts"):
                bad.append("a code file needs parts: the functions to index")
        ids.add(e.get("id"))
        problems += [f"{name}: {b}" for b in bad]
        out.append(e)
    if problems:
        raise ValueError(f"{path}:\n  " + "\n  ".join(problems))
    return out


# ── text extraction: each returns ([(locator, text)], [warnings]) ────────────
def _pdf(path):
    exe = shutil.which("pdftotext")
    if not exe:
        raise Unreadable("pdftotext not found; install Poppler (macOS: brew install poppler, "
                         "Debian/Ubuntu: apt install poppler-utils)")
    try:
        r = subprocess.run([exe, "-enc", "UTF-8", str(path), "-"], capture_output=True, timeout=600)
    except subprocess.TimeoutExpired:
        raise Unreadable("pdftotext timed out after 10 minutes") from None
    if r.returncode:
        raise Unreadable("damaged or password-protected PDF: " + r.stderr.decode(errors="replace").strip()[:200])
    pages = r.stdout.decode("utf-8", errors="replace").split("\f")[:-1]
    empty = [i for i, t in enumerate(pages, 1) if len(re.sub(r"\s", "", t)) < 20]
    if len(empty) == len(pages):
        raise Unreadable("no text layer: scanned or image-only PDF (OCR it first)")
    warn = [f"no text on PDF pages {', '.join(map(str, empty))} (blank, scanned or figure-only); not searchable"] if empty else []
    return [(f"PDF page {i} (printed page number not available)", t)
            for i, t in enumerate(pages, 1) if i not in empty], warn


def _decode(path):
    raw = path.read_bytes()
    for enc in (["utf-16"] if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ["utf-8-sig", "cp1252"]):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if "\x00" in text:
            break
        return text, ([f"not UTF-8, read as Windows-1252: check symbols such as Å and θ"] if enc == "cp1252" else [])
    raise Unreadable("not a text file")


def _sections(items):
    """items: (level or 0, text). Joins text under its heading path."""
    path, buf, out = [], [], []

    def flush():
        if "".join(buf).strip():
            out.append(("section: " + (" > ".join(h for _, h in path) or "(before first heading)"), "\n".join(buf)))
        buf.clear()
    for level, text in items:
        if level:
            flush()
            path[:] = [p for p in path if p[0] < level] + [(level, text)]
        else:
            buf.append(text)
    flush()
    return out


def _text(path):
    text, warn = _decode(path)
    lines, items, fenced = text.splitlines(), [], False
    for line in lines:
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        atx = None if fenced else re.match(r"(#{1,6})\s+(\S.*)", line)
        if atx:
            items.append((len(atx[1]), atx[2].rstrip().rstrip("#").rstrip() or atx[2]))
        elif not fenced and re.fullmatch(r"={3,}|-{3,}", line.strip()) and items and not items[-1][0] and items[-1][1].strip():
            items[-1] = (1 if line.strip()[0] == "=" else 2, items[-1][1].strip())     # underlined heading
        else:
            items.append((0, line))
    return _sections(items), warn


class _Html(HTMLParser):
    SKIP = {"script", "style", "nav", "head", "template", "noscript"}
    BLOCK = {"p", "div", "li", "tr", "br", "pre", "section", "article", "table", "dt", "dd", "ul", "ol"}

    def __init__(self):
        super().__init__()
        self.items, self.cur, self.skip, self.level = [], "", 0, 0

    def flush(self):
        text = self.cur.strip()
        if text:
            self.items.append((self.level, re.sub(r"\s+", " ", text) if self.level else text))
        self.cur = ""

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif re.fullmatch("h[1-6]", tag):
            self.flush()
            self.level = int(tag[1])
        elif tag in self.BLOCK:
            self.flush() if not self.level else None
        elif tag in ("td", "th"):
            self.cur += " "

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif re.fullmatch("h[1-6]", tag):
            self.flush()
            self.level = 0
        elif tag in self.BLOCK and not self.level:
            self.flush()

    def handle_data(self, data):
        if not self.skip:
            self.cur += data


def _html(path):
    text, warn = _decode(path)
    p = _Html()
    p.feed(text)
    p.close()
    p.flush()
    return _sections(p.items), warn


def _spans(kind, text):
    """{name: (first line, last line)} of the functions and classes in code, or of the headings and bold titles in Markdown."""
    lines, found = text.splitlines(), {}
    if kind == ".py":
        def walk(nodes, prefix=""):
            for n in nodes:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    found[prefix + n.name] = (min([n.lineno, *(d.lineno for d in n.decorator_list)]), n.end_lineno)
                    if isinstance(n, ast.ClassDef):
                        walk(n.body, prefix + n.name + ".")
        walk(ast.parse(text).body)
    elif kind == ".js":
        for i, line in enumerate(lines, 1):
            m = re.match(r"(?:async )?function (\w+)\(", line)
            if m:
                found[m[1]] = (i, next((j for j in range(i, len(lines) + 1) if lines[j - 1].startswith("}")), len(lines)))
    else:
        starts = [(i, m[1] or m[2]) for i, line in enumerate(lines, 1) if (m := re.match(r"#{1,6}\s+(\S.*?)\s*$|\*\*(.+)\*\*\s*$", line))]
        for (i, name), (after, _) in zip(starts, starts[1:] + [(len(lines) + 1, "")]):      # never runs into the next title
            found[name] = (i, after - 1)
    return found


def _numbered(path, names):
    """Lines kept as they are, in pieces of at most CHUNK characters, each located by name and line numbers."""
    text, warn = _decode(path)
    lines = text.splitlines()
    try:
        spans = _spans(path.suffix.lower(), text) if names else {"": (1, len(lines))}
    except SyntaxError as exc:
        raise Unreadable(f"not valid Python: {exc}") from None
    missing = [n for n in names or [""] if n not in spans]
    if missing:
        raise Unreadable(f"no part named {', '.join(missing)}")
    out = []
    for name in names or [""]:
        first, last = spans[name]
        while last > first and not lines[last - 1].strip():
            last -= 1
        while first <= last:
            end, size = first, len(lines[first - 1])
            while end < last and size + 1 + len(lines[end]) <= CHUNK:
                size += 1 + len(lines[end])
                end += 1
            piece = textwrap.dedent("\n".join(lines[first - 1:end])).strip("\n")
            piece = re.sub(r"\\u((?!d[89a-f])(?!00[0-9])[0-9a-f]{4})", lambda m: chr(int(m[1], 16)), piece, flags=re.I)      # labels such as \\u03c3
            if piece.strip():
                out.append((f"{name + ', ' if name else ''}lines {first}-{end}", piece))
            first = end + 1
    return out, warn


def by_line(path, names):
    return path.suffix.lower() in CODE or bool(names and path.suffix.lower() == ".md")


def extract(path, names=None):
    """names: only these functions, headings or paragraphs. A name the file does not have is an error."""
    kind = path.suffix.lower()
    parts, warn = _numbered(path, names) if by_line(path, names) else _pdf(path) if kind == ".pdf" \
        else _html(path) if kind.startswith(".htm") else _text(path)
    if names and not by_line(path, names):
        missing = [n for n in names if not any(n in where for where, _ in parts)]
        if missing:
            raise Unreadable(f"no part named {', '.join(missing)}")
        parts = [p for p in parts if any(n in p[0] for n in names)]
    if not parts:
        raise Unreadable("no text found")
    return parts, warn


def split(text):
    """Pieces of at most CHUNK characters, cut at a paragraph, line or word, with a short overlap."""
    text = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()
    out = []
    while len(text) > CHUNK:
        cut = next((i for i in (text.rfind(sep, CHUNK // 2, CHUNK) for sep in ("\n\n", "\n", " ")) if i > 0), CHUNK)
        out.append(text[:cut].strip())
        back = text.find(" ", cut - OVERLAP, cut)
        text = text[back if back > 0 else cut:].strip()
    return out + [text]


# ── index ────────────────────────────────────────────────────────────────────
def _open(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size:         # look read-only first: even opening another app's file can change it
        try:
            probe = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
            ours = probe.execute("PRAGMA application_id").fetchone()[0] == APP_ID
            probe.close()
        except sqlite3.DatabaseError:
            ours = False
        if not ours:
            raise ValueError(f"{path} is not an Expert index; refusing to write to it")
    db = sqlite3.connect(path, timeout=30)
    db.execute(f"PRAGMA application_id = {APP_ID}")
    db.executescript(SCHEMA)
    return db


def _drop(db, sid):
    db.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT rowid FROM chunks WHERE source_id = ?)", (sid,))
    db.execute("DELETE FROM chunks WHERE source_id = ?", (sid,))
    db.execute("DELETE FROM sources WHERE id = ?", (sid,))


def _sha(*parts):
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def index_folder(folder, manifest=None, index=None, client=None, rebuild=False, log=lambda m: None):
    """Bring the index in line with the folder's manifest and return a report."""
    folder = Path(folder).expanduser().resolve()
    manifest = Path(manifest).expanduser().resolve() if manifest else folder / "manifest.yaml"
    if not manifest.is_file():
        raise ValueError(f"No manifest at {manifest}. Copy examples/expert_manifest.template.yaml there and edit it.")
    entries = load_manifest(manifest, folder)
    model = config.CFG["expert"]["embed_model"]
    report = {"indexed": [], "unchanged": [], "removed": [], "failed": [], "warnings": []}
    listed = {(folder / e["file"]).resolve() for e in entries} | {manifest}
    report["unlisted"] = sorted(
        str(p.relative_to(folder)) for p in folder.rglob("*")
        if p.is_file() and p.resolve() not in listed and not any(x.startswith(".") for x in p.relative_to(folder).parts)
    ) if manifest.parent == folder else []           # a list kept elsewhere picks a few files out of a bigger folder

    db = _open(Path(index or config.expert_index()).expanduser())
    try:
        known = {i: (r, f) for i, r, f in db.execute("SELECT id, root, fingerprint FROM sources")}
        clash = [e["id"] for e in entries if known.get(e["id"], (str(folder),))[0] != str(folder)]
        if clash:
            raise ValueError(f"ids already used by another indexed folder: {', '.join(clash)}. "
                             f"Rename them, or if you moved the folder, delete {index or config.expert_index()} and index again.")
        wanted = {e["id"] for e in entries}
        for sid, (root, _) in known.items():
            if root == str(folder) and (rebuild or sid not in wanted):
                with db:
                    _drop(db, sid)
                if sid not in wanted:
                    report["removed"].append(sid)
        if rebuild:
            known = {}
            _gc(db)
        for e in entries:
            _one(db, e, folder, known, report, log)
        _gc(db)
        report["embeddings"] = _embed(db, model, client, log)
        report["chunks"] = db.execute("SELECT count(*) FROM chunks").fetchone()[0]
    finally:
        db.close()
    return report


def _one(db, e, folder, known, report, log):
    sid, path = e["id"], folder / e["file"]
    try:
        fp = _sha(PIPELINE, hashlib.sha256(path.read_bytes()).hexdigest(), json.dumps(e, sort_keys=True))
        if known.get(sid, (None, None))[1] == fp:
            report["unchanged"].append(sid)
            return
        log(f"reading {e['file']}")
        parts, warn = extract(path, e.get("parts"))
        e = {"revision": file_revision(path), **e}
    except (Unreadable, OSError) as exc:
        with db:
            _drop(db, sid)           # never keep answering from text the file no longer has
        report["failed"].append({"id": sid, "file": e["file"], "reason": str(exc)})
        return
    with db:
        _drop(db, sid)
        db.execute("INSERT INTO sources VALUES(?, ?, ?, ?)", (sid, str(folder), fp, json.dumps(e, ensure_ascii=False)))
        for locator, text in parts:
            lines = by_line(path, e.get("parts"))
            locator = f"{e['file']}, {locator}" if lines else locator
            for piece in [text] if lines else split(text):
                cid = f"{sid}:{_sha(locator, piece)[:10]}"
                body = f"{locator}\n{piece}"
                cur = db.execute("INSERT OR IGNORE INTO chunks VALUES(NULL, ?, ?, ?, ?, ?)", (cid, sid, locator, piece, _sha(body)))
                if cur.rowcount:
                    db.execute("INSERT INTO chunks_fts(rowid, body) VALUES(?, ?)", (cur.lastrowid, f"{e['title']}\n{body}"))
    report["indexed"].append(sid)
    report["warnings"] += [f"{sid}: {w}" for w in warn]


def _gc(db):
    with db:
        db.execute("DELETE FROM embeddings WHERE sha NOT IN (SELECT embed_sha FROM chunks)")


def _embed(db, model, client, log):
    """Embed chunks that have no vector for this model yet (keyed by content, so unchanged text is free)."""
    todo = db.execute("SELECT DISTINCT c.embed_sha, c.locator || char(10) || c.text FROM chunks c WHERE NOT EXISTS "
                      "(SELECT 1 FROM embeddings e WHERE e.sha = c.embed_sha AND e.model = ?)", (model,)).fetchall()
    out = {"model": model, "added": 0, "missing": len(todo), "error": None}
    try:
        client = client or (Ollama() if todo else None)
        for i in range(0, len(todo), 64):
            batch = todo[i:i + 64]
            vecs = client.embed(model, [embed_input(model, "document", t) for _, t in batch])
            with db:
                db.executemany("INSERT OR REPLACE INTO embeddings VALUES(?, ?, ?)",
                               [(s, model, np.asarray(v, dtype=np.float32).tobytes()) for (s, _), v in zip(batch, vecs)])
            out["added"] += len(batch)
            out["missing"] -= len(batch)
            log(f"embedded {out['added']}/{len(todo)} excerpts")
    except OllamaError as exc:
        out["error"] = str(exc)
    return out
