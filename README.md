# Agent Skills

Two agent skills in the open `SKILL.md` format. They work with Claude Code, Codex, Cursor,
Gemini CLI and other agents that read skills. Both are plain Python 3.10+, use only the
standard library, and are tested.

| Skill | What it does |
|---|---|
| [`browser-recording-to-playwright`](skills/browser-recording-to-playwright) | Turns a Chrome DevTools Recorder export (JSON) into a clean Playwright script in Python or TypeScript. It picks stable selectors, keeps passwords out of the code, handles popups and iframes, and prints each step as it runs. |
| [`retail-customer-service`](skills/retail-customer-service) | Turns your agent into a store attendant that answers from your own catalog, promotions, orders and policies. It imports Shopify, WooCommerce and Nuvemshop product exports, and does the money math (cash discounts, installments, shipping) in code. |

## Install

With the [skills CLI](https://skills.sh):

```bash
npx skills add ramondevmoura/agent-skills
```

Or copy a skill folder into your agent's skills directory. For Claude Code:

```bash
git clone https://github.com/ramondevmoura/agent-skills
cp -r agent-skills/skills/browser-recording-to-playwright ~/.claude/skills/
```

Then ask your agent, for example: *"Turn my Chrome recording login.json into a Playwright
script"* or *"Answer customers for my store using the files in ./my-store"*.

## Quick look

### Chrome recording → Playwright

```text
$ python3 rec2pw.py login.json
✓ Wrote login.py (Python, 6 steps)
  Typed values in the DATA block: username
  Sensitive, not saved: password -> read from REC_PASSWORD

$ python3 login.py
  ✓ 1/6 Open [practice site]/login
  ✓ 5/6 Click button "Login"
  ✓ 6/6 Wait for #flash
✓ Done: 6 steps
```

If Playwright is missing, the generated script offers to install it. On systems that block
`pip install` (PEP 668), it uses a private `.venv-playwright/` folder.

### Retail customer service

```bash
python3 scripts/import_catalog.py products_export.csv --store my-store   # Shopify / WooCommerce / Nuvemshop
python3 scripts/store.py --store my-store search "trail bike" --max-price 3500
python3 scripts/store.py --store my-store quote --item 3 --item 7:2 --local
python3 scripts/store.py --store my-store validate                       # data health check
```

The skill ships with a fictional demo store in `assets/example-store`.

## Development

```bash
python3 -m unittest discover -s tests/retail_customer_service
python3 -m unittest discover -s tests/browser_recording_to_playwright   # end-to-end tests run if Playwright is installed
```

## License

[MIT](LICENSE)
