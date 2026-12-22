#!/usr/bin/env python3
"""Replace the data in the EXISTING Aurora database and knowledge base. Creates nothing new.

Run from the agentcore-agent folder:
    python update_data.py              load the large dataset from ../large
    python update_data.py ..           go back to the original small dataset

It reads aws_resources.json (written by setup_all.py) to find the cluster, bucket and
knowledge base, then:
  1. drops and reloads the four tables from <data>/structured/01_schema_and_seed.sql
  2. overwrites the .txt files in the documents bucket from <data>/unstructured/
     (the SOP and FSSAI PDFs already in the bucket are left as they are)
  3. re-syncs the knowledge base
The agent itself is not changed or redeployed.
"""
import json
import os
import re
import sys
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

HERE = Path(__file__).resolve().parent
DATA = (HERE / (sys.argv[1] if len(sys.argv) > 1 else "../large")).resolve()
STATE_FILE = HERE / "aws_resources.json"
DB_NAME = "ootyrasoi"
REGION = os.environ.get("AWS_REGION") or boto3.session.Session().region_name or "us-east-1"

if not STATE_FILE.exists():
    sys.exit("aws_resources.json not found. Run this from the agentcore-agent folder used for setup_all.py.")
state = json.loads(STATE_FILE.read_text())
sql_file = DATA / "structured" / "01_schema_and_seed.sql"
docs = sorted((DATA / "unstructured").glob("*.txt"))
if not sql_file.exists() or not docs:
    sys.exit(f"Expected {sql_file} and .txt files in {DATA / 'unstructured'}")


def client(name):
    return boto3.client(name, region_name=REGION)


def run_sql(sql, secret=None):
    rdsdata = client("rds-data")
    for _ in range(30):
        try:
            return rdsdata.execute_statement(resourceArn=state["cluster_arn"],
                                             secretArn=secret or state["master_secret_arn"],
                                             database=DB_NAME, sql=sql)
        except ClientError as e:
            if "resum" in str(e).lower():  # serverless cluster waking up
                print("  database is waking up, waiting...")
                time.sleep(10)
                continue
            raise
    raise RuntimeError("Database did not become reachable through the Data API.")


print(f"Region {REGION} | data from {DATA}")

print("\n=== 1/3 Reload the database ===")
for table in ("orders", "listings", "delivery_executives", "kitchens"):
    run_sql(f"DROP TABLE IF EXISTS {table} CASCADE")
text = re.sub(r"--[^\n]*", "", sql_file.read_text(encoding="utf-8"))
statements = [s.strip() for s in text.split(";") if s.strip()]
for i, s in enumerate(statements, 1):
    run_sql(s)
    print(f"  statement {i}/{len(statements)}", end="\r")
run_sql("GRANT SELECT ON ALL TABLES IN SCHEMA public TO agent_ro")
count = lambda t: run_sql(f"SELECT count(*) FROM {t}", secret=state["agent_secret_arn"])["records"][0][0]["longValue"]
print(f"Loaded: {count('kitchens')} kitchens, {count('listings')} listings, {count('orders')} orders "
      "(checked with the agent's read-only user).")

print("\n=== 2/3 Replace the text files in the documents bucket ===")
s3 = client("s3")
for p in docs:
    s3.upload_file(str(p), state["docs_bucket"], p.name)
    print(f"  uploaded {p.name} ({p.stat().st_size // 1024} KB)")

print("\n=== 3/3 Re-sync the knowledge base ===")
ba = client("bedrock-agent")
job = ba.start_ingestion_job(knowledgeBaseId=state["kb_id"], dataSourceId=state["data_source_id"])["ingestionJob"]
while job["status"] not in ("COMPLETE", "FAILED", "STOPPED"):
    time.sleep(10)
    job = ba.get_ingestion_job(knowledgeBaseId=state["kb_id"], dataSourceId=state["data_source_id"],
                               ingestionJobId=job["ingestionJobId"])["ingestionJob"]
print("Sync", job["status"], json.dumps(job.get("statistics", {})))
if job["status"] != "COMPLETE":
    sys.exit(f"Sync did not complete: {job.get('failureReasons')}")
print("\nDone. The agent now answers from the new data; no redeploy needed.")
