"""Expert mode from the terminal.

    python -m agent_core.expert index FOLDER [--manifest FILE] [--index FILE] [--rebuild]
    python -m agent_core.expert ask "QUESTION" [--index FILE] [--input KEY=VALUE ...] [--json]
    python -m agent_core.expert sources [--index FILE]
"""
import argparse
import json
import re
import sqlite3
import sys

from . import web, workflow
from .checks import clean
from .corpus import Corpus


ORIGIN = {"literature": "Technique reference", "implementation": "ModalFit implementation", "checker": "Checker reference",
          "check": "Built-in check"}           # the same labels as view.js


def say(text, **kw):
    """Print without control characters: titles and excerpts come from documents, and could drive the terminal."""
    print(re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", str(text)), **kw)


def index(a):
    from . import ingest
    r = ingest.index_folder(a.folder, a.manifest, a.index, rebuild=a.rebuild, log=lambda m: say("  " + m, flush=True))
    for key in ("indexed", "unchanged", "removed"):
        say(f"{key}: {len(r[key])}" + (f"  ({', '.join(r[key])})" if r[key] else ""))
    for f in r["failed"]:
        say(f"FAILED {f['file']}: {f['reason']}")
    for w in r["warnings"]:
        say(f"WARNING {w}")
    for u in r["unlisted"]:
        say(f"NOT INDEXED {u}: not in the manifest")
    e = r["embeddings"]
    say(f"index holds {r['chunks']} excerpts; {e['added']} newly embedded with {e['model']}")
    if e["missing"]:
        say(f"WARNING {e['missing']} excerpts have no embedding, so they are found by exact words only: {e['error']}")
    return 1 if r["failed"] else 0


def show(r):
    say(f"\n[{r['state'].upper()}] {r['notice']}".rstrip())
    for s in r["answer"]:
        marks = "".join(f"[{n}]" for n in s["citations"])
        say(f"- {s['text']} {marks} ({ORIGIN[s['origin']]})")
        if s["warning"]:
            say(f"    WARNING {s['warning']}")
    for w in r["withheld"]:
        say(f"- WITHHELD, not established: {w['text']}\n    {w['reason']}")
    if r["citations"]:
        say("\nSources")
    for c in r["citations"]:
        about = [*c.get("instrument_model", []), f"{c.get('software_package', '')} {c.get('software_version', '')}".strip(),
                 c.get("review_status")]
        say(f"[{c['n']}] {c['title']}, revision {c['revision']}, {c['locator']}" + "".join(f", {x}" for x in about if x))
        say("      " + " ".join(c["text"].split())[:300])
    if r["background"]:
        say("\nRelated excerpts (background, not an answer)")
    for c in r["background"]:
        say(f"  - {c['title']}, revision {c['revision']}, {c['locator']}")
    k = r["checker"]
    say(f"\nChecker: {k['status'] or ('no findings' if k['invoked'] else 'not needed for this question')}")
    for f in k["findings"]:
        say(f"- {f['check']}: {f['status']} ({f['method']})")
        for x in f["reasons"]:
            say(f"    {x}")
        for label in ("verified_in_checkout", "indexed_docs", "unknown"):
            for x in f["values"].get(label, []):
                say(f"    {label.replace('_', ' ')}: {x}")
        for n in f.get("citations", []):
            say(f"    source [{n}]")
        if f.get("review"):
            say(f"    {f['review']}")
        for x in f["sources"]:
            say(f"    source: {x}")
        say(f"    does not establish: {f['does_not_establish']}")
    say(f"\nSearch: {r['retrieval']['mode']}. Model: {r['model']}")
    for w in r["retrieval"]["warnings"]:
        say(f"WARNING {w}")


def ask(a):
    if any("=" not in x for x in a.input):
        raise ValueError("--input needs KEY=VALUE")
    request = {k: v for k in workflow.REQUEST_KEYS if (v := getattr(a, k))}
    args = web.parse({"question": a.question, "model": a.model, "request": request,
                      "inputs": dict(x.split("=", 1) for x in a.input)})
    for ev in workflow.run(**args, index=a.index):
        if ev["type"] == "stage":
            say(f"... {ev['message']}", file=sys.stderr, flush=True)
        elif ev["type"] == "error":
            say(ev["message"], file=sys.stderr)
            return 1
        else:
            say(json.dumps(ev["result"], indent=1, ensure_ascii=False)) if a.json else show(ev["result"])
    return 0


def score(result, expect):
    """Expected ideas missing from the shown statements. Each idea is a word or a list of alternatives; case is ignored."""
    text = clean(" ".join(x.get("text", "") for x in result.get("answer") or [])).lower()
    return [e for e in expect if not any(w.lower() in text for w in ([e] if isinstance(e, str) else e))]


def evaluate(a):
    """Ask every question in a YAML file [{technique, question, expect}] and report the score per technique."""
    import yaml
    questions, tally = yaml.safe_load(open(a.file)) or [], {}
    for q in questions:
        result = None
        for ev in workflow.run(**web.parse({"question": q["question"], "model": a.model}), index=a.index):
            result = ev.get("result") if ev["type"] == "expert" else result
        missing = score(result or {}, q.get("expect") or []) if result else ["(error)"]
        t = tally.setdefault(q.get("technique", "?"), [0, 0])
        t[0], t[1] = t[0] + (not missing), t[1] + 1
        say(f"{'PASS' if not missing else 'FAIL'}  [{q.get('technique', '?')}] {q['question']}"
            + (f"\n      missing: {missing}" if missing else ""))
    for tech, (ok, n) in sorted(tally.items()):
        say(f"{tech}: {ok}/{n}")
    return 0 if all(ok == n for ok, n in tally.values()) else 1


def sources(a):
    for s in Corpus(a.index).sources:
        say(" | ".join([s["id"], s["collection"], ",".join(s["technique"]), s["title"], f"revision {s['revision']}",
                          *s.get("instrument_model", []),
                          f"{s.get('software_package', '')} {s.get('software_version', '')}".strip(),
                          s.get("review_status", "")]).rstrip(" |"))
    return 0


def main():
    ap = argparse.ArgumentParser(prog="python -m agent_core.expert", description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("index", help="index or update a folder")
    p.add_argument("folder")
    p.add_argument("--manifest", help="default: FOLDER/manifest.yaml")
    p.add_argument("--rebuild", action="store_true", help="re-read and re-embed everything in this folder")
    p.set_defaults(run=index)
    q = sub.add_parser("ask", help="ask one question")
    q.add_argument("question")
    q.add_argument("--model")
    q.add_argument("--input", action="append", default=[], metavar="KEY=VALUE", help="a value for the checker")
    q.add_argument("--assumptions", action="append", metavar="TEXT", help="an assumption for the checker (repeatable)")
    for k in sorted(workflow.REQUEST_KEYS - {"assumptions"}):
        q.add_argument("--" + k.replace("_", "-"))
    q.add_argument("--json", action="store_true")
    q.set_defaults(run=ask)
    s = sub.add_parser("sources", help="list indexed sources")
    s.set_defaults(run=sources)
    e = sub.add_parser("eval", help="score answers against a question file")
    e.add_argument("file", help="YAML list of {technique, question, expect}")
    e.add_argument("--model")
    e.set_defaults(run=evaluate)
    for x in (p, q, s, e):
        x.add_argument("--index", help="index file (default: CNMS_EXPERT_INDEX, config.yaml, or expert_data/index.sqlite)")
    a = ap.parse_args()
    try:
        return a.run(a)
    except (ValueError, OSError, sqlite3.Error) as exc:
        say(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
