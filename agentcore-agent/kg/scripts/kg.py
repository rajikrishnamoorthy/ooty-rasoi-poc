#!/usr/bin/env python3
"""Ooty Rasoi knowledge-graph toolkit.

Subcommands (run them in this order):
  candidates  SQL + WhatsApp chat  -> candidates.json  (code only: phone/date matching)
  build       SQL + chat + extracted.json -> graph.ttl (validates the agent's extraction)
  check       graph.ttl + SHACL rules -> list of violations with evidence
  schema      graph.ttl -> classes and properties available for questions
  query       graph.ttl + one SPARQL SELECT -> result rows

Only dependency: rdflib  (pip install rdflib). `candidates` needs no dependency.
"""
import argparse
import json
import math
import re
import sqlite3
import sys
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"
NS = "https://ooty-rasoi.example.org/ontology#"

DISH_CLASSES = ["HotSemiSolidDish", "ColdLiquidDish", "DryCrispySnack", "AmbientSweetDish", "DryCondiment"]
PACKS = ["BagasseBowl350GSM", "PLAColdCup", "HeatSealKraftPouch", "PaperboardSweetBox", "KraftZipLockPouch",
         "UnlinedPaperCup", "UnsealedPaperBag", "OtherNonCompliantPack"]
LINE_RE = re.compile(r"^\[(\d\d)/(\d\d)/(\d\d), [^\]]+\] ([^:]+): (.*)$")


def die(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(2)


def rdf():
    try:
        import rdflib
        return rdflib
    except ImportError:
        die("rdflib is not installed. Run:  pip install rdflib   and retry.")


def digits(s):
    return re.sub(r"\D", "", s)


def squash(s):
    return re.sub(r"\s+", " ", s).strip().lower()


def load_db(sql_path):
    p = Path(sql_path)
    if not p.is_file():
        die(f"SQL file not found: {sql_path}")
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        db.executescript(p.read_text(encoding="utf-8"))
    except sqlite3.Error as e:
        die(f"Could not load the SQL file: {e}")
    return db


def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0088 * math.asin(math.sqrt(a))


def compute_candidates(db, chat_path):
    """Deterministic grounding: sender phone -> kitchen -> that date's listing -> its orders."""
    p = Path(chat_path)
    if not p.is_file():
        die(f"Chat file not found: {chat_path}")
    kitchens = db.execute("SELECT * FROM kitchens").fetchall()
    lines, dishes = [], {}
    for no, raw in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1):
        m = LINE_RE.match(raw)
        if not m:
            continue
        dd, mm, yy, sender, text = m.groups()
        date = f"20{yy}-{mm}-{dd}"
        kitchen = next((k for k in kitchens if digits(sender) and digits(k["contact_phone"]) == digits(sender)), None)
        if not kitchen:
            continue
        for listing in db.execute("SELECT * FROM listings WHERE kitchen_id=? AND listing_date=?",
                                  (kitchen["kitchen_id"], date)):
            orders = db.execute("SELECT order_id, customer_name, quantity FROM orders WHERE listing_id=?",
                                (listing["listing_id"],)).fetchall()
            lines.append({
                "line_no": no, "date": date, "sender": sender.strip(),
                "kitchen_id": kitchen["kitchen_id"], "kitchen_name": kitchen["kitchen_name"],
                "listing_id": listing["listing_id"], "dish_name": listing["dish_name"],
                "message": text,
                "candidate_orders": [dict(o) for o in orders],
            })
            dishes.setdefault(listing["dish_name"], []).append(text)
    for row in db.execute("SELECT DISTINCT dish_name FROM listings"):
        dishes.setdefault(row["dish_name"], [])
    return {
        "allowed_dish_classes": DISH_CLASSES + ["NONE"],
        "allowed_packs": PACKS,
        "dishes": [{"dish_name": d, "chat_descriptions": msgs} for d, msgs in sorted(dishes.items())],
        "chat_lines": lines,
    }


def cmd_candidates(a):
    data = compute_candidates(load_db(a.sql), a.chat)
    Path(a.out).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {a.out}: {len(data['chat_lines'])} cook messages matched to listings, "
          f"{len(data['dishes'])} dishes to classify.")


def validate_extracted(ext, cand):
    """Reject anything the agent invented. Returns a list of problems (empty = OK)."""
    problems = []
    known_dishes = {d["dish_name"] for d in cand["dishes"]}
    for d in ext.get("dish_classes", []):
        if d.get("dish_name") not in known_dishes:
            problems.append(f"dish_classes: unknown dish {d.get('dish_name')!r}")
        if d.get("class") not in DISH_CLASSES + ["NONE"]:
            problems.append(f"dish_classes: {d.get('dish_name')!r} has class {d.get('class')!r}; "
                            f"allowed: {DISH_CLASSES + ['NONE']}")
        if not str(d.get("reason", "")).strip():
            problems.append(f"dish_classes: {d.get('dish_name')!r} has no reason")
    by_line = {}
    for l in cand["chat_lines"]:
        by_line.setdefault(l["line_no"], []).append(l)
    for i, link in enumerate(ext.get("pack_links", [])):
        tag = f"pack_links[{i}]"
        entries = by_line.get(link.get("line_no"))
        if not entries:
            problems.append(f"{tag}: line_no {link.get('line_no')!r} is not a matched cook message")
            continue
        if link.get("pack") not in PACKS:
            problems.append(f"{tag}: pack {link.get('pack')!r} not allowed; allowed: {PACKS}")
        allowed = {o["order_id"] for e in entries for o in e["candidate_orders"]}
        bad = [o for o in link.get("order_ids", []) if o not in allowed]
        if bad or not link.get("order_ids"):
            problems.append(f"{tag}: order_ids {link.get('order_ids')!r} must be a non-empty subset of {sorted(allowed)}")
        quote = str(link.get("quote", ""))
        if not quote.strip() or squash(quote) not in squash(entries[0]["message"]):
            problems.append(f"{tag}: quote {quote!r} is not an exact phrase from line {link.get('line_no')}")
    return problems


def cmd_build(a):
    rdflib = rdf()
    from rdflib import Graph, Literal, Namespace, RDF, XSD
    O = Namespace(NS)
    db = load_db(a.sql)
    cand = compute_candidates(db, a.chat)
    try:
        ext = json.loads(Path(a.extracted).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        die(f"Could not read {a.extracted}: {e}")
    problems = validate_extracted(ext, cand)
    if problems:
        print("extracted.json was REJECTED. Fix these and run build again:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        sys.exit(1)

    g = Graph()
    g.bind("ooty", O)
    g.parse(a.ontology)
    g.parse(a.policy)

    def ts(v):
        return Literal(v.replace(" ", "T") + "+05:30", datatype=XSD.dateTime)

    for k in db.execute("SELECT * FROM kitchens"):
        n = O[k["kitchen_id"]]
        g.add((n, RDF.type, O.Kitchen))
        g.add((n, RDF.type, O.RubyKitchen if k["community"] == "Ruby Towers" else O.EmeraldKitchen))
        g.add((n, O.kitchenName, Literal(k["kitchen_name"])))
        g.add((n, O.cookName, Literal(k["cook_name"])))
        g.add((n, O.community, Literal(k["community"])))
        g.add((n, O.contactPhone, Literal(k["contact_phone"])))
    for e in db.execute("SELECT * FROM delivery_executives"):
        n = O[e["executive_id"]]
        g.add((n, RDF.type, O.DeliveryExecutive))
        cls = {"Approved": O.ApprovedExecutive, "Rejected": O.RejectedExecutive}.get(e["approval_status"])
        if cls:
            g.add((n, RDF.type, cls))
        g.add((n, O.fullName, Literal(e["full_name"])))
        g.add((n, O.driverAge, Literal(e["age"])))
        g.add((n, O.approvalStatus, Literal(e["approval_status"])))
    dish_class = {d["dish_name"]: d for d in ext.get("dish_classes", [])}
    for l in db.execute("SELECT * FROM listings"):
        n = O[l["listing_id"]]
        g.add((n, RDF.type, O.Listing))
        g.add((n, O.publishedBy, O[l["kitchen_id"]]))
        g.add((n, O.dishName, Literal(l["dish_name"])))
        g.add((n, O.priceInr, Literal(str(l["price_inr"]), datatype=XSD.decimal)))
        g.add((n, O.remainingQty, Literal(l["remaining_qty"])))
        g.add((n, O.listingDate, Literal(l["listing_date"], datatype=XSD.date)))
        dc = dish_class.get(l["dish_name"])
        if dc and dc["class"] != "NONE":
            g.add((n, RDF.type, O[dc["class"]]))
            g.add((n, O.classReason, Literal(dc["reason"])))
    q = """SELECT o.*, k.latitude, k.longitude FROM orders o
           JOIN listings l USING (listing_id) JOIN kitchens k USING (kitchen_id)"""
    for o in db.execute(q):
        n = O[o["order_id"]]
        g.add((n, RDF.type, O.Order))
        g.add((n, O.forListing, O[o["listing_id"]]))
        g.add((n, O.customerName, Literal(o["customer_name"])))
        g.add((n, O.deliveryAddress, Literal(o["delivery_address"])))
        g.add((n, O.quantity, Literal(o["quantity"])))
        g.add((n, O.orderStatus, Literal(o["order_status"])))
        g.add((n, O.amountInr, Literal(str(o["total_amount_inr"]), datatype=XSD.decimal)))
        km = haversine_km(o["latitude"], o["longitude"], o["customer_lat"], o["customer_lon"])
        g.add((n, O.distanceKm, Literal(f"{km:.2f}", datatype=XSD.decimal)))
        if o["executive_id"]:
            g.add((n, O.wasDeliveredBy, O[o["executive_id"]]))
        if o["picked_up_at"]:
            g.add((n, O.pickedUpAt, ts(o["picked_up_at"])))
        if o["delivered_at"]:
            g.add((n, O.deliveredAt, ts(o["delivered_at"])))
    chat_name = Path(a.chat).name
    for link in ext.get("pack_links", []):
        for oid in link["order_ids"]:
            g.add((O[oid], O.packedInUsed, O[link["pack"]]))
            g.add((O[oid], O.packEvidence,
                   Literal(f'{chat_name} line {link["line_no"]}: "{link["quote"]}"')))
    g.serialize(a.out, format="turtle")
    n_orders = len(list(g.subjects(RDF.type, O.Order)))
    n_links = len(list(g.subject_objects(O.packedInUsed)))
    print(f"Wrote {a.out}: {len(g)} facts, {n_orders} orders, {n_links} pack links from chat, "
          f"{sum(1 for d in ext.get('dish_classes', []) if d['class'] != 'NONE')} dishes classified.")


def local(v):
    s = str(v)
    return s.split("#")[-1] if s.startswith(NS) else s


def load_graph(path):
    rdflib = rdf()
    if not Path(path).is_file():
        die(f"Graph file not found: {path}. Run the build step first.")
    g = rdflib.Graph()
    g.parse(path)
    return g


def cmd_check(a):
    rdflib = rdf()
    from rdflib import Graph, Namespace, RDF
    O, SH = Namespace(NS), Namespace("http://www.w3.org/ns/shacl#")
    g = load_graph(a.graph)
    shapes = Graph().parse(a.shapes)
    ns = {"ooty": O, "rdf": RDF, "xsd": rdflib.XSD, "rdfs": rdflib.RDFS}
    found = []
    for shape in shapes.subjects(RDF.type, SH.NodeShape):
        target = shapes.value(shape, SH.targetClass)
        focus = set(g.subjects(RDF.type, target)) if target else None
        for c in shapes.objects(shape, SH.sparql):
            msg = str(shapes.value(c, SH.message) or "")
            for row in g.query(str(shapes.value(c, SH.select)), initNs=ns):
                if focus is None or row[0] in focus:
                    found.append((local(row[0]), local(shape), msg))
        for prop in shapes.objects(shape, SH.property):
            path, mx = shapes.value(prop, SH.path), shapes.value(prop, SH.maxInclusive)
            if path is None or mx is None:
                continue
            for node in (focus or set(g.subjects(path, None))):
                for val in g.objects(node, path):
                    if val.toPython() > mx.toPython():
                        found.append((local(node), local(shape),
                                      f"{shapes.value(prop, SH.message) or ''} (value {val})"))
    found = sorted(set(found))

    def one(node, pred):
        v = g.value(node, pred)
        return local(v) if v is not None else "-"

    results = []
    for oid, shape, msg in found:
        n = O[oid]
        listing = g.value(n, O.forListing)
        required = sorted({local(r) for c in g.objects(listing, RDF.type)
                           for r in g.objects(c, O.requiresPackaging)}) if listing is not None else []
        results.append({
            "order": oid, "rule": shape, "message": msg,
            "customer": one(n, O.customerName),
            "dish": one(listing, O.dishName) if listing is not None else "-",
            "kitchen": one(g.value(listing, O.publishedBy), O.kitchenName) if listing is not None else "-",
            "status": one(n, O.orderStatus), "delivered_at": one(n, O.deliveredAt),
            "pack_used": one(n, O.packedInUsed), "pack_required": ", ".join(required) or "-",
            "evidence": one(n, O.packEvidence),
        })
    if a.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return
    print(f"{len(results)} violation(s) found.")
    for r in results:
        print(f"\n{r['order']}  [{r['rule']}]\n  {r['message']}\n"
              f"  customer: {r['customer']} | dish: {r['dish']} | kitchen: {r['kitchen']}\n"
              f"  status: {r['status']} | delivered at: {r['delivered_at']}\n"
              f"  pack used: {r['pack_used']} | pack required: {r['pack_required']}\n"
              f"  evidence: {r['evidence']}")


def cmd_schema(a):
    from rdflib import RDF
    g = load_graph(a.graph)
    classes, props = {}, {}
    for s, o in g.subject_objects(RDF.type):
        if str(o).startswith(NS):
            classes[local(o)] = classes.get(local(o), 0) + 1
    for s, p, o in g:
        if str(p).startswith(NS):
            props.setdefault(local(p), [0, local(s), local(o)])[0] += 1
    print(f"PREFIX ooty: <{NS}>\n\nClasses (instances):")
    for c, n in sorted(classes.items()):
        print(f"  ooty:{c}  ({n})")
    print("\nProperties (uses; example subject -> object):")
    for p, (n, s, o) in sorted(props.items()):
        print(f"  ooty:{p}  ({n}; {s} -> {o[:60]})")


def cmd_query(a):
    rdflib = rdf()
    from rdflib import RDF
    text = Path(a.file).read_text(encoding="utf-8") if a.file else a.sparql
    if not text:
        die("Give the query with --sparql or --file.")
    body = re.sub(r"#[^\n]*", "", text)
    if not re.search(r"\b(SELECT|ASK)\b", body, re.I) or re.search(
            r"\b(INSERT|DELETE|LOAD|CLEAR|DROP|CREATE|COPY|MOVE|ADD)\b", body, re.I):
        die("Only read-only SELECT or ASK queries are allowed.")
    g = load_graph(a.graph)
    ns = {"ooty": rdflib.Namespace(NS), "rdf": RDF, "rdfs": rdflib.RDFS, "xsd": rdflib.XSD}
    try:
        res = g.query(text, initNs=ns)
    except Exception as e:  # malformed SPARQL: report and let the agent retry
        die(f"Query failed: {e}")
    if res.type == "ASK":
        print(f"ASK result: {res.askAnswer}")
        return
    rows = list(res)
    print("\t".join(str(v) for v in res.vars))
    for row in rows[:a.limit]:
        print("\t".join("" if v is None else local(v) for v in row))
    print(f"\n{len(rows)} row(s)" + (f" (showing first {a.limit})" if len(rows) > a.limit else "") + ".")
    if not rows:
        print("No matching facts in the graph. Do not guess an answer.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("candidates", help="match chat lines to kitchens, listings and candidate orders")
    s.add_argument("--sql", required=True); s.add_argument("--chat", required=True)
    s.add_argument("--out", default="candidates.json"); s.set_defaults(fn=cmd_candidates)
    s = sub.add_parser("build", help="build graph.ttl from SQL + validated extraction")
    s.add_argument("--sql", required=True); s.add_argument("--chat", required=True)
    s.add_argument("--extracted", default="extracted.json"); s.add_argument("--out", default="graph.ttl")
    s.add_argument("--ontology", default=str(ASSETS / "ontology.ttl"))
    s.add_argument("--policy", default=str(ASSETS / "packaging_policy.ttl")); s.set_defaults(fn=cmd_build)
    s = sub.add_parser("check", help="run the SHACL rules and list violations")
    s.add_argument("--graph", default="graph.ttl"); s.add_argument("--shapes", default=str(ASSETS / "shapes.ttl"))
    s.add_argument("--json", action="store_true"); s.set_defaults(fn=cmd_check)
    s = sub.add_parser("schema", help="list classes and properties for writing queries")
    s.add_argument("--graph", default="graph.ttl"); s.set_defaults(fn=cmd_schema)
    s = sub.add_parser("query", help="run one read-only SPARQL query")
    s.add_argument("--graph", default="graph.ttl"); s.add_argument("--sparql"); s.add_argument("--file")
    s.add_argument("--limit", type=int, default=200); s.set_defaults(fn=cmd_query)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
