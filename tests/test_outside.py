import base64
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import outside  # noqa: E402

STORE = [{"name": "A", "versions": [{"name": "1.0", "hash": "ab" * 32}]},
         {"name": "B", "versions": [{"name": "1.0", "hash": "", "artifact": "https://example.org/b.zip"}]}]
HUB = {"schemaVersion": 1, "apps": [{"name": "C", "repo": "owner/c"}]}


class Fake:
    """Answers of every source, which the test changes between runs."""

    def __init__(self):
        self.tag = "v4.0.0"
        self.steamos = [("3.9.9", "20261210.10"), ("3.9.10", "20261217.1")]
        self.python = None  # what pack.sh ships; None: decky-reloaded is private
        self.lists = dict(zip(outside.PLUGIN_LISTS.values(), [HUB, STORE, STORE]))
        self.down = set()

    def __call__(self, url, accept=None):
        if url in self.down:
            raise OSError("down")
        if url in self.lists:
            return self.lists[url]
        if url == outside.STEAMOS:
            return {"minor": {"candidates": [{"image": {"version": v, "buildid": b}} for v, b in self.steamos]}}
        path = url[len(outside.API):]
        if path == f"repos/{outside.DECKY}/releases/latest":
            return {"tag_name": self.tag}
        if path == f"repos/{outside.CPYTHON}/releases/latest":
            names = ["cpython-3.14.9+1-x.tar.gz", "cpython-3.14.11+1-x.tar.gz", "cpython-3.15.0+1-x.tar.gz"]
            return {"tag_name": "20261215", "assets": [{"name": n} for n in names]}
        if self.python is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return {"content": base64.b64encode(f"set -e\nPYTHON={self.python} BUILD=1\n".encode()).decode()}


class OutsideTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.runs = 0

    def run_once(self, fake):
        """The exit code and the titles of the issues."""
        self.runs += 1
        folder = self.dir / str(self.runs)
        code = outside.main(["--state", str(self.dir / "state.json"), "--issues", str(folder)], getter=fake)
        return code, [f.read_text(encoding="utf-8").splitlines()[0] for f in sorted(folder.iterdir())]

    def test_first_run_only_records(self):
        self.assertEqual(self.run_once(Fake()), (0, []))
        seen = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))["outside"]
        self.assertEqual(seen["SteamOS"], "3.9.10 (build 20261217.1)")
        self.assertNotIn("CPython", seen)

    def test_one_issue_per_new_version(self):
        fake = Fake()
        self.run_once(fake)
        fake.tag = "v4.0.1"
        fake.steamos.append(("3.9.11", "20261220.1"))
        self.assertEqual(self.run_once(fake), (0, ["Decky Loader v4.0.1 is out: run the compat checks",
                                                   "SteamOS 3.9.11 (build 20261220.1) is out for the Steam Deck"]))
        self.assertEqual(self.run_once(fake), (0, []))

    def test_cpython_only_when_newer_than_shipped(self):
        fake = Fake()
        fake.python = "3.14.11"
        self.assertEqual(self.run_once(fake), (0, []))
        (self.dir / "state.json").unlink()
        fake.python = "3.14.9"
        self.assertEqual(self.run_once(fake), (0, ["CPython 3.14.11 is out: decky-reloaded ships 3.14.9"]))
        self.assertEqual(self.run_once(fake), (0, []))

    def test_a_source_down_is_reported_once_and_hides_nothing(self):
        fake = Fake()
        self.run_once(fake)
        fake.down.add(outside.STEAMOS)
        fake.tag = "v4.0.1"
        # only the release: one failed run can be the network
        self.assertEqual(self.run_once(fake), (2, ["Decky Loader v4.0.1 is out: run the compat checks"]))
        code, titles = self.run_once(fake)
        self.assertEqual((code, len(titles)), (2, 1))
        self.assertIn("SteamOS: the check fails since", titles[0])
        self.assertEqual(self.run_once(fake), (2, []))
        fake.down.clear()
        self.assertEqual(self.run_once(fake), (0, []))

    def test_plugin_lists_the_loader_could_not_use(self):
        def check(data):
            return outside.plugin_list(None, lambda url, accept: data, "url")

        for data in (HUB, STORE, STORE + [{"name": "bad"}]):
            self.assertEqual(check(data)[0], "ok")
        for data in ([], {}, None, {"schemaVersion": 1, "apps": {}}, {"schemaVersion": 1, "apps": [{"name": "C"}]},
                     [{"name": "A", "versions": [{"name": "1", "hash": "x"}]}], [{"name": "A", "versions": 5}],
                     [{"name": "A", "versions": [{"name": "1", "hash": "ab" * 32, "artifact": "file"}]}]):
            with self.subTest(data=data), self.assertRaises(ValueError):
                check(data)


if __name__ == "__main__":
    unittest.main()
