import binascii
import hashlib
import io
import json
import lzma
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import watch  # noqa: E402

NEEDLES = [
    {"id": "text", "feature": "F", "text": "QuickAccessMenuBrowserView"},
    {"id": "regex", "feature": "F", "regex": r"routePath:[\w$]+\.match"},
]


def make_vz(raw: bytes) -> bytes:
    lc, lp, pb, dict_size = 3, 0, 2, 1 << 20
    filters = [{"id": lzma.FILTER_LZMA1, "dict_size": dict_size, "lc": lc, "lp": lp, "pb": pb}]
    body = lzma.compress(raw, format=lzma.FORMAT_RAW, filters=filters)
    props = bytes([(pb * 5 + lp) * 9 + lc]) + struct.pack("<I", dict_size)
    return b"VZa" + b"\0" * 4 + props + body + struct.pack("<II", binascii.crc32(raw), len(raw)) + b"zv"


def make_ui(esm: bool, extra: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        index = '<script type="module" src="x.js"></script>' if esm else "<script src='sp.js'></script>"
        zf.writestr("steamui/index.html", index)
        body = "QuickAccessMenuBrowserView;routePath:e.match?.path" + ("" if esm else ";webpackChunksteamui")
        zf.writestr("steamui/main.js", body + extra)
        zf.writestr("steamui/image.png", b"\x89PNG")
    return buf.getvalue()


def manifest(file: str, sha: str, vz: bool, version: str = "100", webhelper: str = "webkit.zip.1") -> bytes:
    pkg = f'"zipvz" "{file}" "sha2vz" "{sha}"' if vz else f'"file" "{file}" "sha2" "{sha}"'
    web = f'"webkit_steamrt_steamrt64" {{ "file" "{webhelper}" }}'
    return f'"steamrt64" {{ "version" "{version}" "steamui_websrc_all" {{ {pkg} }} {web} }}'.encode()


class FakeCdn:
    def __init__(self, package: bytes, vz: bool, file: str = "steamui_websrc_all.zip.abc", sha: str | None = None):
        self.files = {"pkg": package}
        self.manifest = manifest(file, sha or hashlib.sha256(package).hexdigest(), vz)
        self.file = file
        self.downloads = 0

    def __call__(self, url: str) -> bytes:
        if url.endswith(self.file):
            self.downloads += 1
            return self.files["pkg"]
        return self.manifest


class ParseVdf(unittest.TestCase):
    def test_nested(self):
        d = watch.parse_vdf('"a" { "b" "1" "c" { "d" "x y" } }')
        self.assertEqual(d, {"a": {"b": "1", "c": {"d": "x y"}}})

    def test_unbalanced(self):
        with self.assertRaises(ValueError):
            watch.parse_vdf('"a" { "b" "1"')
        with self.assertRaises(ValueError):
            watch.parse_vdf('"a" "1" }')

    def test_package_info(self):
        vz = watch.package_info(watch.parse_vdf(manifest("f.vz", "AB", True).decode()))
        self.assertEqual(vz, {"version": "100", "file": "f.vz", "sha256": "AB", "vz": True, "webhelper": "webkit.zip.1"})
        plain = watch.package_info(watch.parse_vdf(manifest("f.zip", "CD", False).decode()))
        self.assertFalse(plain["vz"])
        with self.assertRaises(ValueError):
            watch.package_info({"steamrt64": {"version": "1"}})


class DecodeVz(unittest.TestCase):
    def test_roundtrip(self):
        raw = b"steamui " * 5000
        self.assertEqual(watch.decode_vz(make_vz(raw)), raw)

    def test_bad_crc(self):
        data = bytearray(make_vz(b"hello world"))
        data[-10] ^= 0xFF
        with self.assertRaises(ValueError):
            watch.decode_vz(bytes(data))

    def test_not_vz(self):
        with self.assertRaises(ValueError):
            watch.decode_vz(b"PK\x03\x04" + b"\0" * 30)


class Needles(unittest.TestCase):
    def test_build_detection(self):
        self.assertEqual(watch.ui_build(watch.read_ui(make_ui(esm=True))), "esm")
        self.assertEqual(watch.ui_build(watch.read_ui(make_ui(esm=False))), "webpack")
        with self.assertRaises(ValueError):
            watch.ui_build({"steamui/index.html": "<html>"})

    def test_found(self):
        files = watch.read_ui(make_ui(esm=True))
        self.assertNotIn("steamui/image.png", files)
        results = {r["id"]: r for r in watch.check_needles(files, NEEDLES)}
        self.assertEqual(set(results), {"text", "regex"})
        self.assertTrue(all(r["found"] for r in results.values()))
        self.assertEqual(results["regex"]["file"], "steamui/main.js")

    def test_missing(self):
        files = {"steamui/main.js": "nothing here"}
        results = watch.check_needles(files, NEEDLES)
        self.assertEqual([r["found"] for r in results], [False, False])


class CheckChannel(unittest.TestCase):
    def test_vz_package_then_unchanged(self):
        cdn = FakeCdn(make_vz(make_ui(esm=True)), vz=True)
        result = watch.check_channel("beta", NEEDLES, None, fetcher=cdn)
        self.assertEqual(result["build"], "esm")
        self.assertTrue(all(n["found"] for n in result["needles"]))
        self.assertIsNone(watch.check_channel("beta", NEEDLES, result, fetcher=cdn))
        self.assertEqual(cdn.downloads, 1)

    def test_rechecks_when_needles_change(self):
        cdn = FakeCdn(make_ui(esm=False), vz=False)
        result = watch.check_channel("stable", NEEDLES, None, fetcher=cdn)
        more = NEEDLES + [{"id": "new", "feature": "F", "text": "gone"}]
        again = watch.check_channel("stable", more, result, fetcher=cdn)
        self.assertFalse(again["needles"][-1]["found"])

    def test_rechecks_when_webhelper_changes(self):
        cdn = FakeCdn(make_ui(esm=False), vz=False)
        result = watch.check_channel("stable", NEEDLES, None, fetcher=cdn)
        self.assertEqual(result["webhelper"], "webkit.zip.1")
        cdn.manifest = manifest(cdn.file, hashlib.sha256(cdn.files["pkg"]).hexdigest(), False, webhelper="webkit.zip.2")
        again = watch.check_channel("stable", NEEDLES, result, fetcher=cdn)
        self.assertEqual(again["webhelper"], "webkit.zip.2")
        # a state saved before the web helper was tracked is checked once more to learn it
        del again["webhelper"]
        self.assertIsNotNone(watch.check_channel("stable", NEEDLES, again, fetcher=cdn))

    def test_checksum_mismatch(self):
        cdn = FakeCdn(make_ui(esm=False), vz=False, sha="0" * 64)
        with self.assertRaises(ValueError):
            watch.check_channel("stable", NEEDLES, None, fetcher=cdn)


class Report(unittest.TestCase):
    def result(self, build: str, found: bool = True) -> dict:
        return {"version": "2", "build": build, "needles": [{"id": "a", "feature": "F", "found": found, "file": "x"}]}

    def test_ok(self):
        text, attention = watch.report("stable", self.result("webpack"), {"version": "1", "build": "webpack"})
        self.assertFalse(attention)
        self.assertIn("found in x", text)

    def test_missing_or_build_change_needs_attention(self):
        self.assertTrue(watch.report("beta", self.result("esm", found=False), None)[1])
        text, attention = watch.report("stable", self.result("esm"), {"version": "1", "build": "webpack"})
        self.assertTrue(attention)
        self.assertIn("changed from webpack to esm", text)


    def test_webhelper_change_needs_attention(self):
        result = self.result("webpack") | {"webhelper": "w2"}
        text, attention = watch.report("stable", result, {"version": "1", "build": "webpack", "webhelper": "w1"})
        self.assertTrue(attention)
        self.assertIn("web helper (CEF) changed", text)
        self.assertFalse(watch.report("stable", result, {"version": "1", "build": "webpack", "webhelper": "w2"})[1])
        # no alarm for a state saved before the web helper was tracked
        self.assertFalse(watch.report("stable", result, {"version": "1", "build": "webpack"})[1])


class Lookups(unittest.TestCase):
    GOOD = {
        "format": 1,
        "lookups": {
            "toast-renderer": [
                {"find": "var", "match": {"of": "fn", "includes": "controller:`notification`"}}
            ],
            "route": [
                {
                    "find": "moduleByExport",
                    "match": {"of": "value", "equals": "router-backstack"},
                    "pick": {"of": "fn", "regex": r"routePath:[\w$]+"},
                }
            ],
            "store-tab-count": [{"find": "module", "match": {"keys": ["TabCount"]}, "get": "TabCount"}],
        },
    }

    def test_repo_file_is_valid(self):
        data = json.loads(Path(watch.__file__).with_name("lookups.json").read_text(encoding="utf-8"))
        self.assertEqual(watch.lookups_problems(data), [])

    def test_good(self):
        self.assertEqual(watch.lookups_problems(self.GOOD), [])

    def test_bad(self):
        bad = {
            "format": 1,
            "lookups": {
                "a": [
                    {"find": "eval", "match": {"of": "fn", "includes": "x"}},
                    {"find": "var", "match": {"of": "fn", "includes": "x", "regex": "y"}},
                    {"find": "var", "match": {"of": "fn", "regex": "("}},
                    {"find": "var"},
                ],
                "b": "nope",
            },
        }
        self.assertEqual(len(watch.lookups_problems(bad)), 5)
        self.assertEqual(watch.lookups_problems({"format": 2}), ["not a format 1 lookups file"])

    def test_needles_from_ways(self):
        needles = {n["id"]: n for n in watch.needles_from_lookups(self.GOOD)}
        self.assertEqual(set(needles), {"toast-renderer[0].match", "route[0].match", "route[0].pick"})
        self.assertEqual(needles["route[0].match"]["text"], "router-backstack")
        self.assertIn("regex", needles["route[0].pick"])


class Main(unittest.TestCase):
    def test_exit_codes_and_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            needles = Path(tmp, "needles.json")
            needles.write_text(json.dumps({"needles": NEEDLES}))
            state, rep = Path(tmp, "state.json"), Path(tmp, "report.md")
            lookups = Path(tmp, "lookups.json")
            lookups.write_text(json.dumps({"format": 1, "lookups": {}}))
            args = ["--state", str(state), "--needles", str(needles), "--lookups", str(lookups), "--report", str(rep)]
            good = FakeCdn(make_ui(esm=False), vz=False)
            with mock.patch.object(watch, "fetch", good):
                self.assertEqual(watch.main(args + ["--channels", "stable"]), 0)
            self.assertEqual(json.loads(state.read_text())["stable"]["build"], "webpack")
            # the next stable build switches to ES modules: attention
            esm = FakeCdn(make_ui(esm=True), vz=False, file="steamui_websrc_all.zip.def")
            with mock.patch.object(watch, "fetch", esm):
                self.assertEqual(watch.main(args + ["--channels", "stable"]), 1)
            self.assertIn("changed from webpack to esm", rep.read_text())

            def broken(url):
                raise OSError("offline")

            for reported in (False, True, False):  # only on the second failed run in a row
                rep.unlink(missing_ok=True)
                with mock.patch.object(watch, "fetch", broken):
                    self.assertEqual(watch.main(args + ["--channels", "stable"]), 2)
                self.assertEqual(rep.exists(), reported)
            self.assertEqual(json.loads(state.read_text())["stable"]["build"], "esm")
            # a broken lookups.json is reported and fails the run
            lookups.write_text(json.dumps({"format": 1, "lookups": {"a": [{"find": "eval"}]}}))
            with mock.patch.object(watch, "fetch", esm):
                self.assertEqual(watch.main(args + ["--channels", "stable"]), 2)
            self.assertIn("The loader drops these ways", rep.read_text())

    def test_a_harmless_change_is_not_reported_when_the_other_channel_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, rep = Path(tmp, "state.json"), Path(tmp, "report.md")
            needles = Path(tmp, "needles.json")
            needles.write_text(json.dumps({"needles": NEEDLES}))
            good = FakeCdn(make_ui(esm=True), vz=False)

            def beta_down(url):
                if watch.CHANNELS["beta"] in url:
                    raise OSError("offline")
                return good(url)

            with mock.patch.object(watch, "fetch", beta_down):
                self.assertEqual(watch.main(["--state", str(state), "--needles", str(needles), "--report", str(rep)]), 2)
            self.assertIn("stable", json.loads(state.read_text()))
            self.assertFalse(rep.exists())


if __name__ == "__main__":
    unittest.main()
