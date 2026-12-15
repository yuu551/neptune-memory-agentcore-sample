"""検証用のAgentCore Runtimeをデプロイ、呼び出し、削除するCLI。"""

import argparse
import json
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import boto3
from botocore.config import Config

parser = argparse.ArgumentParser(description="NeptuneMemoryをAgentCore Runtimeで試す")
commands = parser.add_subparsers(dest="mode", required=True)
commands.add_parser("deploy")
ask = commands.add_parser("ask")
ask.add_argument("--record", action="store_true", help="登録用のツールも有効にする")
ask.add_argument("prompt")
commands.add_parser("cleanup")
args = parser.parse_args()
mode = args.mode

region = "us-east-1"
session = boto3.Session(region_name=region)
account = session.client("sts").get_caller_identity()["Account"]
control = session.client("bedrock-agentcore-control")
runtime = session.client(
    "bedrock-agentcore", config=Config(read_timeout=240, retries={"total_max_attempts": 1})
)
iam, ecr = session.client("iam"), session.client("ecr")
logs = session.client("logs")
state = Path(".nm-runtime.json")
data = json.loads(state.read_text()) if state.exists() else {}
name = data.get("name", "nmdemo" + uuid.uuid4().hex[:12])
if not re.fullmatch("nmdemo[0-9a-f]{12}", name) or data.get("account", account) != account:
    raise ValueError("Check account and state file")


def save(**values):
    data.update(values)
    state.write_text(json.dumps(data))


def allow(actions, resource):
    return dict(Effect="Allow", Action=actions.split(), Resource=resource)


def deploy():
    if state.exists():
        raise RuntimeError("Run cleanup first")
    gid = Path(".nm-demo-graph").read_text().strip()
    graph = session.client("neptune-graph").get_graph(graphIdentifier=gid)
    if not graph["name"].startswith("nm-demo-"):
        raise ValueError(gid)
    profile = session.client("bedrock").get_inference_profile(
        inferenceProfileIdentifier="us.anthropic.claude-haiku-5-5"
    )
    repo = ecr.create_repository(repositoryName=name)["repository"]
    save(name=name, account=account, repo=True)
    uri = repo["repositoryUri"] + ":demo"
    print(name, "ECR", flush=True)
    subprocess.run(["docker", "tag", "nm-rt-demo", uri], check=True)
    auth = ecr.get_authorization_token()["authorizationData"][0]
    host = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True
    ).strip()
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "config.json").write_text(
            json.dumps({"auths": {uri.split("/")[0]: {"auth": auth["authorizationToken"]}}})
        )
        subprocess.run(["docker", "--config", tmp, "-H", host, "push", "-q", uri], check=True)
    service = f"arn:aws:bedrock-agentcore:{region}:{account}"
    trust = dict(
        Version="2012-10-17",
        Statement=[
            dict(
                Effect="Allow",
                Principal={"Service": "bedrock-agentcore.amazonaws.com"},
                Action="sts:AssumeRole",
                Condition={
                    "StringEquals": {"aws:SourceAccount": account},
                    "ArnLike": {"aws:SourceArn": service + ":*"},
                },
            )
        ],
    )
    role = iam.create_role(RoleName=name, AssumeRolePolicyDocument=json.dumps(trust))["Role"]
    save(role=True)
    group = f"arn:aws:logs:{region}:{account}:log-group:/aws/bedrock-agentcore/runtimes/{name}-*"
    policy = dict(
        Version="2012-10-17",
        Statement=[
            allow("ecr:GetAuthorizationToken", "*"),
            allow(
                "bedrock:InvokeModel",
                [profile["inferenceProfileArn"]] + [m["modelArn"] for m in profile["models"]],
            ),
            allow("ecr:BatchGetImage ecr:GetDownloadUrlForLayer", repo["repositoryArn"]),
            allow(
                "logs:CreateLogGroup logs:DescribeLogStreams logs:CreateLogStream logs:PutLogEvents",
                group,
            ),
            allow(
                "neptune-graph:GetGraph neptune-graph:StartGraph neptune-graph:ReadDataViaQuery "
                "neptune-graph:WriteDataViaQuery neptune-graph:DeleteDataViaQuery",
                graph["arn"],
            ),
            allow(
                "bedrock:InvokeModel",
                f"arn:aws:bedrock:{region}::foundation-model/amazon.titan-embed-text-v2:0",
            ),
        ],
    )
    iam.put_role_policy(RoleName=name, PolicyName=name, PolicyDocument=json.dumps(policy))
    save(policy=True)
    time.sleep(12)
    result = control.create_agent_runtime(
        agentRuntimeName=name,
        roleArn=role["Arn"],
        agentRuntimeArtifact={"containerConfiguration": {"containerUri": uri}},
        networkConfiguration={"networkMode": "PUBLIC"},
        protocolConfiguration={"serverProtocol": "HTTP"},
        environmentVariables={"NEPTUNE_GRAPH_ID": gid, "NEPTUNE_GRAPH_REGION": region},
    )
    save(
        rid=result["agentRuntimeId"],
        arn=result["agentRuntimeArn"],
        identity=result.get("workloadIdentityDetails", {}).get("workloadIdentityArn"),
    )
    print(data["rid"], flush=True)
    for _ in range(180):
        result = control.get_agent_runtime(agentRuntimeId=data["rid"])
        if result["status"] == "READY":
            print("READY")
            return
        if result["status"].endswith("FAILED"):
            raise RuntimeError(result.get("failureReason"))
        time.sleep(4)
    raise TimeoutError(name)


def invoke(prompt, record):
    sid = str(uuid.uuid4())
    print("runtimeSessionId", sid, flush=True)
    try:
        result = runtime.invoke_agent_runtime(
            agentRuntimeArn=data["arn"],
            runtimeSessionId=sid,
            contentType="application/json",
            accept="application/json",
            payload=json.dumps({"prompt": prompt, "record": record}).encode(),
        )
        lines = json.load(result["response"])["lines"]
        print(*lines, sep="\n", flush=True)
    finally:
        runtime.stop_runtime_session(agentRuntimeArn=data["arn"], runtimeSessionId=sid)


def cleanup():
    if "rid" in data:
        rid = data["rid"]
        if not rid.startswith(name + "-"):
            raise ValueError(rid)
        try:
            if control.get_agent_runtime(agentRuntimeId=rid)["status"] != "DELETING":
                control.delete_agent_runtime(agentRuntimeId=rid)
            for _ in range(240):
                time.sleep(3)
                control.get_agent_runtime(agentRuntimeId=rid)
            raise TimeoutError(rid)
        except control.exceptions.ResourceNotFoundException:
            pass
        identity = (data.get("identity") or "").split("/")[-1]
        if identity.startswith(name):
            try:
                control.delete_workload_identity(name=identity)
            except control.exceptions.ResourceNotFoundException:
                pass
        groups = logs.describe_log_groups(
            logGroupNamePrefix="/aws/bedrock-agentcore/runtimes/" + rid
        )
        for g in groups["logGroups"]:
            logs.delete_log_group(logGroupName=g["logGroupName"])
    if data.get("policy"):
        iam.delete_role_policy(RoleName=name, PolicyName=name)
        save(policy=False)
    if data.get("role"):
        iam.delete_role(RoleName=name)
        save(role=False)
    if data.get("repo"):
        ecr.delete_repository(repositoryName=name, force=True)
        save(repo=False)
    state.unlink()
    print("Runtime関連の後片付け完了")


if mode == "deploy":
    deploy()
elif mode == "ask":
    if "arn" not in data:
        raise RuntimeError("先に runtime.py deploy を実行してください。")
    invoke(args.prompt, args.record)
elif mode == "cleanup" and data:
    cleanup()
else:
    raise RuntimeError("削除対象の .nm-runtime.json がありません。")
