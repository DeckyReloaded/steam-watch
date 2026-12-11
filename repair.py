"""Propose a new needle when Steam's UI no longer contains an old one.

The watcher keeps, for every needle it finds, the text around the match (`context`). When a later Steam build lacks the
needle, `propose` looks in the new build for the place most like that text: rare words of the old context are anchors,
the area where most of them meet is compared with the old context, and the old match is carried over to the same place
in the new text. The proposal is only a draft: it is checked to be found in the new build and must be tried on a device.

Standard library only.
"""

import difflib
import re

AROUND = 300  # characters kept on each side of a match
WORD = re.compile(r"[A-Za-z_$][\w$]{5,}|\"[^\"\n]{4,40}\"|`[^`\n]{4,40}`|'[^'\n]{4,40}'")
MAX_HITS = 40  # a word found more often than this says nothing about where to look
BUCKET = 256
LIKENESS = 0.5  # below this the places were not alike enough in trials to trust the guess


def find(text: str, needle: dict) -> tuple[int, int] | None:
    if "regex" in needle:
        m = re.search(needle["regex"], text)
        return m.span() if m else None
    i = text.find(needle["text"])
    return (i, i + len(needle["text"])) if i >= 0 else None


def context(files: dict[str, str], needle: dict) -> dict | None:
    """The match of a needle and the text around it, from the first file that has it."""
    for path, text in files.items():
        span = find(text, needle)
        if span:
            s, e = span
            return {"file": path, "before": text[max(0, s - AROUND):s], "match": text[s:e], "after": text[e:e + AROUND]}
    return None


def anchors(old: str) -> list[str]:
    words = {w[1:-1] if w[0] in "\"'`" else w for w in WORD.findall(old)}
    return sorted(words, key=len, reverse=True)


def candidates(text: str, words: list[str], top: int = 3) -> list[int]:
    """Positions in `text` where most anchor words meet."""
    score: dict[int, set] = {}
    for w in words:
        hits, i = [], text.find(w)
        while i >= 0 and len(hits) <= MAX_HITS:
            hits.append(i)
            i = text.find(w, i + 1)
        if not hits or len(hits) > MAX_HITS:
            continue
        for i in hits:
            for b in (i // BUCKET - 1, i // BUCKET, i // BUCKET + 1):
                score.setdefault(b, set()).add(w)
    best = sorted(score.items(), key=lambda kv: len(kv[1]), reverse=True)[:top]
    return [b * BUCKET + BUCKET // 2 for b, ws in best if len(ws) >= 2]


def carry(old: str, start: int, end: int, new: str) -> tuple[int, int] | None:
    """Map old[start:end] onto the same place in `new` with a diff of the two texts."""
    ops = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()

    def at(i: int, is_end: bool) -> int | None:
        for tag, a1, a2, b1, b2 in ops:
            if (a1 < i <= a2) if is_end else (a1 <= i < a2):
                return b1 if tag == "delete" else b1 + min(i - a1, b2 - b1)  # equal, or the same place in a replaced part
        return None

    s, e = at(start, False), at(end, True)
    return (s, e) if s is not None and e is not None and e > s else None


def propose(ctx: dict, files: dict[str, str]) -> dict | None:
    """The best guess for the old match in the new build: its text, file, how alike the places are, how often it is found."""
    old = ctx["before"] + ctx["match"] + ctx["after"]
    start, end = len(ctx["before"]), len(ctx["before"]) + len(ctx["match"])
    words = anchors(old)
    best = None
    for path, text in files.items():
        for pos in candidates(text, words):
            lo, hi = max(0, pos - len(old)), min(len(text), pos + len(old))
            window = text[lo:hi]
            ratio = difflib.SequenceMatcher(None, old, window, autojunk=False).ratio()
            if best is None or ratio > best[0]:
                best = (ratio, path, window)
    if best is None or best[0] < LIKENESS:
        return None
    ratio, path, window = best
    span = carry(old, start, end, window)
    if not span:
        return None
    match = window[span[0]:span[1]]
    found = sum(text.count(match) for text in files.values())
    return {"text": match, "file": path, "likeness": round(ratio, 2), "found": found}


MIN_TEXT = 8  # shorter texts match too much of a function's source


def ways(result: dict, needles: list[dict], channel: str) -> list[dict]:
    """New ways for lookups.json from one channel's proposals, for needles that say how the loader uses them."""
    by_id = {n["id"]: n for n in needles}
    out = []
    for r in result["needles"]:
        p, lookup = r.get("proposal"), by_id.get(r["id"], {}).get("lookup")
        template = (lookup or {}).get(result["build"])
        if not p or not template or p["found"] < 1 or len(p["text"]) < MIN_TEXT or "\n" in p["text"]:
            continue
        way = {"find": template["find"], "match": {"of": template["of"], "includes": p["text"]}, "builds": [result["build"]]}
        out.append({"lookup": lookup["id"], "needle": r["id"], "channel": channel, "version": result["version"],
                    "likeness": p["likeness"], "was": r["context"]["match"], "way": way})
    return out


def apply(proposals: list[dict], lookups: dict) -> list[dict]:
    """Put each proposed way first in its lookup unless it is there already; the proposals that changed something."""
    changed = []
    for p in proposals:
        ways_of = lookups["lookups"].setdefault(p["lookup"], [])
        if p["way"] not in ways_of:
            ways_of.insert(0, p["way"])
            changed.append(p)
    return changed


def main(argv: list[str] | None = None) -> int:
    """repair.py apply PROPOSALS LOOKUPS [BODY]: add the ways to lookups.json and write a pull request body.
    Exit code 0 when lookups.json changed, 1 when there was nothing new."""
    import json
    import sys
    from pathlib import Path

    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (3, 4) or args[0] != "apply":
        print(main.__doc__, file=sys.stderr)
        return 2
    proposals = json.loads(Path(args[1]).read_text(encoding="utf-8"))
    path = Path(args[2])
    lookups = json.loads(path.read_text(encoding="utf-8"))
    changed = apply(proposals, lookups)
    if not changed:
        return 1
    path.write_text(json.dumps(lookups, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if len(args) == 4:
        lines = ["A draft from the watcher: Steam's UI no longer has these texts, and these are its best guesses for the same place.",
                 "Each needs a test on a device before this is merged; merged, loaders use it from their next start.", "",
                 "| Lookup | Steam | Was | Proposed | Likeness |", "|---|---|---|---|---|"]
        lines += [f"| `{p['lookup']}` | {p['channel']} {p['version']} | `{p['was']}` | `{p['way']['match']['includes']}` | {p['likeness']} |"
                  for p in changed]
        lines += ["", "The loader's own code (findInSteam in decky-reloaded/frontend) still needs the same change in its next release."]
        Path(args[3]).write_text("\n".join(lines) + "\n", encoding="utf-8")
    for p in changed:
        print(f"{p['lookup']}: {p['was']!r} -> {p['way']['match']['includes']!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
