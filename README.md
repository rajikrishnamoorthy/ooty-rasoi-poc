# Ooty Rasoi POC

An ontology and knowledge-graph proof of concept for a community home-food
delivery business, built to accompany the
[“AWS Context and the Ontology of Ooty Rasoi”](https://www.techtalesworld.com/post/aws-context-and-the-ontology-of-ooty-rasoi)
story series on Tech Storytelling.

## Why this exists

A delivery app's database knows kitchens, listings, riders and orders. It does
not know what the business knows: that hot, ghee-rich food must travel in a
bagasse bowl, that a delivered order must have a delivery time, or that a
kitchen may only sell what its licence covers. Those rules live in documents,
chats and people's heads.

This POC makes that domain knowledge explicit — as an ontology, a knowledge
graph and machine-checkable rules — and shows what changes when an AI agent can
use it:

- **Baseline agent** (`agentcore-agent/agent.py`): answers questions with
  read-only SQL over Aurora PostgreSQL plus document retrieval from a Bedrock
  Knowledge Base.
- **Knowledge-graph agent** (`agentcore-agent/agent_kg.py`): the same two
  tools, plus SPARQL over the graph and fixed SHACL business-rule checks over
  every order.

## The business rules

The graph is checked against three fixed rules
(`semantic/07_ooty_rasoi_shacl.ttl`):

1. **Eco-packaging** — the pack actually used for an order must be the pack
   required for that dish's food variety (for example, hot semi-solids such as
   sweet pongal require a 350 GSM bagasse bowl).
2. **Delivered-order integrity** — an order marked “Delivered” must have a
   pickup time, a delivery time and a delivery executive.
3. **Delivery radius** — no order may be delivered beyond 5.0 km from the
   kitchen.

The interesting part is where the facts come from. The pack actually used is
often mentioned only in a WhatsApp message, with no database key. The POC
grounds those messages onto structured records — sender phone → kitchen →
that day's listing → the named customer's order → the pack that was used — and
only then applies the rules.

## How it works

```text
Structured data                 Unstructured evidence
(SQL: kitchens, listings,       (WhatsApp chats, complaints,
 riders, orders)                 SOP, licence dossier)
        \                              /
         \                            /
          Grounding: phone → kitchen → listing → order → pack used
                              |
                    Ontology + knowledge graph
                    (classes, relationships, rules)
                              |
                    SHACL checks over every order
                              |
              Answers with evidence, not guesses
```

The ontology (`semantic/06_ooty_rasoi_ontology.ttl`) names the domain
concepts — kitchens, listings and their food-variety classes, eco-pack types,
allergens, orders, complaints and doorstep notes — and how they relate. The
knowledge graph fills that page with real instances from the data. The SHACL
shapes turn the business rules into checks a machine can run over every order,
every time, instead of relying on an agent to remember them.

## Questions this POC can answer

- Which orders broke the eco-packaging rule, and what evidence shows it?
- Which “delivered” orders are missing a pickup time, delivery time or rider?
- Which deliveries went beyond the 5 km radius?
- What did a kitchen list on a given day, who ordered it, and how was it
  packed?
- What does the SOP require for a dish like sweet pongal, murukku or garlic
  powder?

Every answer is expected to cite its evidence — order IDs, database rows,
source files or the exact chat line — rather than being generated from memory.

## Datasets

Two datasets are included:

- **Sample dataset** (`structured/` + `unstructured/`): a small, readable set
  for understanding the model and running the local verification.
- **Large dataset** (`large/`): a bigger SQL seed and WhatsApp export, with a
  reference extraction and answer key for checking the graph build at scale.

## Repository layout

| Path | What it contains |
| --- | --- |
| `structured/` | Small sample schema and seed data (`kitchens`, `delivery_executives`, `listings`, `orders`) |
| `unstructured/` | WhatsApp export, admin remarks/complaints, kitchen SOP and FSSAI dossier (Markdown) |
| `semantic/` | The OWL ontology (`06_…`), SHACL shapes (`07_…`) and generated instance data (`08_…`) |
| `phase1_verify.py` | Local, no-AWS verification: builds the graph from SQL + chat and runs the SHACL checks |
| `large/` | A larger dataset (SQL + chat) with reference extraction and answer key |
| `agentcore-agent/` | Amazon Bedrock AgentCore agents, setup/teardown scripts and the bundled graph |
| `agentcore-agent/kg/` | Knowledge-graph toolkit (`scripts/kg.py`), ontology/rule assets and `SKILL.md` |

## Quick start: local verification (no AWS)

```bash
pip install rdflib pyshacl
python3 phase1_verify.py
```

This loads the sample SQL into in-memory SQLite, grounds the WhatsApp messages
onto the records, writes `semantic/08_instance_data.ttl`, validates it with
the SHACL shapes and prints the violations it finds.

## Knowledge-graph toolkit

`agentcore-agent/kg/scripts/kg.py` builds and queries the graph in steps
(only dependency: `rdflib`):

```bash
python agentcore-agent/kg/scripts/kg.py candidates \
  --sql structured/01_schema_and_seed.sql \
  --chat unstructured/02_whatsapp_export.txt \
  --out candidates.json
# …extract dish classes and pack links into extracted.json (see SKILL.md)…
python agentcore-agent/kg/scripts/kg.py build --help
python agentcore-agent/kg/scripts/kg.py check --help
python agentcore-agent/kg/scripts/kg.py query --help
```

See `agentcore-agent/kg/SKILL.md` for the full workflow and the ground rules
for answering questions from the graph with evidence.

## Running the agents on AWS

The AgentCore agents need AWS resources (Aurora PostgreSQL Serverless v2, S3,
a Bedrock Knowledge Base and AgentCore Runtime). The setup script creates
them and records what it created locally:

```bash
cd agentcore-agent
pip install boto3 bedrock-agentcore strands-agents bedrock-agentcore-starter-toolkit
python setup_all.py        # baseline SQL + knowledge-base agent
python deploy_kg_agent.py  # second agent with the knowledge graph
```

> **Cost warning:** these resources cost money while they exist. When you are
> finished, destroy the agent with the AgentCore CLI and run
> `python teardown.py` to delete what setup created. Review the scripts and
> use an AWS account/region you are comfortable experimenting in.

Deployment state files that contain account-specific resource identifiers
(`aws_resources.json`, `.bedrock_agentcore.yaml`, `setup.log`) are deliberately
not committed to this repository; setup recreates them locally.

## Data note

Ooty Rasoi, Emerald Springs and Ruby Towers are a fictional/sample scenario
created for this proof of concept and the accompanying story series. Treat the
names, phone numbers, licence numbers and orders as sample data, not real
business records.

## The story

This code accompanies the Meenu story series on Tech Storytelling, which
explains the ideas — taxonomy, ontology, knowledge graph and AWS Context —
through the Emerald Springs and Ruby Towers community kitchens:

- [Part 1](https://www.techtalesworld.com/post/aws-context-and-the-ontology-of-ooty-rasoi)
- [Part 2](https://www.techtalesworld.com/post/aws-context-and-the-ontology-of-ooty-rasoi-1)
- [Part 3](https://www.techtalesworld.com/post/aws-context-and-the-ontology-of-ooty-rasoi-2)
- [Part 4](https://www.techtalesworld.com/post/aws-context-and-the-ontology-of-ooty-rasoi-3)
- [Part 5](https://www.techtalesworld.com/post/aws-context-and-the-ontology-of-ooty-rasoi-4)
