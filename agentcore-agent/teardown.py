#!/usr/bin/env python3
"""Delete everything setup_all.py created. Run `agentcore destroy` in this folder first
to remove the agent itself, then:   python teardown.py"""
import json
import os
from pathlib import Path

import boto3

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "aws_resources.json"
state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
REGION = os.environ.get("AWS_REGION") or boto3.session.Session().region_name or "us-east-1"


def client(name):
    return boto3.client(name, region_name=REGION)


def attempt(label, fn):
    try:
        fn()
        print("deleted:", label)
    except Exception as e:  # keep going so one failure does not strand the rest
        print(f"skipped: {label} ({type(e).__name__}: {str(e)[:120]})")


def delete_bucket():
    b = boto3.resource("s3", region_name=REGION).Bucket(state["docs_bucket"])
    b.objects.all().delete()
    b.delete()


def delete_database():
    rds = client("rds")
    rds.delete_db_instance(DBInstanceIdentifier=state["instance_id"], SkipFinalSnapshot=True)
    rds.get_waiter("db_instance_deleted").wait(DBInstanceIdentifier=state["instance_id"])
    rds.delete_db_cluster(DBClusterIdentifier=state["cluster_id"], SkipFinalSnapshot=True)


if not state:
    raise SystemExit("aws_resources.json not found; nothing to delete.")
ba, s3v, iam = client("bedrock-agent"), client("s3vectors"), boto3.client("iam")
if state.get("agent_role_name"):
    attempt("agent tool policy", lambda: iam.delete_role_policy(
        RoleName=state["agent_role_name"], PolicyName="ooty-rasoi-tools"))
if state.get("data_source_id"):
    attempt("knowledge base data source", lambda: ba.delete_data_source(
        knowledgeBaseId=state["kb_id"], dataSourceId=state["data_source_id"]))
if state.get("kb_id"):
    attempt("knowledge base", lambda: ba.delete_knowledge_base(knowledgeBaseId=state["kb_id"]))
if state.get("vector_index"):
    attempt("vector index", lambda: s3v.delete_index(
        vectorBucketName=state["vector_bucket"], indexName=state["vector_index"]))
    attempt("vector bucket", lambda: s3v.delete_vector_bucket(vectorBucketName=state["vector_bucket"]))
if state.get("docs_bucket"):
    attempt("documents bucket", delete_bucket)
if state.get("kb_role_name"):
    attempt("knowledge base role policy", lambda: iam.delete_role_policy(
        RoleName=state["kb_role_name"], PolicyName="kb-access"))
    attempt("knowledge base role", lambda: iam.delete_role(RoleName=state["kb_role_name"]))
if state.get("agent_secret_arn"):
    attempt("read-only user secret", lambda: client("secretsmanager").delete_secret(
        SecretId=state["agent_secret_arn"], ForceDeleteWithoutRecovery=True))
if state.get("cluster_id"):
    print("Deleting the database (takes several minutes)...")
    attempt("Aurora instance and cluster", delete_database)
STATE_FILE.rename(STATE_FILE.with_suffix(".deleted.json"))
print("Finished. Check the AWS console to confirm nothing is left running.")
