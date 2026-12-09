#!/usr/bin/env python3
"""Turn a Chrome DevTools Recorder export (JSON) into a Playwright script.

Standard library only: nothing to install to convert. No network access.

  python3 rec2pw.py recording.json                  # writes recording.py next to it
  python3 rec2pw.py recording.json -o flow.spec.ts  # TypeScript (@playwright/test)
  python3 rec2pw.py recording.json --check          # report only, writes nothing
  add --json for a machine-readable report

What it does:
- picks the most stable locator the recording offers (test ids > ARIA role+name >
  stable ids > name attribute > text > CSS > XPath) and keeps the others as comments;
- moves typed values into a DATA block; values of fields that look sensitive
  (password, token, card, CPF...) are never written: they come from environment variables;
- handles popups/new tabs, iframes, key combinations, navigation waits and waits;
- the generated script prints each step as it runs and, on failure, says which step.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

SENSITIVE = re.compile(
    r"pass(word|wd)?|senha|pwd|token|secret|otp|2fa|mfa|cvv|cvc|card.?number|cart[aã]o|"
    r"\bcpf\b|\bcnpj\b|\bssn\b|\bpin\b|iban|routing|account.?number|api.?key",
    re.IGNORECASE,
)
MODIFIERS = {"Control", "Shift", "Alt", "Meta"}
TEST_ATTR = re.compile(r"\[(data-testid|data-test-id|data-test|data-qa|data-cy)=", re.IGNORECASE)
GENERATED_ID = re.compile(r"\d{3,}|[0-9a-f]{8,}|^:r|__|ember\d|^react-|^mui-|^radix-", re.IGNORECASE)
HASHED_CLASS = re.compile(r"\.[A-Za-z_-]*[_-][A-Za-z0-9]{5,}\b|\.css-[a-z0-9]+|\.sc-[A-Za-z]+")
ICON_GLYPHS = re.compile("[\ue000-\uf8ff]")
PY_RUNTIME_PATH = Path(__file__).resolve().parent / "runtime_template.txt"


class UserError(Exception):
    """A problem the user can fix; printed without a traceback."""


# ---------- locators ----------

@dataclass
class Loc:
    kind: str  # role | text | label | css | xpath
    args: tuple
    score: int
    source: str  # selector as recorded
    note: str = ""


def clean_name(name: str) -> tuple[str, bool]:
    """Drop icon-font glyphs and edge whitespace from an accessible name.

    Returns (name, exact): exact matching is kept only if nothing had to be removed.
    """
    cleaned = re.sub(r"\s+", " ", ICON_GLYPHS.sub("", name)).strip()
    return cleaned, cleaned == name


def parse_selector(sel, custom_attr: str | None) -> Loc:
    chain = sel if isinstance(sel, list) else [sel]
    raw = chain[-1]  # Playwright pierces open shadow roots, so the last link is enough
    note = "shadow DOM chain" if len(chain) > 1 else ""
    if raw.startswith("aria/"):
        body = raw[5:]
        m = re.match(r'^(.*)\[role="([^"]+)"\]$', body)
        if m:
            name, exact = clean_name(m.group(1))
            return Loc("role", (m.group(2), name, exact), 90, raw, note)
        name, exact = clean_name(body)
        return Loc("label", (name, exact), 55, raw, note)
    if raw.startswith("text/"):
        name, exact = clean_name(raw[5:])
        return Loc("text", (name, exact), 60, raw, note)
    if raw.startswith("xpath/"):
        path = raw[6:]
        return Loc("xpath", (path,), 10 if path.startswith("/html") else 30, raw, note)
    css, penalty = raw, 0
    if raw.startswith("pierce/"):
        css, penalty = raw[7:], 5
    if TEST_ATTR.search(css) or (custom_attr and f"[{custom_attr}=" in css):
        score = 100
    elif re.fullmatch(r"#[\w-]+", css):
        score = 45 if GENERATED_ID.search(css[1:]) else 85
    elif re.search(r"\[name=", css) and " " not in css:
        score = 80
    else:
        score = 50
        if re.search(r":nth-(child|of-type)", css):
            score -= 25
        if css.count(">") + css.count(" ") > 3:
            score -= 10
        if HASHED_CLASS.search(css):
            score -= 15
        id_match = re.search(r"#([\w-]+)", css)
        if id_match and GENERATED_ID.search(id_match.group(1)):
            score -= 15
    return Loc("css", (css,), score - penalty, raw, note)


def best_locator(step: dict, custom_attr: str | None) -> tuple[Loc, list[Loc]]:
    locs = [parse_selector(s, custom_attr) for s in step.get("selectors", [])]
    if not locs:
        raise UserError(f"a '{step.get('type')}' step has no selectors; the recording looks damaged")
    locs.sort(key=lambda l: -l.score)
    return locs[0], locs[1:]


def q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def render_loc(loc: Loc, scope: str, lang: str) -> str:
    k, a = loc.kind, loc.args
    if lang == "python":
        return {
            "role": lambda: f"{scope}.get_by_role({q(a[0])}, name={q(a[1])}, exact={a[2]})",
            "text": lambda: f"{scope}.get_by_text({q(a[0])}, exact={a[1]})",
            "label": lambda: f"{scope}.get_by_label({q(a[0])}, exact={a[1]})",
            "css": lambda: f"{scope}.locator({q(a[0])})",
            "xpath": lambda: f"{scope}.locator({q('xpath=' + a[0])})",
        }[k]()
    return {
        "role": lambda: f"{scope}.getByRole({q(a[0])}, {{ name: {q(a[1])}, exact: {str(a[2]).lower()} }})",
        "text": lambda: f"{scope}.getByText({q(a[0])}, {{ exact: {str(a[1]).lower()} }})",
        "label": lambda: f"{scope}.getByLabel({q(a[0])}, {{ exact: {str(a[1]).lower()} }})",
        "css": lambda: f"{scope}.locator({q(a[0])})",
        "xpath": lambda: f"{scope}.locator({q('xpath=' + a[0])})",
    }[k]()


def describe_loc(loc: Loc) -> str:
    """Short human description of the target, for progress messages."""
    if loc.kind == "role":
        return f'{loc.args[0]} "{loc.args[1]}"'
    if loc.kind in ("text", "label"):
        return f'"{loc.args[0]}"'
    text = loc.args[0]
    return text if len(text) <= 40 else text[:37] + "..."


# ---------- conversion ----------

@dataclass
class Block:
    page_var: str
    lines: list[str]
    step_type: str
    desc: str


@dataclass
class Converter:
    rec: dict
    lang: str
    blocks: list[Block] = field(default_factory=list)
    data: dict = field(default_factory=dict)  # name -> (value or None, env var or None)
    targets: dict = field(default_factory=lambda: {"main": "page"})
    viewport: dict | None = None
    held: list = field(default_factory=list)
    report: dict = field(default_factory=lambda: {
        "fragile": [], "sensitive_fields": [], "skipped": [], "popups": 0, "frames": 0, "steps": 0})

    @property
    def py(self) -> bool:
        return self.lang == "python"

    def aw(self) -> str:
        return "" if self.py else "await "

    def end(self) -> str:
        return "" if self.py else ";"

    def next_number(self) -> int:
        return len(self.blocks) + 1

    def field_name(self, loc: Loc) -> str:
        if loc.kind == "css":
            m = re.search(r"#([\w-]+)|\[name=['\"]?([\w-]+)|\[(?:data-[\w-]+)=['\"]?([\w-]+)", loc.args[0])
            base = next((g for g in m.groups() if g), None) if m else None
        elif loc.kind == "xpath":
            base = None
        else:
            base = loc.args[1] if loc.kind == "role" else loc.args[0]
        base = base or f"field_{len(self.data) + 1}"
        base = unicodedata.normalize("NFKD", base).encode("ascii", "ignore").decode()
        name = re.sub(r"[^a-z0-9]+", "_", base.lower()).strip("_")[:30] or f"field_{len(self.data) + 1}"
        if name[0].isdigit():
            name = f"f_{name}"
        unique, n = name, 2
        while unique in self.data:
            unique, n = f"{name}_{n}", n + 1
        return unique

    @staticmethod
    def is_sensitive(step: dict, name: str) -> bool:
        texts = [name] + [json.dumps(s) for s in step.get("selectors", [])]
        return any(SENSITIVE.search(t) for t in texts)

    def scope(self, step: dict, page_var: str) -> str:
        frame = step.get("frame") or []
        if not frame:
            return page_var
        self.report["frames"] += 1
        return f"frame_at({page_var}, {list(frame)})" if self.py else f"frameAt({page_var}, {json.dumps(frame)})"

    def page_for(self, step: dict, index: int) -> str:
        target = step.get("target", "main")
        if target in self.targets:
            return self.targets[target]
        # A new target: the previous step opened it (a popup or a new tab).
        var = f"page{len(self.targets) + 1}"
        self.targets[target] = var
        self.report["popups"] += 1
        if self.blocks:
            prev = self.blocks[-1]
            opener = prev.page_var
            if self.py:
                prev.lines = [f"with {opener}.expect_popup() as popup_info:", *["    " + l for l in prev.lines],
                              f"{var} = popup_info.value", f"{var}.wait_for_load_state()"]
            else:
                prev.lines = [f"const {var}Promise = {opener}.waitForEvent('popup');", *prev.lines,
                              f"{var} = await {var}Promise;", f"await {var}.waitForLoadState();"]
            prev.desc += " (opens a new window)"
        else:
            self.report["skipped"].append({"step": index + 1, "reason": f"first step runs on unknown target {target}"})
        return var

    def emit(self, page_var: str, lines: list[str], step_type: str, desc: str) -> None:
        self.blocks.append(Block(page_var, lines, step_type, desc))

    def allow_close_on_last_popup_click(self) -> None:
        """A popup's last click often closes it (window.close); don't fail on that."""
        for var in set(self.targets.values()) - {"page"}:
            mine = [b for b in self.blocks if b.page_var == var]
            if not mine or mine[-1].step_type != "click":
                continue
            block = mine[-1]
            last = block.lines[-1]
            if self.py:
                block.lines[-1:] = ["try:", f"    {last}",
                                    "except PlaywrightError:  # the click may close this window",
                                    f"    if not {var}.is_closed():", "        raise"]
            else:
                block.lines[-1] = last.rstrip(";") + f".catch((e) => {{ if (!{var}.isClosed()) throw e; }});"

    def locator(self, step: dict, page_var: str) -> tuple[str, list[str], Loc]:
        best, rest = best_locator(step, self.rec.get("selectorAttribute"))
        expr = render_loc(best, self.scope(step, page_var), self.lang)
        c = "#" if self.py else "//"
        comments = [f"{c} alt: {l.source}" for l in rest[:3]]
        if best.score < 50:
            self.report["fragile"].append({"step": self.next_number(), "selector": best.source, "score": best.score})
            comments.insert(0, f"{c} FRAGILE selector (score {best.score}): check it on the live page")
        return expr, comments, best

    def wait_after(self, step: dict, page_var: str) -> list[str]:
        out = []
        for ev in step.get("assertedEvents") or []:
            if ev.get("type") == "navigation" and ev.get("url"):
                pattern = "^" + re.escape(re.split(r"[?#]", ev["url"])[0])
                out.append(f"{page_var}.wait_for_url(re.compile({q(pattern)}))" if self.py
                           else f"await {page_var}.waitForURL(new RegExp({q(pattern)}));")
        return out

    def opts(self, step: dict, extra: dict | None = None) -> str:
        o = {k: v for k, v in (extra or {}).items() if v}
        if step.get("timeout"):
            o["timeout"] = step["timeout"]
        if not o:
            return ""
        if self.py:
            return ", ".join(f"{k}={q(v) if isinstance(v, str) else v}" for k, v in o.items())
        return "{ " + ", ".join(f"{k}: {q(v) if isinstance(v, str) else v}" for k, v in o.items()) + " }"

    def convert_step(self, i: int, step: dict) -> None:
        t = step.get("type")
        aw, end = self.aw(), self.end()
        if t == "setViewport":
            vp = {"width": step["width"], "height": step["height"]}
            if self.viewport is None:
                self.viewport = vp
                return
            page_var = self.page_for(step, i)
            call = "set_viewport_size" if self.py else "setViewportSize"
            self.emit(page_var, [f"{aw}{page_var}.{call}({json.dumps(vp)}){end}"], t, "Resize the window")
            return
        if t in ("emulateNetworkConditions", "customStep"):
            self.report["skipped"].append({"step": i + 1, "type": t, "reason": "no portable Playwright equivalent"})
            return
        if t == "keyUp":
            if step.get("key") in self.held:
                self.held.remove(step["key"])
            return
        if t == "keyDown" and step.get("key") in MODIFIERS:
            self.held.append(step["key"])
            return

        page_var = self.page_for(step, i)
        lines: list[str] = []
        if t == "navigate":
            lines.append(f"{aw}{page_var}.goto({q(step['url'])}){end}")
            desc = f"Open {step['url']}"
        elif t in ("click", "doubleClick", "hover"):
            expr, comments, best = self.locator(step, page_var)
            button = {"secondary": "right", "auxiliary": "middle"}.get(step.get("button", ""))
            method = {"click": "click", "doubleClick": "dblclick", "hover": "hover"}[t]
            lines += comments + [f"{aw}{expr}.{method}({self.opts(step, {'button': button})}){end}"]
            verb = {"click": "Click", "doubleClick": "Double-click", "hover": "Hover over"}[t]
            desc = f"{verb} {describe_loc(best)}"
        elif t == "change":
            expr, comments, best = self.locator(step, page_var)
            name = self.field_name(best)
            if self.is_sensitive(step, name):
                env = f"REC_{name.upper()}"
                self.data[name] = (None, env)
                self.report["sensitive_fields"].append({"step": self.next_number(), "field": name, "env": env})
            else:
                self.data[name] = (step.get("value", ""), None)
            call = "fill_field" if self.py else "fillField"
            lines += comments + [f"{aw}{call}({expr}, DATA[{q(name)}]){end}"]
            desc = f"Fill {describe_loc(best)} with DATA[{q(name)}]"
        elif t == "keyDown":
            combo = "+".join(self.held + [step["key"]])
            lines.append(f"{aw}{page_var}.keyboard.press({q(combo)}){end}")
            desc = f"Press {combo}"
        elif t == "scroll":
            x, y = step.get("x", 0), step.get("y", 0)
            if step.get("selectors"):
                expr, comments, best = self.locator(step, page_var)
                lines += comments + [f"{aw}{expr}.evaluate({q('(el, [x, y]) => el.scrollTo(x, y)')}, [{x}, {y}]){end}"]
                desc = f"Scroll {describe_loc(best)}"
            else:
                lines.append(f"{aw}{self.scope(step, page_var)}.evaluate({q(f'window.scrollTo({x}, {y})')}){end}")
                desc = "Scroll the page"
        elif t == "waitForElement":
            expr, comments, best = self.locator(step, page_var)
            count, op = step.get("count", 1), step.get("operator", ">=")
            lines += comments
            if step.get("visible") is False:
                lines.append(f"{aw}expect({expr}).{'to_be_hidden' if self.py else 'toBeHidden'}(){end}")
            elif op == "==":
                lines.append(f"{aw}expect({expr}).{'to_have_count' if self.py else 'toHaveCount'}({count}){end}")
            elif op == ">=":
                lines.append(f"{aw}{expr}.nth({count - 1}).{'wait_for' if self.py else 'waitFor'}(){end}")
            else:  # "<="
                lines.append(f"assert {expr}.count() <= {count}" if self.py
                             else f"expect(await {expr}.count()).toBeLessThanOrEqual({count});")
            desc = f"Wait for {describe_loc(best)}"
        elif t == "waitForExpression":
            call = "wait_for_function" if self.py else "waitForFunction"
            lines.append(f"{aw}{self.scope(step, page_var)}.{call}({q(step['expression'])}){end}")
            desc = "Wait for a page condition"
        elif t == "close":
            lines.append(f"{aw}{page_var}.close(){end}")
            desc = "Close the window"
        else:
            self.report["skipped"].append({"step": i + 1, "type": t, "reason": "unknown step type"})
            return
        lines += self.wait_after(step, page_var)
        self.emit(page_var, lines, t, desc)

    def run(self) -> str:
        steps = self.rec.get("steps", [])
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                raise UserError(f"step {i + 1} is not an object; the recording looks damaged")
            self.convert_step(i, step)
        self.allow_close_on_last_popup_click()
        self.report["steps"] = len(self.blocks)
        return self.render_python() if self.py else self.render_ts()

    # ---------- output ----------

    def env_vars(self) -> list[str]:
        return [env for _, env in self.data.values() if env]

    def data_lines(self, indent: str) -> list[str]:
        out = []
        for name, (value, env) in self.data.items():
            key = q(name) if self.py else name
            if env:
                c = "#" if self.py else "//"
                out.append(f"{indent}{key}: secret({q(env)}),  {c} sensitive: never stored in this file")
            else:
                out.append(f"{indent}{key}: {q(value)},")
        return out

    def render_python(self) -> str:
        title = self.rec.get("title", "recording")
        total = len(self.blocks)
        body: list[str] = []
        for n, b in enumerate(self.blocks, 1):
            body.append(f"with step({n}, {q(b.desc)}):")
            body += ["    " + line for line in b.lines]
        timeout = self.rec.get("timeout")
        vp = self.viewport or {"width": 1280, "height": 720}
        runtime = (PY_RUNTIME_PATH.read_text(encoding="utf-8").replace("__TITLE__", q(title))
                   .replace("__TOTAL__", str(total))
                   .replace("__REQUIRED_ENV__", json.dumps(self.env_vars()))
                   .replace("__VIEWPORT__", json.dumps(vp)))
        run_fn = [
            "def run(page: Page) -> None:",
            "    check_env()",
            "    DATA = {",
            *self.data_lines("        "),
            "    }",
            *([f"    page.set_default_timeout({timeout})"] if timeout else []),
            *(["    " + line for line in body] or ["    pass"]),
        ]
        head, tail = runtime.split("# __RUN__\n")
        return head + "\n".join(run_fn) + "\n" + tail

    def render_ts(self) -> str:
        title = self.rec.get("title", "recording")
        total = len(self.blocks)
        popup_vars = sorted(set(self.targets.values()) - {"page"})
        body: list[str] = []
        for n, b in enumerate(self.blocks, 1):
            body.append(f"await test.step({q(f'{n}/{total} {b.desc}')}, async () => {{")
            body += ["  " + line for line in b.lines]
            body.append("});")
        timeout = self.rec.get("timeout")
        vp = self.viewport or {"width": 1280, "height": 720}
        return "\n".join([
            f"// Playwright test generated from the Chrome recording {q(title)}.",
            "// Run:   npx playwright test THIS_FILE --headed",
            "// Needs: npm i -D @playwright/test && npx playwright install chromium",
            "// Before relying on it: check steps marked FRAGILE and add a final check.",
            "import { test, expect, type Frame, type Locator, type Page } from '@playwright/test';",
            "",
            f"const REQUIRED_ENV: string[] = {json.dumps(self.env_vars())}; // sensitive values, never stored here",
            "",
            "function secret(name: string): string {",
            "  return process.env[name] as string;",
            "}",
            "",
            "async function fillField(locator: Locator, value: string): Promise<void> {",
            "  if ((await locator.evaluate((el) => el.tagName)) === 'SELECT') await locator.selectOption(value);",
            "  else await locator.fill(value);",
            "}",
            "",
            "function frameAt(page: Page, path: number[]): Frame {",
            "  let frame = page.mainFrame();",
            "  for (const index of path) frame = frame.childFrames()[index];",
            "  return frame;",
            "}",
            "",
            f"test.use({{ viewport: {json.dumps(vp)} }});",
            "",
            f"test({q(title)}, async ({{ page }}) => {{",
            "  const missing = REQUIRED_ENV.filter((name) => process.env[name] === undefined);",
            "  if (missing.length) {",
            "    throw new Error('Set these environment variables first (sensitive values are not stored here): '"
            " + missing.join(', '));",
            "  }",
            *([f"  let {', '.join(f'{v}!: Page' for v in popup_vars)};"] if popup_vars else []),
            "  const DATA = {",
            *self.data_lines("    "),
            "  };",
            *([f"  page.setDefaultTimeout({timeout});"] if timeout else []),
            *["  " + line for line in body],
            "});",
            "",
        ])


# ---------- command line ----------

def load(path: Path) -> dict:
    if not path.is_file():
        raise UserError(f"file not found: {path}")
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        rec = json.loads(text)
    except json.JSONDecodeError:
        if re.search(r"puppeteer|require\(|import .* from", text):
            raise UserError("this is a script export, not JSON. In Chrome's Recorder panel use "
                            "Export -> JSON, then run this again on the .json file.")
        raise UserError(f"{path.name} is not valid JSON. Export the recording again with Export -> JSON.")
    if not isinstance(rec, dict) or not isinstance(rec.get("steps"), list):
        raise UserError(f"{path.name} is not a Chrome Recorder export (it has no 'steps' list).")
    return rec


def default_output(recording: Path, lang: str) -> Path:
    stem = unicodedata.normalize("NFKD", recording.stem).encode("ascii", "ignore").decode()
    stem = re.sub(r"[^a-zA-Z0-9]+", "_", stem).strip("_").lower() or "flow"
    if stem[0].isdigit():
        stem = f"flow_{stem}"
    return recording.with_name(stem + (".py" if lang == "python" else ".spec.ts"))


def summary(conv: Converter, out: Path | None) -> str:
    r = conv.report
    lines = []
    lang_name = "Python" if conv.py else "TypeScript"
    if out:
        lines.append(f"✓ Wrote {out} ({lang_name}, {r['steps']} steps)")
    else:
        lines.append(f"Recording check: {r['steps']} steps would be generated")
    plain = [k for k, (v, env) in conv.data.items() if not env]
    if plain:
        lines.append(f"  Typed values in the DATA block: {', '.join(plain)}")
    for s in r["sensitive_fields"]:
        lines.append(f"  Sensitive, not saved: {s['field']} -> read from {s['env']}")
    for f in r["fragile"]:
        lines.append(f"  ⚠ Fragile selector at step {f['step']}: {f['selector']} (check it on the live page)")
    for s in r["skipped"]:
        lines.append(f"  Skipped recording step {s['step']}: {s.get('type', '')} ({s['reason']})")
    if r["popups"]:
        lines.append(f"  Handles {r['popups']} popup/new window(s)")
    if out:
        lines += ["", "Run it:"]
        lines += [f"  export {env}='...'" for env in conv.env_vars()]
        if conv.py:
            lines += [f"  python3 {out} --headed",
                      "First time? pip install playwright && playwright install chromium"]
        else:
            lines += [f"  npx playwright test {out} --headed",
                      "First time? npm i -D @playwright/test && npx playwright install chromium"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("convert", "analyze"):  # older spelling still works
        if argv[0] == "analyze":
            argv.append("--check")
        argv = argv[1:]
    ap = argparse.ArgumentParser(prog="rec2pw.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording", type=Path, help="the JSON exported from Chrome's Recorder panel")
    ap.add_argument("-o", "--out", help="output file; .py = Python, .ts = TypeScript; '-' = print it")
    ap.add_argument("--lang", choices=["python", "ts"], help="force the language (default: from -o, else python)")
    ap.add_argument("--check", action="store_true", help="only report what would be generated")
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    ap.add_argument("--force", action="store_true", help="overwrite the output file if it exists")
    args = ap.parse_args(argv)

    try:
        lang = args.lang or ("ts" if args.out and args.out.endswith(".ts") else "python")
        rec = load(args.recording)
        conv = Converter(rec, lang)
        script = conv.run()
        out = None
        if not args.check:
            if args.out == "-":
                sys.stdout.write(script)
                return 0
            out = Path(args.out) if args.out else default_output(args.recording, lang)
            if out.exists() and not args.force:
                raise UserError(f"{out} already exists. Use --force to overwrite it, or -o to pick another name.")
            out.write_text(script, encoding="utf-8")
    except UserError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2
    if args.json:
        plain = [k for k, (v, env) in conv.data.items() if not env]
        json.dump({"output": str(out) if out else None, "language": lang, "title": rec.get("title"),
                   **conv.report, "data_fields": plain}, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
    else:
        print(summary(conv, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
