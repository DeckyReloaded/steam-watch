"""Watch what else DeckyReloaded depends on: Decky Loader's stable releases, SteamOS, the CPython it ships and the
plugin lists it reads by default.

Each new version gets an issue of its own, so it is not lost among the changes upstream.py lists. A plugin list only
matters when the loader could no longer use it. The first run of a source only records it. A source that fails gets an
issue on its second failed run in a row, and no more until it has worked again.

Usage: python outside.py [--state state.json] [--issues issues]
Writes one file per issue into the folder: the title on the first line, then the text.
Standard library only; GH_TOKEN, when set, raises GitHub's rate limit. Exit code: 0 ok, 2 a check failed.
"""

import argparse
import base64
import json
import re
import sys
import urllib.error
from datetime import date
from functools import partial
from pathlib import Path

from upstream import API, failed_twice, get_json, worked

DECKY = "SteamDeckHomebrew/decky-loader"
LOADER = "DeckyReloaded/decky-reloaded"
CPYTHON = "astral-sh/python-build-standalone"
# what a Steam Deck on the stable channel is offered
STEAMOS = "https://steamdeck-atomupd.steamos.cloud/meta/steamos/amd64/snapshot/steamdeck.json"
# DEFAULT_SOURCES in decky-reloaded/frontend/src/sources/sources.ts
PLUGIN_LISTS = {
    "DeckyHub": "https://raw.githubusercontent.com/mazillka/deckyhub-registry/main/registry/apps.json",
    "Decky Extended": "https://decky-extended-plugins.beallio.com/plugins.json",
    "Decky's store": "https://plugins.deckbrew.xyz/plugins",
}


# A check gets what it returned last time (None at first) and gives the new value, the title of an issue for when the
# value is new (or None) and its text. It returns None when it cannot run now.


def decky_release(seen, getter):
    release = getter(f"{API}repos/{DECKY}/releases/latest")  # never a prerelease
    tag = release["tag_name"]
    text = (f"[Decky Loader {tag}](https://github.com/{DECKY}/releases/tag/{tag}) is the newest stable release"
            f", after {seen}.\n\nRun the compat checks against it: the workflow \"Contract test\" in "
            f"{LOADER}. Then review its changes in `docs/upstream.md`.")
    return tag, seen and f"Decky Loader {tag} is out: run the compat checks", text


def steamos(seen, getter):
    images = [c["image"] for c in getter(STEAMOS, accept="application/json")["minor"]["candidates"]]
    image = max(images, key=lambda i: [int(n) for n in i["buildid"].split(".")])
    now = f"{image['version']} (build {image['buildid']})"
    text = (f"The stable channel of the Steam Deck now has SteamOS {now}, before {seen}.\n\nCheck on a device with it that "
            "DeckyReloaded starts, survives the update and loads plugins.")
    return now, seen and f"SteamOS {now} is out for the Steam Deck", text


def cpython(seen, getter):
    try:
        getter(f"{API}repos/{LOADER}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None  # private
        raise
    pack = base64.b64decode(getter(f"{API}repos/{LOADER}/contents/scripts/pack.sh")["content"]).decode()
    minor, shipped = re.search(r"^PYTHON=(3\.\d+)\.(\d+)", pack, re.M).groups()
    release = getter(f"{API}repos/{CPYTHON}/releases/latest")
    named = (re.match(rf"cpython-{re.escape(minor)}\.(\d+)\+", a["name"]) for a in release["assets"])
    newest = max(int(m[1]) for m in named if m)
    now = f"{minor}.{newest}"
    text = (f"`scripts/pack.sh` in {LOADER} ships CPython {minor}.{shipped}; python-build-standalone "
            f"[{release['tag_name']}](https://github.com/{CPYTHON}/releases/tag/{release['tag_name']}) has {now}.\n\n"
            "Change `PYTHON`, `BUILD` and the two checksums there.")
    return now, newest > int(shipped) and f"CPython {now} is out: decky-reloaded ships {minor}.{shipped}", text


def is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def usable(plugin, hub: bool) -> bool:
    """Whether the loader would keep this entry (parseHubApp and parseStorePlugin in sources.ts)."""
    if not isinstance(plugin, dict) or not is_text(plugin.get("name")):
        return False
    if hub:
        return bool(re.fullmatch(r"[\w.-]+/[\w.-]+", str(plugin.get("repo"))))
    versions = plugin.get("versions")
    return any(
        isinstance(v, dict) and is_text(v.get("name")) and (
            re.fullmatch(r"[0-9a-fA-F]{64}", str(v.get("hash"))) if v.get("artifact") is None
            else re.match(r"https?://.", str(v["artifact"])))
        for v in (versions if isinstance(versions, list) else []))


def plugin_list(seen, getter, url):
    data = getter(url, accept="application/json")
    hub = isinstance(data, dict) and "schemaVersion" in data
    plugins = data.get("apps") if hub else data
    if not isinstance(plugins, list):
        raise ValueError(f"{url}: not a plugin list the loader knows")
    good = sum(usable(p, hub) for p in plugins)
    # a few bad entries are normal; the loader leaves them out
    if good * 2 <= len(plugins):
        raise ValueError(f"{url}: the loader can use only {good} of {len(plugins)} plugins")
    return "ok", None, ""


CHECKS = {
    "Decky Loader release": decky_release,
    "SteamOS": steamos,
    "CPython": cpython,
    **{f"Plugin list {name}": partial(plugin_list, url=url) for name, url in PLUGIN_LISTS.items()},
}


def main(argv: list[str] | None = None, getter=get_json) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", default="state.json")
    ap.add_argument("--issues", default="issues")
    args = ap.parse_args(argv)

    state_path = Path(args.state)
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    seen = state.setdefault("outside", {})
    issues, failed = [], False
    for name, check in CHECKS.items():
        try:
            result = check(seen.get(name), getter=getter)
        except Exception as e:  # one source failing must not hide the others
            print(f"{name}: {e}", file=sys.stderr)
            failed = True
            if failed_twice(state, name):
                issues.append((f"{name}: the check fails since {date.today()}", f"Two runs in a row failed, the last one with:\n\n    {e}"))
            continue
        worked(state, name)
        if result is None:
            print(f"{name}: skipped, {LOADER} is private")
            continue
        now, title, text = result
        if title and now != seen.get(name):
            issues.append((title, text))
        seen[name] = now
        print(f"{name}: {now}")

    folder = Path(args.issues)
    folder.mkdir(parents=True, exist_ok=True)
    for i, (title, text) in enumerate(issues):
        (folder / f"{i}.md").write_text(f"{title}\n\n{text}\n", encoding="utf-8")
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
