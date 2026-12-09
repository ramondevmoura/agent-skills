# Recording guide and how the converter decides

## Making a good recording

- Start the recording on the page where the flow starts. The Recorder adds the
  viewport and the first navigation on its own.
- Click the element itself (the input, the button), not empty space next to it.
  Clicks record the selector of what was under the mouse.
- Type real-looking test data, not the production password if you can avoid it. Every
  value typed is stored in the JSON.
- If the site uses stable test attributes (for example `data-testid` or
  `data-automation`), set it in the Recorder's **Selector attribute** field before
  recording. The converter then ranks that attribute first.
- Record one flow per file. Long recordings are harder to maintain than several short
  ones.

## Selector ranking (best first)

| Score | Kind | Example | Becomes |
|---|---|---|---|
| 100 | test attribute or the recording's selector attribute | `[data-testid="save"]` | `locator(...)` |
| 90 | ARIA role + name | `aria/Save[role="button"]` | `get_by_role("button", name="Save")` |
| 85 | id that looks hand-written | `#email` | `locator("#email")` |
| 80 | name attribute | `[name="q"]` | `locator(...)` |
| 60 | exact text | `text/Sign in` | `get_by_text(..., exact=True)` |
| 55 | ARIA name without role | `aria/Email` | `get_by_label(..., exact=True)` |
| ≤50 | other CSS, with penalties for `nth-child`, deep chains, hashed class names, generated ids | `div > div:nth-child(3)` | `locator(...)` |
| 10–30 | XPath (absolute XPath is lowest) | `xpath//html/body/div[2]` | `locator("xpath=...")` |

Anything below 50 is reported as **fragile**. Ids with long digit runs, hex strings or
framework prefixes (`ember123`, `:r5:`, `mui-42`) count as generated. A shadow DOM chain
uses its last link, because Playwright pierces open shadow roots on its own.

## Step mapping

| Recorder step | Playwright |
|---|---|
| `setViewport` | the first one sets the browser context viewport; later ones call `set_viewport_size` |
| `navigate` | `goto(url)` |
| `click` / `doubleClick` / `hover` | `click()` / `dblclick()` / `hover()`; a secondary button becomes `button="right"` |
| `change` | `fill_field(locator, DATA[...])`: `select_option` for `<select>`, `fill` otherwise |
| `keyDown` / `keyUp` | `keyboard.press("Control+a")`; modifiers held down are combined |
| `scroll` | `scrollTo` on the page or the element |
| `waitForElement` | `wait_for` / `to_have_count` / `to_be_hidden`, depending on `count`, `operator` and `visible` |
| `waitForExpression` | `wait_for_function(expression)` |
| `close` | `close()` |
| `assertedEvents` navigation | `wait_for_url(...)`, matching the URL without its query string |
| new `target` | the previous step is wrapped in `expect_popup()`; if a popup's last step is a click, the script allows that click to close the window |
| `frame: [1, 0]` | `frame_at(page, [1, 0])`: child frames by index |
| `emulateNetworkConditions`, `customStep` | skipped and reported |

## Sensitive values

A typed value is treated as sensitive when the field's name or any of its selectors
matches words such as password, senha, token, secret, OTP, CVV, card number, CPF, CNPJ,
SSN, PIN, IBAN or API key. The value is replaced with `secret("REC_<FIELD>")`, which
reads an environment variable and stops with a clear message if it is missing. The
detection is a heuristic: review the `DATA` block before sharing or committing the
script.
