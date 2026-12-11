import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import repair  # noqa: E402
import watch  # noqa: E402

FILLER = "".join(f"function f{i}(a){{return a+{i}}};" for i in range(400))
BEFORE = 'let NotificationRendererComponent=e=>{const NotificationController=useContext(ToastContext);return render({'
AFTER = 'location:e.location,PopupNotificationGroup:e.group,EnsureVisibleToasts:true})};'
OLD = FILLER + BEFORE + 'controller:"notification",method:' + AFTER + FILLER
NEW = FILLER + FILLER + BEFORE.replace("e=>", "t=>") + "controller:`notification`,method:" + AFTER.replace("e.", "t.") + FILLER

NEEDLE = {"id": "toast-renderer-webpack", "feature": "F", "builds": ["webpack"], "text": 'controller:"notification",method:',
          "lookup": {"id": "toast-renderer", "webpack": {"find": "export", "of": "fn"}}}


class RepairTest(unittest.TestCase):
    def test_carries_a_changed_text_to_the_same_place(self):
        ctx = repair.context({"a.js": OLD}, NEEDLE)
        self.assertEqual(ctx["match"], 'controller:"notification",method:')
        p = repair.propose(ctx, {"b.js": NEW})
        self.assertEqual(p["text"], "controller:`notification`,method:")
        self.assertEqual((p["file"], p["found"]), ("b.js", 1))

    def test_no_guess_when_the_place_is_gone(self):
        ctx = repair.context({"a.js": OLD}, NEEDLE)
        self.assertIsNone(repair.propose(ctx, {"b.js": FILLER * 3}))

    def test_a_proposal_becomes_a_way_once(self):
        ctx = repair.context({"a.js": OLD}, NEEDLE)
        result = {"version": "2", "build": "webpack", "needles": [
            {"id": NEEDLE["id"], "found": False, "context": ctx, "proposal": repair.propose(ctx, {"b.js": NEW})}]}
        proposals = repair.ways(result, [NEEDLE], "stable")
        self.assertEqual(proposals[0]["way"], {"find": "export", "match": {"of": "fn", "includes": "controller:`notification`,method:"},
                                               "builds": ["webpack"]})
        lookups = {"format": 1, "lookups": {}}
        self.assertEqual(len(repair.apply(proposals, lookups)), 1)
        self.assertEqual(repair.apply(proposals, lookups), [])
        self.assertEqual(watch.lookups_problems(lookups), [])

    def test_the_command_writes_lookups_and_a_body(self):
        ctx = repair.context({"a.js": OLD}, NEEDLE)
        result = {"version": "2", "build": "webpack", "needles": [
            {"id": NEEDLE["id"], "found": False, "context": ctx, "proposal": repair.propose(ctx, {"b.js": NEW})}]}
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "p.json").write_text(json.dumps(repair.ways(result, [NEEDLE], "stable")), encoding="utf-8")
            (d / "l.json").write_text('{"format": 1, "lookups": {}}', encoding="utf-8")
            args = ["apply", str(d / "p.json"), str(d / "l.json"), str(d / "body.md")]
            self.assertEqual(repair.main(args), 0)
            self.assertIn("toast-renderer", json.loads((d / "l.json").read_text(encoding="utf-8"))["lookups"])
            self.assertIn("test on a device", (d / "body.md").read_text(encoding="utf-8"))
            self.assertEqual(repair.main(args), 1)


if __name__ == "__main__":
    unittest.main()
