"""記事用のNeptune Graph Sessionsグラフを作成・初期化し、検証後に削除します。"""

import argparse
import os
import time
import uuid
from pathlib import Path

import boto3
from neptune_memory.bootstrap import bootstrap
from neptune_memory.graph import _raw_query

graph_file = Path(".nm-demo-graph")


def create_graph():
    client = boto3.client("neptune-graph")
    if graph_file.exists():
        raise RuntimeError(
            "既存のグラフを確認してください。削除する場合は graph.py delete を実行します。"
        )
    graph = client.create_graph(
        graphName="nm-demo-" + uuid.uuid4().hex[:8],
        computeConfiguration={"graphSession": {"minMemory": 4}},
        vectorSearchConfiguration={"dimension": 1024},
        publicConnectivity=True,
        deletionProtection=False,
    )
    gid = graph["id"]
    print(gid, flush=True)
    graph_file.write_text(gid)
    for _ in range(90):
        state = client.get_graph(graphIdentifier=gid)["status"]
        if state in ("AVAILABLE", "STOPPED"):
            break
        if state == "FAILED":
            raise RuntimeError(state)
        time.sleep(3)
    else:
        raise TimeoutError(gid)
    os.environ["NEPTUNE_GRAPH_ID"] = gid
    bootstrap(_raw_query)
    print("初期化完了")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NeptuneMemoryの検証")
    parser.add_argument("mode", choices=["create", "delete"])
    mode = parser.parse_args().mode
    if mode == "create":
        create_graph()
    elif mode == "delete":
        client = boto3.client("neptune-graph")
        gid = graph_file.read_text().strip()
        graph = client.get_graph(graphIdentifier=gid)
        if not graph["name"].startswith("nm-demo-"):
            raise ValueError(gid)
        print(gid, client.delete_graph(graphIdentifier=gid, skipSnapshot=True)["status"])
        graph_file.unlink()
