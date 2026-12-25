"""Watch Decky Loader and @decky/ui for changes DeckyReloaded should review.

For each upstream repository: new commits on the default branch, new and moved branches, new tags and new or updated
open pull requests; for each npm package: new versions. The last seen state goes to the state file (key "upstream");
a report is written when anything is new. The first run of a source only records it. A source that fails is reported on
its second failed run in a row, and not again until it has worked.

Usage: python upstream.py [--state state.json] [--report upstream.md]
Standard library only; GH_TOKEN, when set, raises GitHub's rate limit. Exit code: 0 nothing new, 1 something new, 2 an error.
"""

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

REPOS = ["SteamDeckHomebrew/decky-loader", "SteamDeckHomebrew/decky-frontend-lib"]
PACKAGES = ["@decky/ui", "@decky/api"]
API = "https://api.github.com/"
NPM = "https://registry.npmjs.org/"
TIMEOUT = 60
BOTS = ("dependabot", "renovate")  # their branches and pull requests are only counted


def get_json(url: str, accept: str = "application/vnd.github+json"):
    headers = {"User-Agent": "steam-watch", "Accept": accept}
    token = os.environ.get("GH_TOKEN")
    if token and url.startswith(API):
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT) as res:
        return json.load(res)


def failed_twice(state: dict, name: str) -> bool:
    """Count a failed run of a source in the state; True only on the second in a row: one is often just the network."""
    failing = state.setdefault("failing", {})
    failing[name] = failing.get(name, 0) + 1
    return failing[name] == 2


def worked(state: dict, name: str) -> None:
    state.get("failing", {}).pop(name, None)


def pages(url: str, getter, limit: int = 10) -> list:
    out = []
    for page in range(1, limit + 1):
        items = getter(f"{url}{'&' if '?' in url else '?'}per_page=100&page={page}")
        out += items
        if len(items) < 100:
            break
    return out


def is_bot(name: str) -> bool:
    return name.lower().startswith(BOTS)


def read_repo(repo: str, getter=get_json) -> dict:
    info = getter(f"{API}repos/{repo}")
    return {
        "default": info["default_branch"],
        "branches": {b["name"]: b["commit"]["sha"] for b in pages(f"{API}repos/{repo}/branches", getter)},
        "tags": sorted(t["name"] for t in pages(f"{API}repos/{repo}/tags", getter)),
        "pulls": {str(p["number"]): {"sha": p["head"]["sha"], "title": p["title"], "user": p["user"]["login"]}
                  for p in pages(f"{API}repos/{repo}/pulls?state=open", getter)},
    }


def first_line(message: str) -> str:
    return message.splitlines()[0] if message else ""


def repo_report(repo: str, now: dict, seen: dict, getter=get_json) -> list[str]:
    """Markdown lines for what is new in one repository since `seen`; empty when nothing is."""
    web = f"https://github.com/{repo}"
    lines = []
    default = now["default"]
    old, new = seen["branches"].get(default), now["branches"].get(default)
    if old and new and old != new:
        compare = getter(f"{API}repos/{repo}/compare/{old}...{new}")
        lines.append(f"**{default}**: {compare.get('total_commits', '?')} new commits ([diff]({web}/compare/{old[:12]}...{new[:12]})):")
        lines.append("")
        lines += [f"- [`{c['sha'][:7]}`]({web}/commit/{c['sha']}) {first_line(c['commit']['message'])}"
                  for c in compare.get("commits", [])]
        lines.append("")
    bots = 0
    branches = []
    for name, sha in sorted(now["branches"].items()):
        if name == default or seen["branches"].get(name) == sha:
            continue
        if is_bot(name):
            bots += 1
            continue
        before = seen["branches"].get(name)
        if before:
            branches.append(f"- `{name}` moved ([diff]({web}/compare/{before[:12]}...{sha[:12]}))")
        else:
            branches.append(f"- `{name}` is new ([against {default}]({web}/compare/{default}...{urllib.parse.quote(name, safe='')}))")
    gone = sorted(set(seen["branches"]) - set(now["branches"]))
    branches += [f"- `{name}` was deleted" for name in gone if not is_bot(name)]
    if branches:
        lines += ["Branches:", "", *branches, ""]
    tags = sorted(set(now["tags"]) - set(seen["tags"]))
    if tags:
        lines += ["Tags: " + ", ".join(f"[`{t}`]({web}/releases/tag/{t})" for t in tags), ""]
    pulls = []
    for number, pr in sorted(now["pulls"].items(), key=lambda kv: int(kv[0])):
        if seen["pulls"].get(number, {}).get("sha") == pr["sha"]:
            continue
        if is_bot(pr["user"]):
            bots += 1
            continue
        state = "updated" if number in seen["pulls"] else "new"
        pulls.append(f"- [#{number}]({web}/pull/{number}) {pr['title']} ({state})")
    if pulls:
        lines += ["Open pull requests:", "", *pulls, ""]
    if bots:
        lines += [f"Dependency bot branches and pull requests changed: {bots}.", ""]
    return [f"## {repo}", "", *lines] if lines else []


def read_package(name: str, getter=get_json) -> list[str]:
    doc = getter(NPM + urllib.parse.quote(name, safe="@"), accept="application/vnd.npm.install-v1+json")
    return sorted(doc.get("versions", {}))


def package_report(name: str, now: list[str], seen: list[str]) -> list[str]:
    new = [v for v in now if v not in seen]
    if not new:
        return []
    link = f"https://www.npmjs.com/package/{name}?activeTab=versions"
    return [f"## npm {name}", "", "New versions: " + ", ".join(f"`{v}`" for v in new) + f" ([list]({link}))", ""]


def main(argv: list[str] | None = None, getter=get_json) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", default="state.json")
    ap.add_argument("--report", default="upstream.md")
    args = ap.parse_args(argv)

    state_path = Path(args.state)
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    seen = state.setdefault("upstream", {})
    sections, failed = [], False
    for repo in REPOS:
        try:
            now = read_repo(repo, getter)
            lines = repo_report(repo, now, seen[repo], getter) if repo in seen else []
        except Exception as e:  # one source failing must not hide the others
            print(f"{repo}: {e}", file=sys.stderr)
            failed = True
            if failed_twice(state, repo):
                sections += [f"## {repo}", "", f"Two runs in a row failed: {e}", ""]
            continue
        worked(state, repo)
        sections += lines
        seen[repo] = now
        print(f"{repo}: {'changes' if lines else 'nothing new'}")
    for name in PACKAGES:
        try:
            now = read_package(name, getter)
        except Exception as e:
            print(f"{name}: {e}", file=sys.stderr)
            failed = True
            if failed_twice(state, name):
                sections += [f"## npm {name}", "", f"Two runs in a row failed: {e}", ""]
            continue
        worked(state, name)
        lines = package_report(name, now, seen[f"npm:{name}"]) if f"npm:{name}" in seen else []
        sections += lines
        seen[f"npm:{name}"] = now
        print(f"{name}: {'new versions' if lines else 'nothing new'}")

    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    if sections:
        Path(args.report).write_text("\n".join(sections), encoding="utf-8")
    return 2 if failed else 1 if sections else 0


if __name__ == "__main__":
    sys.exit(main())
