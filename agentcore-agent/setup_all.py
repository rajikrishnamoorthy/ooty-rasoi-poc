#!/usr/bin/env python3
"""Create everything for the Ooty Rasoi SQL + knowledge-base agent.

Run from this folder:   python setup_all.py
Needs:  pip install boto3 bedrock-agentcore strands-agents bedrock-agentcore-starter-toolkit
        AWS credentials with admin-level rights, and a default VPC in the Region.

Steps (each is skipped on a re-run if already done; progress is saved in aws_resources.json):
  1. Aurora PostgreSQL Serverless v2 cluster with the Data API, loaded from the SQL file,
     plus a read-only database user for the agent
  2. S3 bucket with the unstructured files (.txt and .pdf)
  3. S3 vector bucket and index
  4. Bedrock Knowledge Base, data source and first sync
  5. Agent deployed to AgentCore Runtime, with permissions for both tools

These resources cost money while they exist. Run teardown.py when finished.
"""
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError, ParamValidationError

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SQL_FILE = ROOT / "structured" / "01_schema_and_seed.sql"
DOCS_DIR = ROOT / "unstructured"
STATE_FILE = HERE / "aws_resources.json"

REGION = os.environ.get("AWS_REGION") or boto3.session.Session().region_name or "us-east-1"
PREFIX = "ooty-rasoi"
DB_NAME = "ootyrasoi"
EMBED_MODEL = "amazon.titan-embed-text-v2:0"
EMBED_DIM = 1024
AGENT_NAME = "ooty_rasoi_agent"

state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}


def save(**kv):
    state.update(kv)
    STATE_FILE.write_text(json.dumps(state, indent=2))


def client(name):
    return boto3.client(name, region_name=REGION)


def code(e):
    return e.response["Error"]["Code"]


def say(msg):
    print(f"\n=== {msg} ===", flush=True)


# ---------------------------------------------------------------- 1. database
def run_sql(sql, secret=None):
    rdsdata = client("rds-data")
    for _ in range(30):
        try:
            return rdsdata.execute_statement(
                resourceArn=state["cluster_arn"],
                secretArn=secret or state["master_secret_arn"],
                database=DB_NAME, sql=sql)
        except ClientError as e:
            if "resum" in str(e).lower():  # serverless cluster waking up
                time.sleep(10)
                continue
            raise
    raise RuntimeError("Database did not become reachable through the Data API.")


def step_database():
    say("1/5 Aurora PostgreSQL (takes about 10-15 minutes the first time)")
    rds = client("rds")
    cid, iid = f"{PREFIX}-cluster", f"{PREFIX}-instance"
    if "cluster_arn" not in state:
        base = dict(DBClusterIdentifier=cid, Engine="aurora-postgresql", DatabaseName=DB_NAME,
                    MasterUsername="postgres", ManageMasterUserPassword=True,
                    EnableHttpEndpoint=True, StorageEncrypted=True)
        last = None
        for scaling in ({"MinCapacity": 0, "MaxCapacity": 1, "SecondsUntilAutoPause": 300},
                        {"MinCapacity": 0.5, "MaxCapacity": 1}):
            try:
                rds.create_db_cluster(**base, ServerlessV2ScalingConfiguration=scaling)
                last = None
                break
            except ParamValidationError as e:
                last = e
            except ClientError as e:
                if code(e) == "DBClusterAlreadyExistsFault":
                    last = None
                    break
                if code(e) not in ("InvalidParameterValue", "InvalidParameterCombination"):
                    raise
                last = e
        if last:
            raise last
        try:
            rds.create_db_instance(DBInstanceIdentifier=iid, DBClusterIdentifier=cid,
                                   Engine="aurora-postgresql", DBInstanceClass="db.serverless")
        except ClientError as e:
            if code(e) != "DBInstanceAlreadyExists":
                raise
        print("Waiting for the database to become available...")
        rds.get_waiter("db_instance_available").wait(
            DBInstanceIdentifier=iid, WaiterConfig={"Delay": 30, "MaxAttempts": 80})
        c = rds.describe_db_clusters(DBClusterIdentifier=cid)["DBClusters"][0]
        save(cluster_id=cid, instance_id=iid, cluster_arn=c["DBClusterArn"],
             master_secret_arn=c["MasterUserSecret"]["SecretArn"])
    print("Cluster:", state["cluster_arn"])

    exists = run_sql("SELECT to_regclass('public.kitchens')::text")["records"][0][0]
    if exists.get("isNull"):
        text = re.sub(r"--[^\n]*", "", SQL_FILE.read_text(encoding="utf-8"))
        statements = [s.strip() for s in text.split(";") if s.strip()]
        for s in statements:
            run_sql(s)
        print(f"Loaded {len(statements)} SQL statements from {SQL_FILE.name}.")
    else:
        print("Tables already loaded.")

    if "agent_secret_arn" not in state:
        pw = secrets.token_urlsafe(24)
        run_sql("DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_ro') "
                "THEN CREATE ROLE agent_ro LOGIN; END IF; END $$")
        run_sql(f"ALTER ROLE agent_ro PASSWORD '{pw}'")
        run_sql("GRANT USAGE ON SCHEMA public TO agent_ro")
        run_sql("GRANT SELECT ON ALL TABLES IN SCHEMA public TO agent_ro")
        sm = client("secretsmanager")
        body = json.dumps({"username": "agent_ro", "password": pw})
        name = f"{PREFIX}/agent-read-only"
        try:
            arn = sm.create_secret(Name=name, SecretString=body)["ARN"]
        except ClientError as e:
            if code(e) != "ResourceExistsException":
                raise
            arn = sm.put_secret_value(SecretId=name, SecretString=body)["ARN"]
        save(agent_secret_arn=arn)
    n = run_sql("SELECT count(*) FROM orders", secret=state["agent_secret_arn"])["records"][0][0]["longValue"]
    print(f"Read-only user works: {n} orders visible.")


# -------------------------------------------------------------- 2. documents
def step_documents():
    say("2/5 S3 bucket with the unstructured files")
    s3 = client("s3")
    account = client("sts").get_caller_identity()["Account"]
    bucket = state.get("docs_bucket") or f"{PREFIX}-docs-{account}-{REGION}"
    try:
        if REGION == "us-east-1":
            s3.create_bucket(Bucket=bucket)
        else:
            s3.create_bucket(Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": REGION})
    except ClientError as e:
        if code(e) not in ("BucketAlreadyOwnedByYou",):
            raise
    files = sorted(p for p in DOCS_DIR.iterdir() if p.suffix.lower() in (".txt", ".pdf"))
    if not files:
        sys.exit(f"No .txt or .pdf files found in {DOCS_DIR}")
    for p in files:
        s3.upload_file(str(p), bucket, p.name)
        print("Uploaded", p.name)
    save(docs_bucket=bucket, account=account)


# ---------------------------------------------------------------- 3. vectors
def step_vectors():
    say("3/5 S3 vector bucket and index")
    s3v = client("s3vectors")
    vb, idx = f"{PREFIX}-vectors-{state['account']}", f"{PREFIX}-index"
    try:
        s3v.create_vector_bucket(vectorBucketName=vb)
    except ClientError as e:
        if code(e) != "ConflictException":
            raise
    try:
        s3v.create_index(vectorBucketName=vb, indexName=idx, dataType="float32",
                         dimension=EMBED_DIM, distanceMetric="cosine",
                         metadataConfiguration={"nonFilterableMetadataKeys":
                                                ["AMAZON_BEDROCK_TEXT", "AMAZON_BEDROCK_METADATA"]})
    except ClientError as e:
        if code(e) != "ConflictException":
            raise
    arn = s3v.get_index(vectorBucketName=vb, indexName=idx)["index"]["indexArn"]
    save(vector_bucket=vb, vector_index=idx, vector_index_arn=arn)
    print("Index:", arn)


# --------------------------------------------------------- 4. knowledge base
def step_knowledge_base():
    say("4/5 Bedrock Knowledge Base")
    iam, ba = boto3.client("iam"), client("bedrock-agent")
    account, role_name = state["account"], f"{PREFIX}-kb-role"
    model_arn = f"arn:aws:bedrock:{REGION}::foundation-model/{EMBED_MODEL}"
    if "kb_role_arn" not in state:
        trust = {"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Principal": {"Service": "bedrock.amazonaws.com"},
            "Action": "sts:AssumeRole",
            "Condition": {"StringEquals": {"aws:SourceAccount": account}}}]}
        try:
            arn = iam.create_role(RoleName=role_name, AssumeRolePolicyDocument=json.dumps(trust))["Role"]["Arn"]
        except ClientError as e:
            if code(e) != "EntityAlreadyExists":
                raise
            arn = iam.get_role(RoleName=role_name)["Role"]["Arn"]
        vb_arn = state["vector_index_arn"].split("/index/")[0]
        policy = {"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": "bedrock:InvokeModel", "Resource": model_arn},
            {"Effect": "Allow", "Action": ["s3:GetObject", "s3:ListBucket"],
             "Resource": [f"arn:aws:s3:::{state['docs_bucket']}", f"arn:aws:s3:::{state['docs_bucket']}/*"]},
            {"Effect": "Allow", "Action": "s3vectors:*", "Resource": [vb_arn, f"{vb_arn}/*"]}]}
        iam.put_role_policy(RoleName=role_name, PolicyName="kb-access", PolicyDocument=json.dumps(policy))
        save(kb_role_name=role_name, kb_role_arn=arn)
        time.sleep(15)  # let the new role propagate

    if "kb_id" not in state:
        name = f"{PREFIX}-kb"
        for attempt in range(8):
            try:
                kb = ba.create_knowledge_base(
                    name=name, roleArn=state["kb_role_arn"],
                    knowledgeBaseConfiguration={"type": "VECTOR", "vectorKnowledgeBaseConfiguration": {
                        "embeddingModelArn": model_arn,
                        "embeddingModelConfiguration": {"bedrockEmbeddingModelConfiguration": {
                            "dimensions": EMBED_DIM, "embeddingDataType": "FLOAT32"}}}},
                    storageConfiguration={"type": "S3_VECTORS", "s3VectorsConfiguration": {
                        "indexArn": state["vector_index_arn"]}})["knowledgeBase"]
                save(kb_id=kb["knowledgeBaseId"], kb_arn=kb["knowledgeBaseArn"])
                break
            except ClientError as e:
                if code(e) == "ConflictException":
                    for k in ba.list_knowledge_bases(maxResults=100)["knowledgeBaseSummaries"]:
                        if k["name"] == name:
                            kb = ba.get_knowledge_base(knowledgeBaseId=k["knowledgeBaseId"])["knowledgeBase"]
                            save(kb_id=kb["knowledgeBaseId"], kb_arn=kb["knowledgeBaseArn"])
                    break
                if code(e) in ("ValidationException", "AccessDeniedException") and attempt < 7:
                    print("  role not ready yet, retrying:", e.response["Error"]["Message"][:120])
                    time.sleep(10)
                    continue
                raise
    while ba.get_knowledge_base(knowledgeBaseId=state["kb_id"])["knowledgeBase"]["status"] == "CREATING":
        time.sleep(5)
    print("Knowledge base:", state["kb_id"])

    if "data_source_id" not in state:
        ds = ba.create_data_source(
            knowledgeBaseId=state["kb_id"], name=f"{PREFIX}-docs",
            dataSourceConfiguration={"type": "S3", "s3Configuration": {
                "bucketArn": f"arn:aws:s3:::{state['docs_bucket']}"}})["dataSource"]
        save(data_source_id=ds["dataSourceId"])
    job = ba.start_ingestion_job(knowledgeBaseId=state["kb_id"],
                                 dataSourceId=state["data_source_id"])["ingestionJob"]
    while job["status"] not in ("COMPLETE", "FAILED", "STOPPED"):
        time.sleep(10)
        job = ba.get_ingestion_job(knowledgeBaseId=state["kb_id"], dataSourceId=state["data_source_id"],
                                   ingestionJobId=job["ingestionJobId"])["ingestionJob"]
    print("Sync", job["status"], json.dumps(job.get("statistics", {})))
    if job["status"] != "COMPLETE":
        sys.exit(f"Knowledge base sync did not complete: {job.get('failureReasons')}")


# ------------------------------------------------------------------ 5. agent
def sh(*cmd):
    print("$", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=HERE, check=True)


def step_agent():
    say("5/5 Agent on AgentCore Runtime")
    env = {"DB_CLUSTER_ARN": state["cluster_arn"], "DB_SECRET_ARN": state["agent_secret_arn"],
           "DB_NAME": DB_NAME, "KNOWLEDGE_BASE_ID": state["kb_id"], "APP_REGION": REGION}
    if os.environ.get("MODEL_ID"):
        env["MODEL_ID"] = os.environ["MODEL_ID"]
    env_args = sum((["--env", f"{k}={v}"] for k, v in env.items()), [])
    try:
        sh("agentcore", "configure", "--entrypoint", "agent.py", "--name", AGENT_NAME,
           "--requirements-file", "requirements.txt", "--region", REGION,
           "--non-interactive", "--disable-memory")
        sh("agentcore", "launch", *env_args)
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        print(f"\nThe agentcore command failed ({e}). The database and knowledge base are ready.\n"
              "Check `agentcore --help` for your toolkit version, then deploy by hand with these\n"
              "environment variables:\n  " + "\n  ".join(f"{k}={v}" for k, v in env.items()))
        sys.exit(1)

    cfg = HERE / ".bedrock_agentcore.yaml"
    m = re.search(r"execution_role:\s*['\"]?(arn:aws[\w-]*:iam::\d+:role/[\w+=,.@/-]+)",
                  cfg.read_text() if cfg.exists() else "")
    policy = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": "rds-data:ExecuteStatement", "Resource": state["cluster_arn"]},
        {"Effect": "Allow", "Action": "secretsmanager:GetSecretValue", "Resource": state["agent_secret_arn"]},
        {"Effect": "Allow", "Action": "bedrock:Retrieve", "Resource": state["kb_arn"]},
        {"Effect": "Allow", "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
         "Resource": "*"}]}
    if not m:
        print("Could not find the agent's execution role in .bedrock_agentcore.yaml.\n"
              "Attach this inline policy to that role in the IAM console:\n" + json.dumps(policy, indent=2))
        return
    role = m.group(1).split("/")[-1]
    boto3.client("iam").put_role_policy(RoleName=role, PolicyName=f"{PREFIX}-tools",
                                        PolicyDocument=json.dumps(policy))
    save(agent_role_name=role)
    print("Tool permissions attached to", role)


if __name__ == "__main__":
    print(f"Region: {REGION}")
    if not SQL_FILE.exists():
        sys.exit(f"Missing {SQL_FILE}")
    step_database()
    step_documents()
    step_vectors()
    step_knowledge_base()
    step_agent()
    say("Done")
    print("Test it with:\n  agentcore invoke '{\"prompt\": \"Which orders are delivered, and were there "
          "any complaints about them?\"}'\nDelete everything later with:  python teardown.py")
