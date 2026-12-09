# Store folder format

All files are UTF-8. CSVs have a header row, and their columns can be in any order. Extra
columns are ignored. Money values use a dot for decimals with no thousands separator
(`1290.00`). Dates are ISO (`2026-12-31`).

## store.json

```json
{
  "store_name": "Pedal Certo Bicicletas",
  "assistant_name": "Duda",
  "language": "pt-BR (mirror the customer's language)",
  "tone": "Friendly and informal but professional.",
  "sells": "Bicycles only.",
  "out_of_scope": ["helmets", "repairs"],
  "out_of_scope_reply": "Say we sell only bicycles and suggest a specialized shop.",
  "human_contact": "WhatsApp (11) 90000-0000, Mon-Sat 9h-18h",
  "currency": {"symbol": "R$", "thousands": ".", "decimal": ","},
  "cash_discount": {"label": "PIX", "percent": 5, "stacks_with_promotions": false},
  "installments": {"max": 10, "tiers": [{"up_to": 3, "min_value": 50}, {"up_to": 10, "min_value": 100}]},
  "mixed_payment_above": 1500,
  "shipping": {"local_label": "city of São Paulo", "free_above": 800, "local_fee": 30,
               "other_regions": "freight quoted by the team"}
}
```

Every key is optional. Leave out a rule block (`cash_discount`, `installments`,
`shipping`, `mixed_payment_above`) and that rule is turned off.

- `cash_discount`: percent off for cash/PIX/bank transfer. When `stacks_with_promotions` is
  false, an item on promotion does not get the extra discount.
- `installments.tiers`: the minimum value of each installment, by number of installments.
  With the tiers above, 3x needs installments of at least 50 and 4x–10x need at least 100.
  The script picks the largest number of installments that respects the minimum.
- `shipping`: a flat local fee, free above `free_above`. Other regions get the
  `other_regions` text.

## products.csv

| column | required | notes |
|---|---|---|
| `id` | yes | unique |
| `name` | yes | |
| `category` | yes | free text, used by `--category` and to pick alternatives |
| `price` | yes | list price |
| `stock` | yes | integer; blank = not tracked (always available) |
| `status` | yes | `active`, `coming_soon` or `discontinued` |
| `description` | no | searched along with the name |
| `specs` | no | JSON object as text (variant options go here) |
| `group` | no | same value for all variants of one product (size/color) |

## promotions.csv

`product_id, discount_percent, description, active` (`active` is `1`/`true`/`yes`), plus an
optional `promo_price`. When `promo_price` is set, it is used as the exact sale price, and
`discount_percent` is only shown to the customer. If a product has several active
promotions, the biggest discount wins. `description` is the
campaign name shown to customers.

## orders.csv and order_items.csv

`orders.csv`: `id, customer_email, customer_phone, date, status, total` plus optional
`payment_method, tracking_code, estimated_delivery, notes`. `status` is free text, for
example `pending`, `confirmed`, `shipped`, `delivered` or `cancelled`.

`order_items.csv`: `order_id, product_id, quantity`.

An order lookup needs the order id plus the matching e-mail, or a phone number whose last 8
digits match. If they don't match, the script returns the same `found: false` answer whether
or not the order exists.

## Importing from Shopify, WooCommerce or Nuvemshop

`scripts/import_catalog.py` reads a platform's product export and writes `products.csv` and
`promotions.csv`. Column names are matched without regard to case or accents. Comma and
semicolon separators, and UTF-8 and Windows-1252 encodings, are detected automatically.

| Platform | What it reads |
|---|---|
| Shopify | `URL handle` (or `Handle`), `Title`, `Description`, `Status`, `Option1-3 name/value`, `SKU`, `Price`, `Compare-at price`, `Inventory quantity` |
| WooCommerce | `Type`, `SKU`, `Name`, `Published`, `Regular price`, `Sale price` + sale dates, `Stock`, `In stock?`, `Categories`, `Parent`, `Attribute N name/value(s)` |
| Nuvemshop | `Identificador URL`, `Nome`, `Categorias`, `Nome/Valor da variação 1-3`, `Preço`, `Preço promocional`, `Estoque` (`-` = unlimited), `SKU`, `Exibir na loja` |

Only the first category of each product is kept. A Shopify store with several locations
exports no inventory quantity, so its stock comes out as not tracked.

## policies.md

Plain Markdown, written for people: hours, address, payment, shipping, returns, warranty,
privacy. The agent reads all of it and answers policy questions only from it, so put every
rule customers ask about in this file.
