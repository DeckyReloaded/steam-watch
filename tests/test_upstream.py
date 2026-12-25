import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import upstream  # noqa: E402

REPO = upstream.REPOS[0]


class Fake:
    """GitHub and npm answers from a dict that the test changes between runs."""

    def __init__(self):
        self.branches = {"main": "a" * 40, "aa/fix-beta": "b" * 40, "dependabot/npm/x": "c" * 40}
        self.tags = ["v3.3.1"]
        self.pulls = [{"number": 7, "head": {"sha": "d" * 40}, "title": "Fix beta", "user": {"login": "aa"}}]
        self.versions = ["4.16.4"]
        self.compare = {"total_commits": 1, "commits": [{"sha": "e" * 40, "commit": {"message": "fix: thing\n\nbody"}}]}

    def __call__(self, url, accept=None):
        if url.startswith(upstream.NPM):
            return {"versions": {v: {} for v in self.versions}}
        path = url[len(upstream.API):].split("?")[0]
        if path.endswith("/branches"):
            return [{"name": n, "commit": {"sha": s}} for n, s in self.branches.items()]
        if path.endswith("/tags"):
            return [{"name": t} for t in self.tags]
        if path.endswith("/pulls"):
            return self.pulls
        if "/compare/" in path:
            return self.compare
        return {"default_branch": "main"}


class UpstreamTest(unittest.TestCase):
    def run_once(self, fake, d):
        report = Path(d) / "report.md"
        report.unlink(missing_ok=True)
        code = upstream.main(["--state", str(Path(d) / "state.json"), "--report", str(report)], getter=fake)
        return code, report.read_text(encoding="utf-8") if report.exists() else ""

    def test_first_run_only_records(self):
        with tempfile.TemporaryDirectory() as d:
            code, text = self.run_once(Fake(), d)
            self.assertEqual((code, text), (0, ""))
            state = json.loads((Path(d) / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["upstream"][REPO]["branches"]["main"], "a" * 40)
            self.assertEqual(state["upstream"]["npm:@decky/ui"], ["4.16.4"])

    def test_reports_what_is_new_and_counts_bots(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Fake()
            self.run_once(fake, d)
            fake.branches.update({"main": "f" * 40, "aa/fix-beta": "1" * 40, "aa/new": "2" * 40, "dependabot/npm/x": "3" * 40})
            fake.tags.append("v3.3.2")
            fake.pulls[0]["head"]["sha"] = "4" * 40
            fake.pulls.append({"number": 9, "head": {"sha": "5" * 40}, "title": "Bump", "user": {"login": "dependabot[bot]"}})
            fake.versions.append("4.16.5")
            code, text = self.run_once(fake, d)
            self.assertEqual(code, 1)
            for part in ("**main**: 1 new commits", "fix: thing", "`aa/fix-beta` moved", "`aa/new` is new", "`v3.3.2`",
                         "#7](", "(updated)", "changed: 2.", "`4.16.5`"):
                self.assertIn(part, text)
            self.assertNotIn("body", text)
            self.assertEqual(self.run_once(fake, d), (0, ""))  # the same again: nothing new

    def test_one_source_failing_keeps_the_others(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Fake()

            def broken(url, accept=None):
                if url.startswith(upstream.NPM):
                    raise OSError("npm down")
                return fake(url, accept)

            code, _ = self.run_once(broken, d)
            self.assertEqual(code, 2)
            state = json.loads((Path(d) / "state.json").read_text(encoding="utf-8"))
            self.assertIn(REPO, state["upstream"])

    def test_a_change_is_reported_also_when_another_source_fails(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Fake()
            self.run_once(fake, d)
            fake.tags.append("v3.3.2")

            def broken(url, accept=None):
                if url.startswith(upstream.NPM):
                    raise OSError("npm down")
                return fake(url, accept)

            code, text = self.run_once(broken, d)
            self.assertEqual(code, 2)
            self.assertIn("`v3.3.2`", text)
            self.assertNotIn("npm down", text)  # one failed run can be the network

    def test_a_source_is_reported_once_when_it_fails_twice_in_a_row(self):
        with tempfile.TemporaryDirectory() as d:
            def down(url, accept=None):
                raise OSError("down")

            self.assertEqual(self.run_once(down, d), (2, ""))
            self.assertEqual(self.run_once(Fake(), d), (0, ""))
            self.assertEqual(self.run_once(down, d), (2, ""))
            self.assertEqual(self.run_once(down, d)[1].count("Two runs in a row failed"), 4)
            self.assertEqual(self.run_once(down, d), (2, ""))


if __name__ == "__main__":
    unittest.main()
