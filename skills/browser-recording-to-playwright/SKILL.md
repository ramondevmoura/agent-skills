---
name: browser-recording-to-playwright
description: Turn a Chrome DevTools Recorder export (JSON) into a clean, runnable Playwright script in Python or TypeScript. Picks the most stable selector for each step, moves typed values into a data block, keeps passwords and other sensitive values out of the file (environment variables), handles popups, iframes, key combos and navigation waits, and reports fragile selectors. Use when the user has a Chrome Recorder JSON, wants to automate a browser flow they recorded, or wants to turn a manual web routine into a Playwright script or test.
---

# Browser recording to Playwright

Converts a Chrome DevTools Recorder export into a Playwright script, then helps the user
make it reliable. The conversion is done by `scripts/rec2pw.py` (Python 3.10+, standard
library only, no network). Don't hand-write the conversion: run the script, then review
and harden its output.

## 1. Get the recording

If the user doesn't have one yet, explain how to make it (details and tips in
`references/recording-guide.md`):

1. In Chrome, open DevTools (F12) → **Recorder** panel → **Create a new recording**.
2. Do the flow once, slowly, clicking the actual fields and buttons.
3. Stop, then **Export → JSON** and give the file to the agent.

`assets/example-recording.json` is a small example of the format.

**Recordings contain everything typed, including passwords.** Treat the JSON as
sensitive. Never print typed values from it in the chat. After conversion, suggest
deleting the recording or keeping it out of version control.

## 2. Convert (one command)

```bash
python3 scripts/rec2pw.py recording.json                   # writes recording.py next to it
python3 scripts/rec2pw.py recording.json -o flow.spec.ts   # TypeScript @playwright/test
python3 scripts/rec2pw.py recording.json --check           # report only, writes nothing
```

The language follows the output extension (`.py` or `.ts`). Match the user's project.
If nothing hints at a language, use Python. The script never overwrites a file
unless you pass `--force`. Add `--json` for a machine-readable report.

The command prints a short summary. Relay it to the user in plain words:
- **Typed values:** they are now in the `DATA` block at the top of the script.
- **Sensitive, not saved:** the values that were left out, and the environment
  variable each one reads (for example `REC_PASSWORD`).
- **Fragile selector at step N:** steps to check first.
- **Skipped:** steps with no Playwright equivalent, such as network throttling.
- **Run it:** the exact commands to run next.

## 3. Run it

Give the user the commands from the summary, for example:

```bash
export REC_PASSWORD='...'          # the user types the value in their own shell
python3 recording.py --headed      # or: npx playwright test flow.spec.ts --headed
```

Never ask for the sensitive values in chat.

**No Playwright yet?** A Python script handles that itself. Run from a terminal, it
asks `Install it now? About 150 MB will be downloaded. [Y/n]`. When the system Python
refuses installs (PEP 668, as on Ubuntu and Debian), it creates a private
`.venv-playwright/` next to the script and reuses it on later runs. When you, the
agent, run it in a non-interactive shell, ask the user first, then add `--install`.
For TypeScript, give the user `npm i -D @playwright/test && npx playwright install
chromium` and run it once they agree.

The script prints each step as it runs (`✓ 3/12 Click button "Sign in"`). If a step
fails, it stops with the step number, the description and the cause. To fix it, find
`with step(N,` in the file (in TypeScript, the `N/Total` step title) and work on that
step.

## 4. Make it reliable

- **Fragile selectors:** replace them with user-facing locators: `get_by_role` with a
  name, `get_by_label`, `get_by_test_id`, or a stable attribute. The `# alt:` comments
  above each step show the other selectors the recording offered. If you can see the
  page (a browser tool, or HTML the user shares), pick from the real markup. Otherwise
  ask the user what the element says or looks like.
- **Assertions:** a replay that ends without errors proves little. Add one or two checks
  at the end for what the flow must achieve, such as a confirmation message, the final
  URL, or a row in a table.
- **Data:** if the user wants to run the flow for many inputs, turn `DATA` into a
  parameter (a CSV loop or a test per row) instead of copying the script.
- **Waits:** keep Playwright's auto-waiting. Don't add fixed sleeps. Wait for a specific
  element or URL instead.

## Boundaries

- Only automate sites and accounts the user is allowed to automate. Mention the site's
  terms of use if the flow scrapes data or runs at volume.
- Never add code that bypasses CAPTCHAs, bot detection or two-factor authentication. If
  the flow hits one of them, stop there and tell the user that step needs a human, or an
  official API.
- Never write secrets into the script, a test fixture or a commit.
