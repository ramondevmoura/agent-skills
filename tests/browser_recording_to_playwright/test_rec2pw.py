"""Tests for rec2pw.py. The end-to-end test runs only where Playwright is installed."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "skills"
sys.path.insert(0, str(ROOT / "browser-recording-to-playwright" / "scripts"))
import rec2pw  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"


def recording() -> dict:
    base = (FIX / "site").resolve().as_uri()
    return json.loads((FIX / "recording.template.json").read_text().replace("{{BASE}}", base))


def convert(rec: dict, lang="python"):
    conv = rec2pw.Converter(rec, lang)
    return conv.run(), conv


class SelectorTests(unittest.TestCase):
    def score(self, sel):
        return rec2pw.parse_selector(sel, None).score

    def test_ranking(self):
        self.assertGreater(self.score('[data-testid="save"]'), self.score('aria/Save[role="button"]'))
        self.assertGreater(self.score('aria/Save[role="button"]'), self.score("#save-button"))
        self.assertGreater(self.score("#save-button"), self.score("div.panel > button"))
        self.assertGreater(self.score("div.panel > button"), self.score("xpath//html/body/div/button"))

    def test_generated_ids_and_nth_child_are_fragile(self):
        self.assertLess(self.score("#ember1234"), 50)
        self.assertLess(self.score("form > div:nth-child(2) > input"), 50)

    def test_aria_role_becomes_get_by_role(self):
        loc = rec2pw.parse_selector(['aria/Sign in[role="button"]'], None)
        self.assertEqual(rec2pw.render_loc(loc, "page", "python"),
                         'page.get_by_role("button", name="Sign in", exact=True)')
        self.assertEqual(rec2pw.render_loc(loc, "page", "ts"),
                         'page.getByRole("button", { name: "Sign in", exact: true })')

    def test_icon_glyphs_and_spaces_relax_exact_match(self):
        loc = rec2pw.parse_selector('aria/\uf090 Login [role="button"]', None)
        self.assertEqual(rec2pw.render_loc(loc, "page", "python"),
                         'page.get_by_role("button", name="Login", exact=False)')

    def test_shadow_chain_uses_last_link(self):
        loc = rec2pw.parse_selector(["my-app", "#inner"], None)
        self.assertEqual(loc.args, ("#inner",))

    def test_custom_selector_attribute_wins(self):
        self.assertEqual(rec2pw.parse_selector("[data-automation=go]", "data-automation").score, 100)


class ConversionTests(unittest.TestCase):
    def test_sensitive_value_never_written(self):
        for lang in ("python", "ts"):
            script, conv = convert(recording(), lang)
            self.assertNotIn("hunter2", script)
            self.assertIn('secret("REC_PASSWORD")', script)
            self.assertEqual(conv.report["sensitive_fields"][0]["env"], "REC_PASSWORD")

    def test_typed_values_go_to_data_block(self):
        script, conv = convert(recording())
        self.assertIn('"email": "ana@example.com"', script)
        self.assertIn('fill_field(page.locator("#email"), DATA["email"])', script)

    def test_key_combo(self):
        script, _ = convert(recording())
        self.assertIn('page.keyboard.press("Control+a")', script)

    def test_popup_frame_and_report(self):
        script, conv = convert(recording())
        self.assertIn("with page.expect_popup() as popup_info:", script)
        self.assertIn("frame_at(page, [0])", script)
        self.assertEqual(conv.report["popups"], 1)
        self.assertEqual([f["selector"] for f in conv.report["fragile"]], ["#ember1234"])
        self.assertEqual(conv.report["skipped"][0]["type"], "emulateNetworkConditions")

    def test_navigation_wait_ignores_query(self):
        script, _ = convert(recording())
        self.assertIn("done\\\\.html\"))", script)
        self.assertNotIn("country=BR\"))", script)

    def test_generated_python_compiles(self):
        script, _ = convert(recording())
        compile(script, "flow.py", "exec")

    def test_rejects_non_recording(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write('{"foo": 1}')
        with self.assertRaises(rec2pw.UserError):
            rec2pw.load(Path(f.name))


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.rec = self.dir / "Recording 12-9-2026 at 3.00 PM.json"
        self.rec.write_text(json.dumps(recording()))

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args):
        import contextlib, io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rec2pw.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def test_one_command_writes_file_next_to_recording(self):
        code, out, _ = self.cli(self.rec)
        self.assertEqual(code, 0)
        target = self.dir / "recording_12_9_2026_at_3_00_pm.py"
        self.assertTrue(target.exists())
        self.assertIn("export REC_PASSWORD='...'", out)
        self.assertIn(f"python3 {target} --headed", out)

    def test_language_from_extension_and_no_silent_overwrite(self):
        out_file = self.dir / "flow.spec.ts"
        self.assertEqual(self.cli(self.rec, "-o", out_file)[0], 0)
        self.assertIn("@playwright/test", out_file.read_text())
        code, _, err = self.cli(self.rec, "-o", out_file)
        self.assertEqual(code, 2)
        self.assertIn("--force", err)

    def test_check_writes_nothing(self):
        code, out, _ = self.cli(self.rec, "--check")
        self.assertEqual(code, 0)
        self.assertIn("Fragile selector", out)
        self.assertEqual(list(self.dir.glob("*.py")), [])

    def test_script_export_gets_a_clear_message(self):
        bad = self.dir / "recording.js"
        bad.write_text("const puppeteer = require('puppeteer');")
        code, _, err = self.cli(bad)
        self.assertEqual(code, 2)
        self.assertIn("Export -> JSON", err)


@unittest.skipUnless(importlib.util.find_spec("playwright"), "Playwright not installed")
class EndToEndTests(unittest.TestCase):
    def test_generated_script_replays_the_flow(self):
        from playwright.sync_api import sync_playwright
        script, _ = convert(recording())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flow.py"
            path.write_text(script)
            spec = importlib.util.spec_from_file_location("flow", path)
            flow = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(flow)
            os.environ["REC_PASSWORD"] = "hunter2"
            with sync_playwright() as p:
                browser = p.chromium.launch()
                page = browser.new_context().new_page()
                flow.run(page)
                self.assertEqual(page.locator("#welcome").inner_text(), "Welcome ana@example.com from BR")
                self.assertEqual(page.frames[1].locator("button").inner_text(), "frame clicked")
                self.assertEqual(page.locator("#ember1234").inner_text(), "ember clicked")
                self.assertEqual(len(page.context.pages), 1)  # popup closed itself
                browser.close()

    def test_failure_names_the_step_and_missing_env_is_listed(self):
        from playwright.sync_api import sync_playwright
        rec = recording()
        rec["steps"][16]["selectors"] = [["#does-not-exist"]]
        rec["timeout"] = 1500
        script, _ = convert(rec)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flow.py"
            path.write_text(script)
            spec = importlib.util.spec_from_file_location("flow2", path)
            flow = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(flow)
            os.environ.pop("REC_PASSWORD", None)
            with self.assertRaises(SystemExit) as missing:
                flow.check_env()
            self.assertIn("export REC_PASSWORD", str(missing.exception.code))
            os.environ["REC_PASSWORD"] = "hunter2"
            with sync_playwright() as p:
                browser = p.chromium.launch()
                with self.assertRaises(flow.StepFailed) as failed:
                    flow.run(browser.new_context().new_page())
                browser.close()
        self.assertIn("Step 13/13 failed: Click #does-not-exist", str(failed.exception))
        self.assertIn("with step(13,", str(failed.exception))


if __name__ == "__main__":
    unittest.main()
