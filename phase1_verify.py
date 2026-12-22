#!/usr/bin/env python3
"""Phase 1: local multi-hop grounding + SHACL verification (no AWS).

Run from anywhere:   python3 phase1_verify.py
Needs:               pip install rdflib pyshacl

What it does
  1. Loads structured/01_schema_and_seed.sql into an in-memory SQLite database.
  2. Turns kitchens, listings, executives and orders into RDF instances.
  3. Grounds unstructured/02_whatsapp_export.txt onto those rows WITHOUT database
     keys: sender phone -> kitchen -> that day's listing -> named customer's order
     -> the pack that was actually used.
  4. Writes the result to semantic/08_instance_data.ttl.
  5. Validates it with semantic/07_ooty_rasoi_shacl.ttl and prints the violations.
"""
import math
import re
import sqlite3
import sys
from pathlib import Path

from rdflib import Graph, Literal, Namespace, RDF, XSD
from pyshacl import validate

ROOT = Path(__file__).resolve().parent
SQL = ROOT / "structured" / "01_schema_and_seed.sql"
CHAT = ROOT / "unstructured" / "02_whatsapp_export.txt"
ONTOLOGY = ROOT / "semantic" / "06_ooty_rasoi_ontology.ttl"
SHAPES = ROOT / "semantic" / "07_ooty_rasoi_shacl.ttl"
INSTANCES = ROOT / "semantic" / "08_instance_data.ttl"

OOTY = Namespace("https://ooty-rasoi.example.org/ontology#")
SH = Namespace("http://www.w3.org/ns/shacl#")

# --- Domain knowledge an extractor has to supply (the "ontology hops") ---------
# Dish -> food-variety class. The SOP never names these dishes; it describes
# food physics (Sec 2.1 "grain puddings, ghee-tempered rice dishes", etc.).
DISH_CLASS = {
    "Sweet Pongal": OOTY.HotSemiSolidDish,   # SOP Sec 2.1
    "Murukku": OOTY.DryCrispySnack,          # SOP Sec 2.4 "fried savory spirals"
    "Rava Laddu": OOTY.AmbientSweetDish,     # SOP Sec 2.5
    "Garlic Powder": OOTY.DryCondiment,      # SOP Sec 2.6
    # Lemon Rice: the ontology has no matching food-variety class, so it stays a plain Listing.
}
# Food-variety class -> the one pack the SOP mandates for it.
REQUIRED_PACK = {
    OOTY.HotSemiSolidDish: OOTY.BagasseBowl350GSM,
    OOTY.DryCrispySnack: OOTY.HeatSealKraftPouch,
    OOTY.AmbientSweetDish: OOTY.PaperboardSweetBox,
    OOTY.DryCondiment: OOTY.KraftZipLockPouch,
}
PROHIBITED_PACKS = {OOTY.UnlinedPaperCup, OOTY.UnsealedPaperBag}
# Chat wording -> pack individual (checked in order).
PACK_LEXICON = [
    (r"paper cup", OOTY.UnlinedPaperCup),
    (r"brown paper bag", OOTY.UnsealedPaperBag),
    (r"paperboard sweet box", OOTY.PaperboardSweetBox),
    (r"zip-lock kraft pouch", OOTY.KraftZipLockPouch),
    (r"bagasse bowl", OOTY.BagasseBowl350GSM),
    (r"heat-seal", OOTY.HeatSealKraftPouch),
]


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))


def digits(s):
    return re.sub(r"\D", "", s)


def ist(ts):
    return Literal(ts.replace(" ", "T") + "+05:30", datatype=XSD.dateTime)


def load_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SQL.read_text(encoding="utf-8"))
    return db


def build_structured(db, g):
    for k in db.execute("SELECT * FROM kitchens"):
        node = OOTY[k["kitchen_id"]]
        g.add((node, RDF.type, OOTY.RubyKitchen if k["community"] == "Ruby Towers" else OOTY.EmeraldKitchen))
        g.add((node, OOTY.kitchenName, Literal(k["kitchen_name"])))
    for e in db.execute("SELECT * FROM delivery_executives"):
        node = OOTY[e["executive_id"]]
        cls = {"Approved": OOTY.ApprovedExecutive, "Rejected": OOTY.RejectedExecutive}.get(
            e["approval_status"], OOTY.DeliveryExecutive)
        g.add((node, RDF.type, cls))
        g.add((node, OOTY.driverAge, Literal(e["age"])))
    for l in db.execute("SELECT * FROM listings"):
        node = OOTY[l["listing_id"]]
        g.add((node, RDF.type, OOTY.Listing))
        if l["dish_name"] in DISH_CLASS:
            g.add((node, RDF.type, DISH_CLASS[l["dish_name"]]))
        g.add((node, OOTY.publishedBy, OOTY[l["kitchen_id"]]))
        g.add((node, OOTY.remainingQty, Literal(l["remaining_qty"])))
    q = """SELECT o.*, k.latitude, k.longitude FROM orders o
           JOIN listings l USING (listing_id) JOIN kitchens k USING (kitchen_id)"""
    for o in db.execute(q):
        node = OOTY[o["order_id"]]
        g.add((node, RDF.type, OOTY.Order))
        g.add((node, OOTY.forListing, OOTY[o["listing_id"]]))
        g.add((node, OOTY.orderStatus, Literal(o["order_status"])))
        g.add((node, OOTY.amountInr, Literal(o["total_amount_inr"], datatype=XSD.decimal)))
        km = haversine_km(o["latitude"], o["longitude"], o["customer_lat"], o["customer_lon"])
        g.add((node, OOTY.distanceKm, Literal(f"{km:.2f}", datatype=XSD.decimal)))
        if o["executive_id"]:
            g.add((node, OOTY.wasDeliveredBy, OOTY[o["executive_id"]]))
        if o["picked_up_at"]:
            g.add((node, OOTY.pickedUpAt, ist(o["picked_up_at"])))
        if o["delivered_at"]:
            g.add((node, OOTY.deliveredAt, ist(o["delivered_at"])))
    # Packaging taxonomy individuals + what each food variety requires.
    for cls, pack in REQUIRED_PACK.items():
        g.add((pack, RDF.type, OOTY.CompliantEcoPack))
        g.add((cls, OOTY.requiresPackaging, pack))
    for pack in PROHIBITED_PACKS:
        g.add((pack, RDF.type, OOTY.ProhibitedPack))


def ground_chat(db, g):
    """Resolve each cook's message to orders using phone, date and customer name only."""
    hops = []
    line_re = re.compile(r"^\[(\d\d)/(\d\d)/(\d\d), [^\]]+\] ([^:]+): (.*)$")
    for line in CHAT.read_text(encoding="utf-8").splitlines():
        m = line_re.match(line)
        if not m:
            continue
        dd, mm, yy, sender, text = m.groups()
        date = f"20{yy}-{mm}-{dd}"
        kitchen = next((k for k in db.execute("SELECT * FROM kitchens")
                        if digits(sender) and digits(k["contact_phone"]) == digits(sender)), None)
        if not kitchen:
            continue  # not a cook's number (customers, Mrs. Lakshmi)
        listing = db.execute("SELECT * FROM listings WHERE kitchen_id=? AND listing_date=?",
                             (kitchen["kitchen_id"], date)).fetchone()
        if not listing:
            continue
        orders = db.execute("SELECT * FROM orders WHERE listing_id=?", (listing["listing_id"],)).fetchall()
        for clause in re.finditer(r"([^.!]*?)\b(?:packed|went)\b([^.!]*?)\bin ([^.!—]+)", text, re.I):
            before, between, pack_text = clause.groups()
            pack = next((p for pat, p in PACK_LEXICON if re.search(pat, pack_text, re.I)), None)
            if pack is None:
                continue
            scope = before + between
            named = [o for o in orders
                     if any(re.search(rf"\b{re.escape(t)}\b", scope)
                            for t in re.findall(r"[A-Za-z]{4,}", o["customer_name"]) if t != "Sister")]
            for o in (named or orders):  # no customer named -> applies to the whole batch
                g.add((OOTY[o["order_id"]], OOTY.packedInUsed, pack))
                hops.append((o["order_id"], sender, kitchen["kitchen_name"], listing["dish_name"],
                             o["customer_name"], pack_text.strip(), pack))
    return hops


def local(node):
    return str(node).split("#")[-1]


def main():
    db = load_db()
    data = Graph()
    data.bind("ooty", OOTY)
    build_structured(db, data)
    hops = ground_chat(db, data)
    data.serialize(INSTANCES, format="turtle")

    print("=== Multi-hop grounding (WhatsApp -> SQL rows, no database keys in the chat) ===")
    for oid, phone, kitchen, dish, cust, words, pack in hops:
        cls = DISH_CLASS.get(dish)
        need = REQUIRED_PACK.get(cls)
        print(f"{oid}: {phone} -> {kitchen} -> {dish} -> customer {cust!r}\n"
              f"         chat says \"{words}\" -> used {local(pack)}; "
              f"{local(cls) if cls else 'unclassified'} requires {local(need) if need else 'n/a'}")

    print("\n=== Delivery distances (Haversine, kitchen -> customer) ===")
    for o, km in sorted(data.subject_objects(OOTY.distanceKm)):
        print(f"{local(o)}: {km} km")

    conforms, report, _ = validate(data, shacl_graph=Graph().parse(SHAPES),
                                   ont_graph=Graph().parse(ONTOLOGY),
                                   inference="none", advanced=True)
    found = sorted({(local(report.value(r, SH.focusNode)), local(report.value(r, SH.sourceShape)),
                     str(report.value(r, SH.resultMessage)))
                    for r in report.subjects(RDF.type, SH.ValidationResult)})
    print(f"\n=== SHACL validation: conforms = {conforms}, {len(found)} violation(s) ===")
    for oid, shape, msg in found:
        print(f"{oid}  [{shape}]\n         {msg}")

    expected = {("ORD-106", "DeliveredOrderIntegrityShape"),
                ("ORD-101", "EcoPackagingComplianceShape"),
                ("ORD-106", "EcoPackagingComplianceShape")}
    got = {(o, s) for o, s, _ in found}
    print("\n=== Expected vs found ===")
    print("PASS: exactly the three expected violations were raised." if got == expected else
          f"MISMATCH\n  missing:    {sorted(expected - got)}\n  unexpected: {sorted(got - expected)}")
    print(f"\nInstance data written to {INSTANCES.relative_to(ROOT)}")
    return 0 if got == expected else 1


if __name__ == "__main__":
    sys.exit(main())
