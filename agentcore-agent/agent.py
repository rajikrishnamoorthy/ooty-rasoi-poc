"""Ooty Rasoi agent for Amazon Bedrock AgentCore Runtime.

Two tools:
  query_database    read-only SQL on Aurora PostgreSQL through the RDS Data API
  search_documents  retrieval from a Bedrock Knowledge Base (chats, complaints, policies)

Configuration comes from environment variables set at deploy time by setup_all.py:
  DB_CLUSTER_ARN, DB_SECRET_ARN, DB_NAME, KNOWLEDGE_BASE_ID, APP_REGION, MODEL_ID (optional)
"""
import json
import os
import re

import boto3
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from strands import Agent, tool

REGION = os.environ.get("APP_REGION") or os.environ.get("AWS_REGION", "us-east-1")
rds = boto3.client("rds-data", region_name=REGION)
kb = boto3.client("bedrock-agent-runtime", region_name=REGION)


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
            resourceArn=os.environ["DB_CLUSTER_ARN"],
            secretArn=os.environ["DB_SECRET_ARN"],
            database=os.environ["DB_NAME"],
            sql=sql.strip().rstrip(";"),
            formatRecordsAs="JSON",
        )
    except Exception as e:  # return the error so the model can correct its SQL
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
            knowledgeBaseId=os.environ["KNOWLEDGE_BASE_ID"],
            retrievalQuery={"text": question},
            retrievalConfiguration={"vectorSearchConfiguration": {"numberOfResults": 5}},
        )
    except Exception as e:
        return f"Search failed: {e}"
    return json.dumps([
        {"text": x["content"]["text"],
         "source": x.get("location", {}).get("s3Location", {}).get("uri")}
        for x in r["retrievalResults"]
    ])


SYSTEM_PROMPT = (
    "You answer questions about the Ooty Rasoi home-food delivery business. "
    "Use query_database for exact records (orders, listings, kitchens, riders) and "
    "search_documents for chats, complaints, admin remarks and policies. "
    "Use both when a question needs both. Cite the rows and source files you used. "
    "If the tools return nothing relevant, say so; do not guess."
)

_model = os.environ.get("MODEL_ID")
agent = Agent(
    tools=[query_database, search_documents],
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
