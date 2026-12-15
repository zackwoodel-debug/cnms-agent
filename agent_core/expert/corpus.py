"""Read side of the document index: metadata filters, then hybrid search. Opens SQLite read-only."""
import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path

import numpy as np

from .. import config

APP_ID = 0x434E4D53          # "CNMS": marks a file as our index
OWN_CODE = "modalfit"        # sources with this software_package describe our program, not the technique
MAX_HITS = 3                 # with more, qwen2.5:3b drifts to side topics; raise it for a larger model
MAX_PROMPT_CHARS = 6000
MIN_COVERAGE = 0.35          # share of the question's (rarity-weighted) words a chunk must contain

STOP = set("""a about after all also am an and any are as at be been before but by can could did do does doing
for from get give had has have he her his how i if in into is it its just me more most my near need no not of on
one only or other our out over please prove relate same say says she should show so some take tell than that the their them then
there these they this those to too under up us use used using version want was we were what when where which
while who why will with would you your""".split())


def norm(s):
    return re.sub(r"[\W_]", "", str(s).lower())


def file_revision(path):
    return "sha256 " + hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]


def embed_input(model, kind, text):
    """nomic-embed-text is trained with task prefixes; other models are not."""
    return f"search_{kind}: {text}" if "nomic" in model else text


def terms(question):
    """{term: weight}. Codes, API names and "quoted strings" count double; bare numbers are skipped."""
    out = {}
    for quoted in re.findall(r'"([^"]{3,120})"', question):
        out[quoted.lower()] = 2.0
    for t in re.findall(r"[^\W_][\w.\-/]*\w|[^\W_]", question):
        if re.fullmatch(r"[\d.,/\-]+", t) or t.lower() in STOP:
            continue
        exact = re.search(r"\d|[._]|[a-z][A-Z]", t)
        out[t.lower()] = 2.0 if exact else 1.0
    return out


class Corpus:
    def __init__(self, path=None):
        path = Path(path or config.expert_index())
        if not path.is_file():
            raise FileNotFoundError(
                f"No document index at {path}. Build one with: python -m agent_core.expert index FOLDER")
        self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        if self.db.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
            raise ValueError(f"{path} is not an Expert index.")
        # one snapshot for the metadata filter and the text, so a re-index in between cannot mix them
        self.db.execute("BEGIN")
        rows = self.db.execute("SELECT meta, root FROM sources ORDER BY id").fetchall()
        self.sources = [json.loads(m) for m, _ in rows]
        self.paths = {s["id"]: Path(root) / s["file"] for s, (_, root) in zip(self.sources, rows)}

    def close(self):
        self.db.close()

    def changed(self, source_id):
        """The name of a hashed file that is no longer the one that was indexed, or None."""
        s = next(s for s in self.sources if s["id"] == source_id)
        try:
            same = not s["revision"].startswith("sha256 ") or file_revision(self.paths[source_id]) == s["revision"]
        except OSError:
            same = False
        return None if same else s["file"]

    def _match(self, phrase, source_ids):
        marks = ",".join("?" * len(source_ids))
        return {r for r, in self.db.execute(
            f"SELECT c.rowid FROM chunks_fts f JOIN chunks c ON c.rowid = f.rowid "
            f"WHERE chunks_fts MATCH ? AND c.source_id IN ({marks})",
            ['"' + phrase.replace('"', " ") + '"', *source_ids])}

    def search(self, question, source_ids, vector, must=(), words=None):
        """(hits, info). Only chunks of source_ids are ever considered.

        vector: the question's embedding, or None for lexical only. must: phrases
        every hit has to contain. words: text for the word search, default question."""
        info = {"mode": "lexical", "warnings": []}
        if not source_ids:
            return [], info
        marks = ",".join("?" * len(source_ids))
        total = self.db.execute(f"SELECT count(*) FROM chunks WHERE source_id IN ({marks})", source_ids).fetchone()[0]

        score, possible = {}, 0.0
        for term, weight in (terms(words or "") or terms(question)).items():
            rows = self._match(term, source_ids)
            w = weight * math.log(1 + total / max(len(rows), 0.5))
            possible += w
            for r in rows:
                score[r] = score.get(r, 0.0) + w
        lexical = [r for r, s in sorted(score.items(), key=lambda x: (-x[1], x[0])) if s >= MIN_COVERAGE * possible]

        semantic = self._semantic(vector, source_ids, marks, total, info)
        fused = {}
        for ranking in (lexical, semantic):
            for rank, r in enumerate(ranking):
                fused[r] = fused.get(r, 0.0) + 1 / (60 + rank)
        for phrase in must:
            keep = self._match(phrase, source_ids)
            fused = {r: s for r, s in fused.items() if r in keep}

        by_id = {s["id"]: s for s in self.sources}
        hits, seen, size = [], set(), 0
        for r in sorted(fused, key=lambda r: (-fused[r], r)):
            cid, sid, locator, text = self.db.execute(
                "SELECT id, source_id, locator, text FROM chunks WHERE rowid = ?", (r,)).fetchone()
            if norm(text) in seen or size + len(text) > MAX_PROMPT_CHARS or text.count("......") >= 3:     # contents pages
                continue
            seen.add(norm(text))
            size += len(text)
            hits.append({**{k: v for k, v in by_id[sid].items() if k not in ("id", "file")},
                         "id": cid, "source_id": sid, "locator": locator, "text": text})
            if len(hits) == MAX_HITS:
                break
        return hits, info

    def _semantic(self, vector, source_ids, marks, total, info):
        if vector is None:
            return []
        cfg = config.CFG["expert"]
        rows = self.db.execute(
            f"SELECT c.rowid, e.vec FROM chunks c JOIN embeddings e ON e.sha = c.embed_sha AND e.model = ? "
            f"WHERE c.source_id IN ({marks})", [cfg["embed_model"], *source_ids]).fetchall()
        if len(rows) < total:
            info["warnings"].append(f"Some excerpts have no {cfg['embed_model']} embedding and are found by exact words only; "
                                    "re-run the index command.")
        if not rows:
            return []
        q = np.asarray(vector, dtype=np.float32)
        # shortcut: brute-force cosine over every eligible chunk, switch to a vector index past ~200k chunks
        mat = np.stack([np.frombuffer(v, dtype=np.float32) for _, v in rows])
        sims = mat @ q / (np.linalg.norm(mat, axis=1) * np.linalg.norm(q) + 1e-12)
        info["mode"] = "lexical+semantic"
        return [rows[i][0] for i in np.argsort(-sims, kind="stable")[:50] if sims[i] >= float(cfg["min_similarity"])]
