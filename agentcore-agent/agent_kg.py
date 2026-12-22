"""Ooty Rasoi agent WITH a knowledge graph, for Amazon Bedrock AgentCore Runtime.

Same two tools as agent.py (SQL and document search) plus two graph tools:
  check_business_rules     runs the fixed SHACL rules over every order
  query_knowledge_graph    runs a read-only SPARQL query on the graph

The graph is bundled in graph_data.py, which deploy_kg_agent.py generates.
"""
import json
import os
import re

import boto3
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from rdflib import Graph, Namespace, RDF, RDFS, XSD
from strands import Agent, tool

from graph_data import GRAPH_TTL, SHAPES_TTL

REGION = os.environ.get("APP_REGION") or os.environ.get("AWS_REGION", "us-east-1")
rds = boto3.client("rds-data", region_name=REGION)
kb = boto3.client("bedrock-agent-runtime", region_name=REGION)

NS = "https://ooty-rasoi.example.org/ontology#"
OOTY, SH = Namespace(NS), Namespace("http://www.w3.org/ns/shacl#")
INIT_NS = {"ooty": OOTY, "rdf": RDF, "rdfs": RDFS, "xsd": XSD}
GRAPH = Graph().parse(data=GRAPH_TTL, format="turtle")
SHAPES = Graph().parse(data=SHAPES_TTL, format="turtle")


def _local(v):
    s = str(v)
    return s.split("#")[-1] if s.startswith(NS) else s


@tool
def query_database(sql: str) -> str:
    """Run one read-only SQL SELECT on the Postgres database and return the rows as JSON.

    Tables: kitchens, delivery_executives, listings, orders.
    If unsure of column names, first run:
    SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'

    Args:
        sql: A single SELECT (or WITH ... SELECT) statement.
    """
    if not re.match(r"^\s*(select|with)\b", sql, re.I) or ";" in sql.strip().rstrip(";"):
        return "Rejected: only a single SELECT statement is allowed."
    try:
        r = rds.execute_statement(
            resourceArn=os.environ["DB_CLUSTER_ARN"], secretArn=os.environ["DB_SECRET_ARN"],
            database=os.environ["DB_NAME"], sql=sql.strip().rstrip(";"), formatRecordsAs="JSON")
    except Exception as e:
        return f"Query failed: {e}"
    return r.get("formattedRecords", "[]")


@tool
def search_documents(question: str) -> str:
    """Search the knowledge base of WhatsApp chats, complaints, admin remarks,
    the kitchen SOP and FSSAI certificates. Returns relevant passages with their source file.

    Args:
        question: What to look for, in plain English.
    """
    try:
        r = kb.retrieve(
            knowledgeBaseId=os.environ["KNOWLEDGE_BASE_ID"], retrievalQuery={"text": question},
            retrievalConfiguration={"vectorSearchConfiguration": {"numberOfResults": 5}})
    except Exception as e:
        return f"Search failed: {e}"
    return json.dumps([{"text": x["content"]["text"],
                        "source": x.get("location", {}).get("s3Location", {}).get("uri")}
                       for x in r["retrievalResults"]])


@tool
def check_business_rules() -> str:
    """Run the fixed business rules over EVERY order in the knowledge graph and return all
    violations as JSON. Rules: eco-packaging (pack used must equal the pack required for the
    dish's food variety), delivered-order integrity (a Delivered order must have a delivery
    time, pickup time and rider), and the 5 km delivery radius.

    Use this for any question about packaging violations, policy breaches, unconfirmed
    deliveries or problems with orders. The result is complete: do not add or drop entries.
    Counts and rupee totals per rule are precomputed in the result: report those figures
    as given and never add up the individual amounts yourself.
    """
    found = set()
    for shape in SHAPES.subjects(RDF.type, SH.NodeShape):
        target = SHAPES.value(shape, SH.targetClass)
        focus = set(GRAPH.subjects(RDF.type, target)) if target else None
        for c in SHAPES.objects(shape, SH.sparql):
            for row in GRAPH.query(str(SHAPES.value(c, SH.select)), initNs=INIT_NS):
                if focus is None or row[0] in focus:
                    found.add((row[0], _local(shape)))
        for prop in SHAPES.objects(shape, SH.property):
            path, mx = SHAPES.value(prop, SH.path), SHAPES.value(prop, SH.maxInclusive)
            if path is not None and mx is not None:
                for node in (focus or set(GRAPH.subjects(path, None))):
                    if any(v.toPython() > mx.toPython() for v in GRAPH.objects(node, path)):
                        found.add((node, _local(shape)))
    out, counts, totals = [], {}, {}
    for node, rule in sorted(found):
        counts[rule] = counts.get(rule, 0) + 1
        totals[rule] = totals.get(rule, 0.0) + float(GRAPH.value(node, OOTY.amountInr))
        listing = GRAPH.value(node, OOTY.forListing)
        val = lambda s, p: _local(GRAPH.value(s, p)) if s is not None and GRAPH.value(s, p) is not None else None
        out.append({
            "order": _local(node), "rule": rule, "customer": val(node, OOTY.customerName),
            "dish": val(listing, OOTY.dishName),
            "kitchen": val(GRAPH.value(listing, OOTY.publishedBy), OOTY.kitchenName) if listing is not None else None,
            "amount_inr": float(GRAPH.value(node, OOTY.amountInr)),
            "pack_used": sorted(_local(p) for p in GRAPH.objects(node, OOTY.packedInUsed)),
            "pack_required": sorted({_local(r) for c in GRAPH.objects(listing, RDF.type)
                                     for r in GRAPH.objects(c, OOTY.requiresPackaging)}),
            "evidence": val(node, OOTY.packEvidence)})
    return json.dumps({"violation_counts_by_rule": counts, "total_amount_inr_by_rule": totals, "violations": out})


@tool
def query_knowledge_graph(sparql: str) -> str:
    """Run one read-only SPARQL SELECT on the knowledge graph and return rows as JSON.
    The graph links every order to its listing, kitchen, rider, the pack it was actually
    packed in (extracted from the WhatsApp chat) and the pack its food variety requires.
    Use it for counts, sums and lists that need those links. Prefix `ooty:` is predefined.

    Classes: ooty:Order, ooty:Listing, ooty:Kitchen, ooty:DeliveryExecutive,
      ooty:ApprovedExecutive, ooty:HotSemiSolidDish, ooty:ColdLiquidDish, ooty:DryCrispySnack,
      ooty:AmbientSweetDish, ooty:DryCondiment, ooty:CompliantEcoPack, ooty:ProhibitedPack.
    Order properties: ooty:forListing, ooty:customerName, ooty:deliveryAddress, ooty:quantity,
      ooty:orderStatus, ooty:amountInr, ooty:distanceKm, ooty:wasDeliveredBy, ooty:pickedUpAt,
      ooty:deliveredAt, ooty:packedInUsed, ooty:packEvidence.
    Listing properties: rdf:type (its food-variety class), ooty:publishedBy, ooty:dishName,
      ooty:priceInr, ooty:remainingQty, ooty:listingDate.
    Kitchen properties: ooty:kitchenName, ooty:cookName, ooty:community, ooty:contactPhone.
    Food-variety class property: ooty:requiresPackaging (the mandated pack).

    Example, orders packed in the wrong pack with their value:
      SELECT ?order ?amt WHERE { ?order ooty:forListing ?l ; ooty:packedInUsed ?used ;
        ooty:amountInr ?amt . ?l a ?cls . ?cls ooty:requiresPackaging ?req . FILTER(?used != ?req) }

    Args:
        sparql: A single SELECT or ASK query.
    """
    body = re.sub(r"#[^\n]*", "", sparql)
    if not re.search(r"\b(SELECT|ASK)\b", body, re.I) or re.search(
            r"\b(INSERT|DELETE|LOAD|CLEAR|DROP|CREATE|COPY|MOVE|ADD)\b", body, re.I):
        return "Rejected: only read-only SELECT or ASK queries are allowed."
    try:
        res = GRAPH.query(sparql, initNs=INIT_NS)
    except Exception as e:
        return f"Query failed: {e}"
    if res.type == "ASK":
        return json.dumps({"ask": res.askAnswer})
    rows = [{str(v): (None if row[v] is None else _local(row[v])) for v in res.vars} for row in res]
    return json.dumps({"row_count": len(rows), "rows": rows[:300]})


SYSTEM_PROMPT = (
    "You answer questions about the Ooty Rasoi home-food delivery business. "
    "For anything about packaging compliance, policy violations, which pack an order used or "
    "needed, or whether a delivery is confirmed, use check_business_rules or "
    "query_knowledge_graph first: the graph already links chat evidence to orders and covers "
    "every order. Use query_database for other exact records and search_documents for "
    "complaints, admin remarks and policy wording. Cite the order IDs and evidence you used. "
    "Never do arithmetic yourself: use the totals a tool returns, or a SUM/COUNT in a query. "
    "If the tools return nothing relevant, say so; do not guess."
)

_model = os.environ.get("MODEL_ID")
agent = Agent(
    tools=[check_business_rules, query_knowledge_graph, query_database, search_documents],
    system_prompt=SYSTEM_PROMPT,
    **({"model": _model} if _model else {}),
)

app = BedrockAgentCoreApp()


@app.entrypoint
def invoke(payload):
    result = agent(payload.get("prompt", ""))
    return {"result": result.message}


if __name__ == "__main__":
    app.run()
