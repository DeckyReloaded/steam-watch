"""Watch the Steam Deck client's UI on the stable and beta channels and check DeckyReloaded's lookups against it.

For each channel: read Valve's client manifest, and if the steamui package changed since the last run, download it,
verify its SHA-256, unpack it and look for every needle in needles.json in the UI's JavaScript and CSS. The result
goes to the state file; a report is written for every channel that changed.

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
from pathlib import Path

CDN = "https://client-update.steamstatic.com/"
CHANNELS = {"stable": "steamdeck_stable", "beta": "steamdeck_publicbeta"}
PLATFORM = "steamrt64"
PACKAGE = "steamui_websrc_all"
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
    """The client version and the steamui package's file name and SHA-256 from a parsed manifest."""
    body = manifest.get(PLATFORM)
    if not isinstance(body, dict) or PACKAGE not in body:
        raise ValueError(f"manifest has no {PLATFORM}/{PACKAGE}")
    pkg = body[PACKAGE]
    if "zipvz" in pkg:
        return {"version": body["version"], "file": pkg["zipvz"], "sha256": pkg["sha2vz"], "vz": True}
    return {"version": body["version"], "file": pkg["file"], "sha256": pkg["sha2"], "vz": False}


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


def check_needles(files: dict[str, str], needles: list[dict], build: str) -> list[dict]:
    """For each needle meant for this build: found or not, and in which file."""
    haystack = list(files.items())
    results = []
    for needle in needles:
        if build not in needle["builds"]:
            continue
        pattern = re.compile(needle["regex"]) if "regex" in needle else None
        where = next(
            (path for path, text in haystack if (pattern.search(text) if pattern else needle["text"] in text)),
            None,
        )
        results.append({"id": needle["id"], "feature": needle["feature"], "found": where is not None, "file": where})
    return results


def needles_id(needles: list[dict]) -> str:
    return hashlib.sha256(json.dumps(needles, sort_keys=True).encode()).hexdigest()[:16]


def check_channel(channel: str, needles: list[dict], seen: dict | None, fetcher=fetch) -> dict | None:
    """Check one channel; None when this steamui package was already checked against these needles."""
    manifest = parse_vdf(fetcher(f"{CDN}steam_client_{CHANNELS[channel]}_{PLATFORM}").decode("utf-8"))
    info = package_info(manifest)
    if seen and seen.get("file") == info["file"] and seen.get("needles_id") == needles_id(needles):
        return None
    data = fetcher(CDN + info["file"])
    if hashlib.sha256(data).hexdigest() != info["sha256"].lower():
        raise ValueError(f"{info['file']}: SHA-256 does not match the manifest")
    files = read_ui(decode_vz(data) if info["vz"] else data)
    build = ui_build(files)
    return {
        "version": info["version"],
        "file": info["file"],
        "build": build,
        "needles_id": needles_id(needles),
        "needles": check_needles(files, needles, build),
    }


def report(channel: str, result: dict, previous: dict | None) -> tuple[str, bool]:
    """Markdown report for one channel and whether it needs attention."""
    missing = [n for n in result["needles"] if not n["found"]]
    build_changed = bool(previous) and previous.get("build") != result["build"]
    lines = [f"## Steam {channel} {result['version']} ({result['build']})", ""]
    if build_changed:
        lines += [f"**The UI build changed from {previous['build']} to {result['build']}.**", ""]
    if previous:
        lines += [f"Previous: {previous.get('version')} ({previous.get('build')})", ""]
    lines += ["| Lookup | Feature | Result |", "|---|---|---|"]
    for n in result["needles"]:
        lines.append(f"| `{n['id']}` | {n['feature']} | {'found in ' + n['file'] if n['found'] else '**missing**'} |")
    lines.append("")
    return "\n".join(lines), bool(missing) or build_changed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", default="state.json")
    ap.add_argument("--needles", default=str(Path(__file__).with_name("needles.json")))
    ap.add_argument("--report", default="report.md")
    ap.add_argument("--channels", default=",".join(CHANNELS))
    args = ap.parse_args(argv)

    needles = json.loads(Path(args.needles).read_text(encoding="utf-8"))["needles"]
    state_path = Path(args.state)
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    sections, attention, failed = [], False, False
    for channel in args.channels.split(","):
        try:
            result = check_channel(channel, needles, state.get(channel), fetcher=fetch)
        except Exception as e:  # one channel failing must not hide the other
            print(f"{channel}: {e}", file=sys.stderr)
            sections.append(f"## Steam {channel}\n\nCheck failed: {e}\n")
            failed = True
            continue
        if result is None:
            print(f"{channel}: unchanged ({state[channel]['version']})")
            continue
        text, needs = report(channel, result, state.get(channel))
        sections.append(text)
        attention |= needs
        state[channel] = result
        missing = sum(not n["found"] for n in result["needles"])
        print(f"{channel}: {result['version']} {result['build']}, {missing} missing")

    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    if sections:
        Path(args.report).write_text("\n".join(sections), encoding="utf-8")
    return 2 if failed else 1 if attention else 0


if __name__ == "__main__":
    sys.exit(main())
