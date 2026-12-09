#!/usr/bin/env python3
"""Read-only store lookups for the retail-customer-service skill.

Standard library only. No network access, no environment variables, no writes.
Every command prints one JSON object to stdout, so the agent never does money math
itself: prices, discounts, installments and shipping all come from here.

Usage: python3 store.py --store <store-dir> <command> [options]
Commands: info, validate, categories, search, product, promotions, quote, order
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from difflib import SequenceMatcher
from pathlib import Path

CENT = Decimal("0.01")
HUNDRED = Decimal(100)

DEFAULT_CONFIG: dict = {
    "store_name": "My Store",
    "currency": {"symbol": "$", "thousands": ",", "decimal": "."},
    "cash_discount": None,  # e.g. {"label": "PIX", "percent": 5, "stacks_with_promotions": false}
    "installments": None,  # e.g. {"max": 12, "tiers": [{"up_to": 3, "min_value": 50}, ...]}
    "shipping": None,  # e.g. {"local_label": "...", "free_above": 500, "local_fee": 35}
    "mixed_payment_above": None,
}

REQUIRED_COLUMNS = {
    "products.csv": {"id", "name", "category", "price", "stock", "status"},
    "promotions.csv": {"product_id", "discount_percent", "description", "active"},
    "orders.csv": {"id", "customer_email", "customer_phone", "date", "status", "total"},
    "order_items.csv": {"order_id", "product_id", "quantity"},
}


# ---------- helpers ----------

def money(value) -> Decimal:
    """Parse money as Decimal (never float) and round to cents."""
    text = str(value).strip() or "0"
    return Decimal(text).quantize(CENT, ROUND_HALF_UP)


def fmt(value: Decimal, cfg: dict) -> str:
    cur = cfg["currency"]
    whole, frac = f"{value.quantize(CENT, ROUND_HALF_UP):,.2f}".split(".")
    whole = whole.replace(",", cur.get("thousands", ","))
    return f"{cur.get('symbol', '$')} {whole}{cur.get('decimal', '.')}{frac}"


def pct_text(value) -> str:
    """Decimal('10.0') -> '10', Decimal('12.5') -> '12.5' (never scientific notation)."""
    return format(Decimal(str(value)).normalize(), "f")


def norm(text: str) -> str:
    """Lowercase and strip accents and punctuation: 'Violão' -> 'violao'."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def digits(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def out(obj: dict) -> None:
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=2, default=str)
    sys.stdout.write("\n")


def fail(message: str, code: int = 1) -> None:
    out({"error": message})
    sys.exit(code)


# ---------- loading ----------

def read_csv(store: Path, name: str, required: bool = True) -> list[dict]:
    path = store / name
    if not path.exists():
        if required:
            fail(f"missing file: {path}")
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


def load_config(store: Path) -> dict:
    path = store / "store.json"
    if not path.exists():
        fail(f"missing file: {path}")
    cfg = {**DEFAULT_CONFIG, **json.loads(path.read_text(encoding="utf-8"))}
    cfg["currency"] = {**DEFAULT_CONFIG["currency"], **(cfg.get("currency") or {})}
    return cfg


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.cfg = load_config(path)
        self.products = {r["id"]: r for r in read_csv(path, "products.csv")}
        self.promotions = read_csv(path, "promotions.csv", required=False)
        self.orders = {r["id"]: r for r in read_csv(path, "orders.csv", required=False)}
        self.items: dict[str, list[dict]] = {}
        for r in read_csv(path, "order_items.csv", required=False):
            self.items.setdefault(r["order_id"], []).append(r)

    # --- pricing (all Decimal) ---

    def active_promo(self, product_id: str) -> dict | None:
        active = [p for p in self.promotions if p["product_id"] == product_id and p["active"] in ("1", "true", "yes")]
        return max(active, key=lambda p: Decimal(p["discount_percent"]), default=None)

    def max_installments(self, amount: Decimal) -> int:
        inst = self.cfg.get("installments")
        if not inst:
            return 1
        tiers = sorted(inst.get("tiers", []), key=lambda t: t["up_to"])
        for n in range(int(inst.get("max", 1)), 1, -1):
            tier = next((t for t in tiers if n <= t["up_to"]), None)
            min_value = Decimal(str(tier["min_value"])) if tier else Decimal(0)
            if amount / n >= min_value:
                return n
        return 1

    def card_text(self, amount: Decimal) -> str | None:
        if not self.cfg.get("installments"):
            return None
        n = self.max_installments(amount)
        if n == 1:
            return f"1x {fmt(amount, self.cfg)}"
        return f"up to {n}x of {fmt((amount / n).quantize(CENT, ROUND_HALF_UP), self.cfg)} interest-free"

    def unit_prices(self, product: dict) -> tuple[Decimal, Decimal, Decimal | None, dict | None]:
        """(list price, final price after promotion, cash price or None, promotion)."""
        list_price = money(product["price"])
        promo = self.active_promo(product["id"])
        final = list_price
        if promo and promo.get("promo_price"):
            final = money(promo["promo_price"])  # exact sale price from the platform export
        elif promo:
            final = (list_price * (1 - Decimal(promo["discount_percent"]) / HUNDRED)).quantize(CENT, ROUND_HALF_UP)
        cash = None
        cd = self.cfg.get("cash_discount")
        if cd and (not promo or cd.get("stacks_with_promotions")):
            cash = (final * (1 - Decimal(str(cd["percent"])) / HUNDRED)).quantize(CENT, ROUND_HALF_UP)
        return list_price, final, cash, promo

    def quote(self, product: dict) -> dict:
        list_price, final, cash, promo = self.unit_prices(product)
        q: dict = {"price": fmt(final, self.cfg)}
        if promo:
            pct = pct_text(promo["discount_percent"])
            q["promotion"] = f"{promo['description']}: {pct}% off"
            q["price_to_show"] = f"from {fmt(list_price, self.cfg)} to {fmt(final, self.cfg)} ({pct}% off)"
        cd = self.cfg.get("cash_discount")
        if cd:
            q["cash"] = (
                f"{fmt(cash, self.cfg)} with {cd['label']} ({cd['percent']}% off)"
                if cash is not None
                else f"{cd['label']} discount does not apply (item already on promotion)"
            )
        card = self.card_text(final)
        if card:
            q["card"] = card
        return q

    # --- products ---

    @staticmethod
    def availability(p: dict) -> str:
        status = (p.get("status") or "active").lower()
        if status in ("discontinued", "coming_soon"):
            return status
        stock = (p.get("stock") or "").strip()
        if stock == "":
            return "in_stock"  # stock not tracked by the store
        return "in_stock" if int(stock) > 0 else "out_of_stock"

    def summary(self, p: dict) -> dict:
        s = {"id": p["id"], "name": p["name"], "category": p["category"], "availability": self.availability(p)}
        if p.get("group"):
            s["group"] = p["group"]  # variants of the same product share a group
        return {**s, **self.quote(p)}

    @staticmethod
    def stock_value(p: dict) -> int | str:
        stock = (p.get("stock") or "").strip()
        return int(stock) if stock else "not tracked"

    def find_product(self, ref: str) -> dict | None:
        if ref in self.products:
            return self.products[ref]
        hits = self.search(ref, limit=1)
        return self.products[hits[0]["id"]] if hits else None

    def score(self, p: dict, query: str) -> float:
        q = norm(query)
        name = norm(p["name"])
        haystack = f"{name} {norm(p['category'])} {norm(p.get('description', ''))}"
        tokens = q.split()
        if tokens and all(t in haystack for t in tokens):
            return 1.0 + (0.5 if q in name else 0)
        return max(SequenceMatcher(None, q, name).ratio(), SequenceMatcher(None, q, norm(p["category"])).ratio())

    def search(self, query: str = "", category: str | None = None, min_price: str | None = None,
               max_price: str | None = None, available_only: bool = False, promo_only: bool = False,
               limit: int = 5) -> list[dict]:
        results = []
        for p in self.products.values():
            _, final, _, promo = self.unit_prices(p)
            if category and norm(category) not in norm(p["category"]):
                continue
            if min_price and final < money(min_price):
                continue
            if max_price and final > money(max_price):
                continue
            if available_only and self.availability(p) != "in_stock":
                continue
            if promo_only and not promo:
                continue
            s = self.score(p, query) if query else 1.0
            if s >= 0.6:
                results.append((s, final, p))
        # Best match first; among equal matches, items in stock before the rest, then cheapest.
        results.sort(key=lambda r: (-r[0], self.availability(r[2]) != "in_stock", r[1]))
        # One entry per product: variants (same group) collapse into the best-ranked one.
        picked, groups = [], {}
        for _, _, p in results:
            g = p.get("group") or p["id"]
            if g in groups:
                groups[g]["other_variants"] = groups[g].get("other_variants", 0) + 1
                continue
            if len(picked) < limit:
                groups[g] = self.summary(p)
                picked.append(groups[g])
        return picked

    def alternatives(self, p: dict, limit: int = 3) -> list[dict]:
        same = [x for x in self.products.values()
                if x["id"] != p["id"] and x["category"] == p["category"] and self.availability(x) == "in_stock"]
        price = money(p["price"])
        # Other variants of the same product first (e.g. another size), then the closest price.
        same.sort(key=lambda x: (not p.get("group") or x.get("group") != p.get("group"),
                                 abs(money(x["price"]) - price)))
        return [self.summary(x) for x in same[:limit]]


# ---------- commands ----------

def cmd_info(s: Store, _a) -> None:
    cfg = dict(s.cfg)
    policies = s.path / "policies.md"
    cfg["policies_file"] = str(policies) if policies.exists() else None
    out(cfg)


def cmd_validate(s: Store, _a) -> None:
    problems, warnings = [], []
    for name, cols in REQUIRED_COLUMNS.items():
        path = s.path / name
        if not path.exists():
            (problems if name == "products.csv" else warnings).append(f"{name} not found")
            continue
        with path.open(encoding="utf-8-sig", newline="") as f:
            header = {h.strip() for h in (next(csv.reader(f), []) or [])}
        missing = cols - header
        if missing:
            problems.append(f"{name} is missing columns: {sorted(missing)}")
    if not (s.path / "policies.md").exists():
        warnings.append("policies.md not found: policy questions cannot be answered")
    for p in s.products.values():
        try:
            money(p["price"])
        except Exception:
            problems.append(f"product {p['id']}: invalid price {p['price']!r}")
        if (p.get("status") or "active") == "active" and (p.get("stock") or "").strip() == "0":
            warnings.append(f"product {p['id']} ({p['name']}) is active but has stock 0")
    for promo in s.promotions:
        if promo["product_id"] not in s.products:
            warnings.append(f"promotion for unknown product {promo['product_id']}")
    for oid, o in s.orders.items():
        lines = s.items.get(oid, [])
        if lines:
            total = sum(money(s.products[i["product_id"]]["price"]) * int(i["quantity"])
                        for i in lines if i["product_id"] in s.products)
            if total != money(o["total"]):
                warnings.append(f"order {oid}: total {o['total']} differs from current item prices ({total})")
    out({"ok": not problems, "problems": problems, "warnings": warnings,
         "counts": {"products": len(s.products), "promotions": len(s.promotions), "orders": len(s.orders)}})


def cmd_categories(s: Store, _a) -> None:
    counts: dict[str, dict] = {}
    for p in s.products.values():
        c = counts.setdefault(p["category"], {"products": 0, "in_stock": 0})
        c["products"] += 1
        c["in_stock"] += s.availability(p) == "in_stock"
    out({"categories": counts, "out_of_scope": s.cfg.get("out_of_scope", [])})


def cmd_search(s: Store, a) -> None:
    hits = s.search(a.query or "", a.category, a.min_price, a.max_price, a.available, a.promo, a.limit)
    out({"results": hits, "count": len(hits)})


def cmd_product(s: Store, a) -> None:
    p = s.find_product(a.ref)
    if not p:
        fail(f"no product matches {a.ref!r}")
    info = {**s.summary(p), "description": p.get("description", ""), "stock": s.stock_value(p)}
    if p.get("group"):
        info["variants"] = [{"id": v["id"], "name": v["name"], "availability": s.availability(v)}
                            for v in s.products.values() if v.get("group") == p["group"] and v["id"] != p["id"]]
    if p.get("specs"):
        try:
            info["specs"] = json.loads(p["specs"])
        except json.JSONDecodeError:
            info["specs"] = p["specs"]
    if info["availability"] != "in_stock":
        info["alternatives"] = s.alternatives(p)
    out(info)


def cmd_promotions(s: Store, _a) -> None:
    hits = [s.summary(p) for p in s.products.values() if s.active_promo(p["id"])]
    out({"active_promotions": hits, "count": len(hits)})


def cmd_quote(s: Store, a) -> None:
    lines, subtotal, cash_total = [], Decimal(0), Decimal(0)
    for raw in a.item:
        ref, _, qty = raw.partition(":")
        p = s.find_product(ref)
        if not p:
            fail(f"no product matches {ref!r}")
        n = int(qty or 1)
        _, final, cash, _ = s.unit_prices(p)
        subtotal += final * n
        cash_total += (cash if cash is not None else final) * n
        lines.append({"name": p["name"], "quantity": n, "unit": fmt(final, s.cfg),
                      "availability": s.availability(p), "stock": s.stock_value(p)})
    res: dict = {"items": lines, "subtotal": fmt(subtotal, s.cfg)}
    cd = s.cfg.get("cash_discount")
    if cd:
        res["cash_total"] = f"{fmt(cash_total, s.cfg)} with {cd['label']}"
    card = s.card_text(subtotal)
    if card:
        res["card"] = card
    if s.cfg.get("mixed_payment_above") is not None:
        res["can_mix_payment_methods"] = subtotal > money(s.cfg["mixed_payment_above"])
    ship = s.cfg.get("shipping")
    if ship:
        if a.local:
            fee = Decimal(0) if subtotal > money(ship["free_above"]) else money(ship["local_fee"])
            res["shipping"] = "free" if fee == 0 else fmt(fee, s.cfg)
            res["total_with_shipping"] = fmt(subtotal + fee, s.cfg)
        else:
            res["shipping"] = ship.get("other_regions", "quoted by the team for the customer's address")
    out(res)


def cmd_order(s: Store, a) -> None:
    """Order lookup with identity check: the contact must match the order's customer."""
    if not (a.email or a.phone):
        fail("ask the customer for the e-mail or phone used in the purchase")
    o = s.orders.get(a.id)
    email_ok = a.email and o and a.email.strip().lower() == o["customer_email"].lower()
    phone_ok = a.phone and o and digits(a.phone)[-8:] == digits(o["customer_phone"])[-8:] and len(digits(a.phone)) >= 8
    if not (email_ok or phone_ok):
        # Same answer whether the order exists or not: never leak other customers' data.
        out({"found": False, "message": "no order matches this number and contact"})
        return
    items = [{"name": s.products.get(i["product_id"], {}).get("name", i["product_id"]),
              "quantity": int(i["quantity"])} for i in s.items.get(a.id, [])]
    res = {"found": True, "id": o["id"], "status": o["status"], "date": o["date"],
           "total": fmt(money(o["total"]), s.cfg), "items": items}
    for key in ("payment_method", "tracking_code", "estimated_delivery", "notes"):
        if o.get(key):
            res[key] = o[key]
    if o["status"] in ("shipped", "pending", "confirmed") and o.get("estimated_delivery"):
        if date.fromisoformat(o["estimated_delivery"]) < date.today():
            res["attention"] = "estimated delivery date has passed: apologize and offer to escalate"
    out(res)


COMMANDS = {
    "info": cmd_info, "validate": cmd_validate, "categories": cmd_categories, "search": cmd_search,
    "product": cmd_product, "promotions": cmd_promotions, "quote": cmd_quote, "order": cmd_order,
}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", required=True, type=Path, help="folder with store.json and the CSVs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info")
    sub.add_parser("validate")
    sub.add_parser("categories")
    sp = sub.add_parser("search")
    sp.add_argument("query", nargs="?")
    sp.add_argument("--category")
    sp.add_argument("--min-price")
    sp.add_argument("--max-price")
    sp.add_argument("--available", action="store_true", help="only items in stock")
    sp.add_argument("--promo", action="store_true", help="only items on active promotion")
    sp.add_argument("--limit", type=int, default=5)
    pp = sub.add_parser("product")
    pp.add_argument("ref", help="product id or name")
    sub.add_parser("promotions")
    qp = sub.add_parser("quote")
    qp.add_argument("--item", action="append", required=True, help="id-or-name[:quantity], repeatable")
    qp.add_argument("--local", action="store_true", help="local delivery (flat fee / free above threshold)")
    op = sub.add_parser("order")
    op.add_argument("--id", required=True)
    op.add_argument("--email")
    op.add_argument("--phone")
    a = ap.parse_args(argv)
    if not a.store.is_dir():
        fail(f"store folder not found: {a.store}")
    store = Store(a.store)
    COMMANDS[a.cmd](store, a)


if __name__ == "__main__":
    main()
