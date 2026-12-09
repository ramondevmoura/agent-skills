#!/usr/bin/env python3
"""Convert a Shopify, WooCommerce or Nuvemshop product export into the skill's format.

Standard library only. Reads one CSV file and writes products.csv and promotions.csv
into the store folder. It also writes a store.json skeleton if the folder has none.
No network access.

Usage:
  python3 import_catalog.py --store <store-dir> <export.csv> [--platform auto|shopify|woocommerce|nuvemshop]
                            [--promo-label "Sale"] [--force]

Each variant becomes one row in products.csv. Rows of the same product share the `group`
column, and `specs` holds the variant options (size, color...).
"""

from __future__ import annotations

import argparse
import csv
import html
import io
import json
import re
import sys
import unicodedata
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

CENT = Decimal("0.01")
UNLIMITED = ""  # blank stock = not tracked, always available


# ---------- generic helpers ----------

def key(text: str) -> str:
    """Header normalization: case, accents and punctuation do not matter."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def parse_price(value: str) -> Decimal | None:
    """Accept '1290.00', '1290,00', '1.290,00', '1,290.00' and 'R$ 1.290,00'."""
    text = re.sub(r"[^\d,.\-]", "", value or "")
    if not text or text in "-.,":
        return None
    if "," in text and "." in text:
        # The last separator is the decimal one.
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        whole, _, frac = text.rpartition(",")
        text = f"{whole.replace(',', '')}.{frac}" if len(frac) != 3 else text.replace(",", "")
    try:
        return Decimal(text).quantize(CENT, ROUND_HALF_UP)
    except InvalidOperation:
        return None


def parse_stock(value: str) -> str:
    text = (value or "").strip()
    if text in ("", "-"):
        return UNLIMITED
    try:
        return str(max(int(Decimal(text.replace(",", "."))), 0))
    except InvalidOperation:
        return UNLIMITED


def strip_html(text: str, limit: int = 500) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 3].rsplit(" ", 1)[0] + "..."


def first_category(text: str) -> str:
    """'Moda > Masculino, Promo' -> 'Moda > Masculino' (commas escaped as '\\,' are kept)."""
    parts = re.split(r"(?<!\\),", text or "")
    return parts[0].replace("\\,", ",").strip() if parts and parts[0].strip() else "Uncategorized"


def read_rows(path: Path) -> list[dict]:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    first_line = text.split("\n", 1)[0]
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    return [{key(k): (v or "").strip() for k, v in row.items() if k} for row in reader]


def get(row: dict, *names: str) -> str:
    for name in names:
        value = row.get(key(name))
        if value:
            return value
    return ""


def has(headers: set, *names: str) -> bool:
    return any(key(n) in headers for n in names)


def options(row: dict, pairs: list[tuple[tuple[str, ...], tuple[str, ...]]]) -> dict:
    opts = {}
    for name_cols, value_cols in pairs:
        name, value = get(row, *name_cols), get(row, *value_cols)
        if name and value and value.lower() != "default title":
            opts[name] = value
    return opts


def with_options(name: str, opts: dict) -> str:
    words = set(key(name).split())
    missing = [v for v in opts.values() if not set(key(v).split()) <= words]  # whole words only
    return f"{name} - {' / '.join(missing)}" if missing else name


# ---------- platform parsers ----------
# Each returns a list of dicts: id, name, category, price, sale_price, stock, status,
# description, group, specs.

def parse_shopify(rows: list[dict]) -> list[dict]:
    pairs = [((f"Option{i} name",), (f"Option{i} value",)) for i in (1, 2, 3)]
    base: dict[str, dict] = {}
    products, seen = [], {}
    for row in rows:
        handle = get(row, "URL handle", "Handle")
        if not handle:
            continue
        if get(row, "Title"):
            base[handle] = row
        parent = base.get(handle, {})
        price = parse_price(get(row, "Price", "Variant Price"))
        opts = options(row, pairs)
        # Option names only appear on the first row; reuse them for later variants.
        for i in (1, 2, 3):
            value = get(row, f"Option{i} value")
            pname = get(parent, f"Option{i} name")
            if value and pname and value.lower() != "default title":
                opts[pname] = value
        if price is None and not opts:
            continue  # image-only row
        status = (get(parent, "Status") or "active").lower()
        if status == "draft" or get(parent, "Published on online store", "Published").lower() == "false":
            continue
        compare = parse_price(get(row, "Compare-at price", "Variant Compare At Price"))
        seen[handle] = seen.get(handle, 0) + 1
        products.append({
            "id": get(row, "SKU", "Variant SKU") or f"{handle}-{seen[handle]}",
            "name": with_options(get(parent, "Title") or handle, opts),
            "category": get(parent, "Product category", "Product Category", "Type") or "Uncategorized",
            "price": compare if compare and price and compare > price else price,
            "sale_price": price if compare and price and compare > price else None,
            "stock": parse_stock(get(row, "Inventory quantity", "Variant Inventory Qty")),
            "status": "discontinued" if status == "archived" else "active",
            "description": strip_html(get(parent, "Description", "Body (HTML)")),
            "group": handle,
            "specs": {**opts, **({"brand": get(parent, "Vendor")} if get(parent, "Vendor") else {})},
        })
    return products


def parse_woocommerce(rows: list[dict]) -> list[dict]:
    pairs = [((f"Attribute {i} name",), (f"Attribute {i} value(s)",)) for i in range(1, 6)]
    by_ref = {}
    for row in rows:
        if get(row, "ID"):
            by_ref[f"id:{get(row, 'ID')}"] = row
        if get(row, "SKU"):
            by_ref[get(row, "SKU")] = row
    today = date.today().isoformat()
    products = []
    for row in rows:
        types = {t.strip() for t in get(row, "Type").lower().split(",")}
        if types & {"variable", "grouped", "external"}:
            continue  # containers; their variations are listed as their own rows
        if get(row, "Published") in ("0", "-1", "2", "false"):
            continue
        parent = by_ref.get(get(row, "Parent"), {}) if "variation" in types else {}
        regular = parse_price(get(row, "Regular price"))
        sale = parse_price(get(row, "Sale price"))
        start, end = get(row, "Date sale price starts")[:10], get(row, "Date sale price ends")[:10]
        if sale and ((start and start > today) or (end and end < today) or not regular or sale >= regular):
            sale = None
        stock = get(row, "Stock")
        if stock.lower() == "parent":
            stock = get(parent, "Stock")
        stock = parse_stock(stock)
        if stock == UNLIMITED and get(row, "In stock?") == "0":
            stock = "0"
        opts = options(row, pairs)
        name = get(row, "Name") or get(parent, "Name")
        products.append({
            "id": get(row, "SKU") or get(row, "ID"),
            "name": with_options(name, opts) if "variation" in types else name,
            "category": first_category(get(row, "Categories") or get(parent, "Categories")),
            "price": regular,
            "sale_price": sale,
            "stock": stock,
            "status": "active",
            "description": strip_html(get(row, "Short description") or get(row, "Description")
                                      or get(parent, "Short description") or get(parent, "Description")),
            "group": get(row, "Parent") or get(row, "SKU") or get(row, "ID"),
            "specs": opts,
        })
    return products


def parse_nuvemshop(rows: list[dict]) -> list[dict]:
    pairs = [((f"Nome da variação {i}",), (f"Valor da variação {i}",)) for i in (1, 2, 3)]
    base: dict[str, dict] = {}
    products, seen = [], {}
    for row in rows:
        handle = get(row, "Identificador URL") or key(get(row, "Nome")).replace(" ", "-")
        if not handle:
            continue
        if get(row, "Nome"):
            base.setdefault(handle, row)
        parent = base.get(handle, row)
        if key(get(row, "Exibir na loja") or get(parent, "Exibir na loja")) in ("nao", "no"):
            continue
        price = parse_price(get(row, "Preço", "Preco"))
        promo = parse_price(get(row, "Preço promocional", "Preco promocional"))
        opts = options(row, pairs)
        seen[handle] = seen.get(handle, 0) + 1
        products.append({
            "id": get(row, "SKU") or f"{handle}-{seen[handle]}",
            "name": with_options(get(parent, "Nome") or handle, opts),
            "category": first_category(get(parent, "Categorias")),
            "price": price,
            "sale_price": promo if promo and price and Decimal(0) < promo < price else None,
            "stock": parse_stock(get(row, "Estoque")),
            "status": "active",
            "description": strip_html(get(parent, "Descrição", "Descricao")),
            "group": handle,
            "specs": {**opts, **({"marca": get(parent, "Marca")} if get(parent, "Marca") else {})},
        })
    return products


PARSERS = {"shopify": parse_shopify, "woocommerce": parse_woocommerce, "nuvemshop": parse_nuvemshop}


def detect(rows: list[dict]) -> str | None:
    headers = set(rows[0]) if rows else set()
    if has(headers, "Identificador URL", "Preço promocional", "Valor da variação 1"):
        return "nuvemshop"
    if has(headers, "Regular price", "In stock?", "Attribute 1 value(s)"):
        return "woocommerce"
    if has(headers, "URL handle", "Handle", "Compare-at price", "Variant Price", "Option1 value"):
        return "shopify"
    return None


# ---------- output ----------

STORE_SKELETON = {
    "store_name": "EDIT ME",
    "assistant_name": "EDIT ME",
    "language": "mirror the customer's language",
    "tone": "Friendly and informal but professional.",
    "sells": "EDIT ME: what the store sells",
    "out_of_scope": [],
    "out_of_scope_reply": "Politely say the store does not sell it and suggest where to look.",
    "human_contact": "EDIT ME: phone/WhatsApp and hours",
    "currency": {"symbol": "R$", "thousands": ".", "decimal": ","},
}


def write(store: Path, products: list[dict], promo_label: str, force: bool) -> dict:
    target = store / "products.csv"
    if target.exists() and not force:
        raise SystemExit(json.dumps({"error": f"{target} exists; pass --force to overwrite"}))
    store.mkdir(parents=True, exist_ok=True)
    skipped, ids = [], set()
    product_rows, promo_rows = [], []
    for p in products:
        if p["price"] is None:
            skipped.append(f"{p['name']}: no price")
            continue
        pid = p["id"]
        n = 2
        while pid in ids:  # duplicate SKUs happen in real exports
            pid = f"{p['id']}-{n}"
            n += 1
        ids.add(pid)
        product_rows.append({
            "id": pid, "name": p["name"], "category": p["category"], "price": str(p["price"]),
            "stock": p["stock"], "status": p["status"], "description": p["description"],
            "specs": json.dumps(p["specs"], ensure_ascii=False) if p["specs"] else "",
            "group": p["group"],
        })
        if p["sale_price"] is not None:
            pct = ((p["price"] - p["sale_price"]) / p["price"] * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)
            promo_rows.append({"product_id": pid, "discount_percent": format(pct.normalize(), "f"),
                               "description": promo_label, "active": "1", "promo_price": str(p["sale_price"])})
    for name, rows, cols in (
        ("products.csv", product_rows, ["id", "name", "category", "price", "stock", "status", "description", "specs", "group"]),
        ("promotions.csv", promo_rows, ["product_id", "discount_percent", "description", "active", "promo_price"]),
    ):
        with (store / name).open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)
    created_config = False
    if not (store / "store.json").exists():
        (store / "store.json").write_text(json.dumps(STORE_SKELETON, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        created_config = True
    return {"products": len(product_rows), "promotions": len(promo_rows),
            "skipped": skipped, "created_store_json": created_config}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export", type=Path, help="product CSV exported from the platform")
    ap.add_argument("--store", required=True, type=Path, help="store folder to write into")
    ap.add_argument("--platform", choices=["auto", *PARSERS], default="auto")
    ap.add_argument("--promo-label", default="Sale", help="campaign name shown for sale prices")
    ap.add_argument("--force", action="store_true", help="overwrite an existing products.csv")
    a = ap.parse_args(argv)
    if not a.export.is_file():
        raise SystemExit(json.dumps({"error": f"file not found: {a.export}"}))
    rows = read_rows(a.export)
    platform = detect(rows) if a.platform == "auto" else a.platform
    if not platform:
        raise SystemExit(json.dumps({"error": "could not detect the platform; pass --platform",
                                     "headers": sorted(rows[0]) if rows else []}))
    result = write(a.store, PARSERS[platform](rows), a.promo_label, a.force)
    json.dump({"platform": platform, **result}, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
