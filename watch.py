"""Watch the Steam Deck client's UI on the stable and beta channels and check DeckyReloaded's lookups against it.

For each channel: read Valve's client manifest, and if the steamui package changed since the last run, download it,
verify its SHA-256, unpack it and look for every needle in needles.json in the UI's JavaScript and CSS. The result
goes to the state file; a report is written for every channel that needs attention. A new web helper (CEF) package is
reported too, for a check on a device: no needle can see what changes inside it. A channel that cannot be checked is
reported on its second failed run in a row.

Usage: python watch.py [--state state.json] [--needles needles.json] [--report report.md] [--channels stable,beta]
Standard library only. Exit code: 0 ok, 1 a lookup is missing or the UI build changed type, 2 an error.

A needle found in the source does not prove the runtime lookup works (it runs on live module objects), but a
missing needle almost always means a broken lookup: that is what this watcher is for.
"""

import argparse
import binascii
import hashlib
import io
import json
import lzma
import re
import struct
import sys
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

import repair
from upstream import failed_twice, worked

CDN = "https://client-update.steamstatic.com/"
CHANNELS = {"stable": "steamdeck_stable", "beta": "steamdeck_publicbeta"}
PLATFORM = "steamrt64"
PACKAGE = "steamui_websrc_all"
# Steam's web helper (CEF); a new one can change network, CSP and DevTools behaviour the loader relies on
WEBHELPER = "webkit_steamrt_steamrt64"
TIMEOUT = 60
MAX_PACKAGE_BYTES = 200 * 1024 * 1024
TEXT_SUFFIXES = (".js", ".css", ".html")


def fetch(url: str, limit: int = MAX_PACKAGE_BYTES) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "steam-watch"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
        data = res.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{url}: larger than {limit} bytes")
    return data


def parse_vdf(text: str) -> dict:
    """Parse Valve's KeyValues text (the client manifest): quoted keys, quoted values or nested blocks."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    root: dict = {}
    stack = [root]
    key = None
    for quoted, brace in tokens:
        if brace == "{":
            if key is None:
                raise ValueError("block without a key")
            child: dict = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        elif brace == "}":
            if len(stack) == 1:
                raise ValueError("unbalanced }")
            stack.pop()
        elif key is None:
            key = quoted
        else:
            stack[-1][key] = quoted
            key = None
    if len(stack) != 1:
        raise ValueError("unclosed block")
    return root


def package_info(manifest: dict) -> dict:
    """The client version, the steamui package's file name and SHA-256 and the web helper package's file name."""
    body = manifest.get(PLATFORM)
    if not isinstance(body, dict) or PACKAGE not in body:
        raise ValueError(f"manifest has no {PLATFORM}/{PACKAGE}")
    pkg = body[PACKAGE]
    webhelper = body.get(WEBHELPER)
    webhelper = webhelper.get("file") if isinstance(webhelper, dict) else None
    if "zipvz" in pkg:
        info = {"version": body["version"], "file": pkg["zipvz"], "sha256": pkg["sha2vz"], "vz": True}
    else:
        info = {"version": body["version"], "file": pkg["file"], "sha256": pkg["sha2"], "vz": False}
    return info | {"webhelper": webhelper}


def decode_vz(data: bytes) -> bytes:
    """Valve's .vz: b'VZa', 4 bytes, 5 bytes of LZMA properties, raw LZMA data, CRC-32, size, b'zv'."""
    if len(data) < 22 or data[:3] != b"VZa" or data[-2:] != b"zv":
        raise ValueError("not a VZ file")
    props = data[7:12]
    crc, size = struct.unpack("<II", data[-10:-2])
    lc_lp_pb, dict_size = props[0], struct.unpack("<I", props[1:5])[0]
    pb, rest = divmod(lc_lp_pb, 45)
    lp, lc = divmod(rest, 9)
    filters = [{"id": lzma.FILTER_LZMA1, "dict_size": dict_size, "lc": lc, "lp": lp, "pb": pb}]
    out = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=filters).decompress(data[12:-10], max_length=size)
    if len(out) != size or binascii.crc32(out) != crc:
        raise ValueError("VZ data does not match its size or CRC")
    return out


def read_ui(package: bytes) -> dict[str, str]:
    """Text files of the steamui package by path."""
    files: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(package)) as zf:
        for info in zf.infolist():
            if info.filename.endswith(TEXT_SUFFIXES):
                files[info.filename] = zf.read(info).decode("utf-8", "replace")
    return files


def ui_build(files: dict[str, str]) -> str:
    """'esm' for the Vite ES modules build, 'webpack' for the webpack one."""
    index = next((text for path, text in files.items() if path.endswith("steamui/index.html")), "")
    if 'type="module"' in index:
        return "esm"
    if any("webpackChunksteamui" in text for text in files.values()):
        return "webpack"
    raise ValueError("unknown steamui build")


def check_needles(files: dict[str, str], needles: list[dict]) -> list[dict]:
    """For each needle: found or not, and in which file."""
    haystack = list(files.items())
    results = []
    for needle in needles:
        pattern = re.compile(needle["regex"]) if "regex" in needle else None
        where = next(
            (path for path, text in haystack if (pattern.search(text) if pattern else needle["text"] in text)),
            None,
        )
        results.append({"id": needle["id"], "feature": needle["feature"], "found": where is not None, "file": where})
    return results


LOOKUP_FINDS = {"var", "export", "moduleByExport", "scopeByVar", "module"}
LOOKUP_SOURCES = {"fn", "type", "render", "value"}


def _matcher_problem(m, where: str) -> str | None:
    if not isinstance(m, dict):
        return f"{where}: not an object"
    if "keys" in m:
        ok = isinstance(m["keys"], list) and m["keys"] and all(isinstance(k, str) and k for k in m["keys"])
        return None if ok else f"{where}: bad keys"
    if m.get("of") not in LOOKUP_SOURCES:
        return f"{where}: unknown of"
    tests = [k for k in ("includes", "regex", "equals") if k in m]
    if len(tests) != 1 or not isinstance(m[tests[0]], str) or not m[tests[0]]:
        return f"{where}: needs exactly one of includes, regex, equals"
    if "regex" in m:
        try:
            re.compile(m["regex"])
        except re.error:
            return f"{where}: bad regex"
    return None


def lookups_problems(data) -> list[str]:
    """The same rules the loader applies (steam-lookups.ts); the loader drops ways that break them."""
    if not isinstance(data, dict) or data.get("format") != 1 or not isinstance(data.get("lookups"), dict):
        return ["not a format 1 lookups file"]
    problems = []
    for lookup_id, ways in data["lookups"].items():
        if not isinstance(ways, list):
            problems.append(f"{lookup_id}: not a list")
            continue
        for i, w in enumerate(ways):
            where = f"{lookup_id}[{i}]"
            if not isinstance(w, dict) or w.get("find") not in LOOKUP_FINDS:
                problems.append(f"{where}: unknown find")
                continue
            for key in ("match", "pick"):
                if key in w or key == "match":
                    problem = _matcher_problem(w.get(key), f"{where}.{key}")
                    if problem:
                        problems.append(problem)
    return problems


def needles_from_lookups(data) -> list[dict]:
    """Every text and pattern in lookups.json as a needle, so the watcher checks the data ways too."""
    needles = []
    for lookup_id, ways in data.get("lookups", {}).items():
        for i, w in enumerate(ways):
            for key in ("match", "pick"):
                m = w.get(key) or {}
                for test in ("includes", "equals", "regex"):
                    if test in m:
                        needle = {"id": f"{lookup_id}[{i}].{key}", "feature": "lookups.json"}
                        needle["regex" if test == "regex" else "text"] = m[test]
                        needles.append(needle)
    return needles


def needles_id(needles: list[dict]) -> str:
    return hashlib.sha256(json.dumps(needles, sort_keys=True).encode()).hexdigest()[:16]


def check_channel(channel: str, needles: list[dict], seen: dict | None, fetcher=fetch) -> dict | None:
    """Check one channel; None when this steamui package was already checked against these needles."""
    manifest = parse_vdf(fetcher(f"{CDN}steam_client_{CHANNELS[channel]}_{PLATFORM}").decode("utf-8"))
    info = package_info(manifest)
    if (seen and seen.get("file") == info["file"] and seen.get("needles_id") == needles_id(needles)
            and seen.get("webhelper") == info["webhelper"]):
        return None
    data = fetcher(CDN + info["file"])
    if hashlib.sha256(data).hexdigest() != info["sha256"].lower():
        raise ValueError(f"{info['file']}: SHA-256 does not match the manifest")
    files = read_ui(decode_vz(data) if info["vz"] else data)
    build = ui_build(files)
    results = check_needles(files, needles)
    by_id = {n["id"]: n for n in needles}
    before = {n["id"]: n.get("context") for n in (seen or {}).get("needles", [])}
    for r in results:
        if r["found"]:
            r["context"] = repair.context(files, by_id[r["id"]])
        elif before.get(r["id"]):
            # kept for the next run too; the guess is only a draft to try on a device
            r["context"] = before[r["id"]]
            r["proposal"] = repair.propose(before[r["id"]], files)
    return {
        "version": info["version"],
        "file": info["file"],
        "webhelper": info["webhelper"],
        "build": build,
        "needles_id": needles_id(needles),
        "needles": results,
    }


def report(channel: str, result: dict, previous: dict | None) -> tuple[str, bool]:
    """Markdown report for one channel and whether it needs attention."""
    missing = [n for n in result["needles"] if not n["found"]]
    build_changed = bool(previous) and previous.get("build") != result["build"]
    # states saved before the web helper was tracked have no entry: no alarm on the first run
    webhelper_changed = bool(previous) and "webhelper" in previous and previous["webhelper"] != result.get("webhelper")
    lines = [f"## Steam {channel} {result['version']} ({result['build']})", ""]
    if build_changed:
        lines += [f"**The UI build changed from {previous['build']} to {result['build']}.**", ""]
    if webhelper_changed:
        lines += [f"**Steam's web helper (CEF) changed** ({WEBHELPER}: `{previous['webhelper']}` -> "
                  f"`{result.get('webhelper')}`). Check on a device that the panel, plugin loading and "
                  "the loopback requests still work.", ""]
    if previous:
        lines += [f"Previous: {previous.get('version')} ({previous.get('build')})", ""]
    lines += ["| Lookup | Feature | Result |", "|---|---|---|"]
    for n in result["needles"]:
        lines.append(f"| `{n['id']}` | {n['feature']} | {'found in ' + n['file'] if n['found'] else '**missing**'} |")
    lines.append("")
    for n in result["needles"]:
        if n["found"] or "context" not in n:
            continue
        p = n.get("proposal")
        if p:
            lines.append(f"Proposed for `{n['id']}`: `{p['text']}` in {p['file']} (likeness {p['likeness']}, found {p['found']} times; "
                         f"was `{n['context']['match']}`). A draft: try it on a device.")
        else:
            lines.append(f"No good guess for `{n['id']}` (was `{n['context']['match']}`).")
    lines.append("")
    return "\n".join(lines), bool(missing) or build_changed or webhelper_changed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", default="state.json")
    ap.add_argument("--needles", default=str(Path(__file__).with_name("needles.json")))
    ap.add_argument("--lookups", default=str(Path(__file__).with_name("lookups.json")))
    ap.add_argument("--report", default="report.md")
    ap.add_argument("--channels", default=",".join(CHANNELS))
    ap.add_argument("--proposals", default="proposals.json", help="where to write new ways for lookups.json, if any")
    args = ap.parse_args(argv)

    needles = json.loads(Path(args.needles).read_text(encoding="utf-8"))["needles"]
    state_path = Path(args.state)
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    sections, attention, failed = [], False, False
    proposals = []
    lookups_path = Path(args.lookups)
    if lookups_path.exists():
        lookups = json.loads(lookups_path.read_text(encoding="utf-8"))
        problems = lookups_problems(lookups)
        if problems:
            print("lookups.json: " + "; ".join(problems), file=sys.stderr)
            listed = "\n".join(f"- {p}" for p in problems)
            sections.append(f"## lookups.json\n\nThe loader drops these ways:\n\n{listed}\n")
            failed = True
        else:
            needles = needles + needles_from_lookups(lookups)
    for channel in args.channels.split(","):
        try:
            result = check_channel(channel, needles, state.get(channel), fetcher=fetch)
        except Exception as e:  # one channel failing must not hide the other
            print(f"{channel}: {e}", file=sys.stderr)
            failed = True
            if failed_twice(state, channel):
                # the date: an issue is not opened twice with the same title
                sections.append(f"## Steam {channel} not checked since {date.today()}\n\nTwo runs in a row failed: {e}\n")
            continue
        worked(state, channel)
        if result is None:
            print(f"{channel}: unchanged ({state[channel]['version']})")
            continue
        text, needs = report(channel, result, state.get(channel))
        if needs:
            sections.append(text)
            attention = True
        proposals += repair.ways(result, needles, channel)
        state[channel] = result
        missing = sum(not n["found"] for n in result["needles"])
        print(f"{channel}: {result['version']} {result['build']}, {missing} missing")

    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    if sections:
        Path(args.report).write_text("\n".join(sections), encoding="utf-8")
    if proposals:
        Path(args.proposals).write_text(json.dumps(proposals, indent=2) + "\n", encoding="utf-8")
    return 2 if failed else 1 if attention else 0


if __name__ == "__main__":
    sys.exit(main())
