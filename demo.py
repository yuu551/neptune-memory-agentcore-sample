"""NeptuneMemoryのMCPサーバーを起動し、注文CSVのルールを登録・取得します。"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import boto3
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from neptune_memory import vocab as v
from neptune_memory.bootstrap import bootstrap
from neptune_memory.console_scripts import files_root
from neptune_memory.graph import _raw_query
from neptune_memory.session_identity import mint_session_id


async def main(mode: str) -> list[str]:
    sid = mint_session_id()
    # wheelに同梱されたセッションIDの書き込み用スクリプトを使います。
    session_writer = Path(files_root()) / "bin/tmux/nm-run-state"
    subprocess.run(
        [sys.executable, session_writer, "session-id", "--dir", ".", "--session", sid],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    lines = [sid]
    server = StdioServerParameters(command="neptune-memory-mcp", env=dict(os.environ))
    async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as mcp:
        await mcp.initialize()
        scope = await mcp.call_tool(
            "ScopeCreate", {"name": "orders", "kind": "project", "ensure": True}
        )
        if scope.isError:
            raise RuntimeError(scope.content[0].text)
        orders = json.loads(scope.content[0].text)["id"]

        if mode == "write":
            lines.append(await list_rules(mcp, "orders", orders))
            decision = await mcp.call_tool(
                "DecisionRecord",
                {
                    "scope_id": orders,
                    "question": "注文CSVの文字コードは？",
                    "answer": "BOM付きUTF-8",
                    "human_statement": "経理で注文CSVをExcelで開くと商品名が文字化けしたので、BOM付きUTF-8にします。",
                },
            )
            if decision.isError:
                raise RuntimeError(decision.content[0].text)
            decision_id = json.loads(decision.content[0].text)["id"]
            rule = await mcp.call_tool(
                "ConstraintAdd",
                {
                    "scope_id": orders,
                    "source_decision": decision_id,
                    "text": "注文CSVの先頭にBOMを付ける",
                },
            )
            if rule.isError:
                raise RuntimeError(rule.content[0].text)
            lines.append("登録後")
            lines.append(await list_rules(mcp, "orders", orders))

        elif mode == "read":
            rules = await mcp.call_tool(
                "ConstraintList", {"scope_id": orders, "scope_walk": "exact"}
            )
            if rules.isError:
                raise RuntimeError(rules.content[0].text)
            items = json.loads(rules.content[0].text)["constraints"]
            lines.append(f"orders {len(items)} {[item['text'] for item in items]}")
            if not items:
                raise RuntimeError("先に write を実行してください。")

            scope = await mcp.call_tool(
                "ScopeCreate", {"name": "inventory", "kind": "project", "ensure": True}
            )
            if scope.isError:
                raise RuntimeError(scope.content[0].text)
            inventory = json.loads(scope.content[0].text)["id"]
            lines.append(await list_rules(mcp, "inventory", inventory))

            # ルール → 決定 → 論点 ← 案 ← 主張 ← 発言
            cypher = f"""
                MATCH (c {{id: $id}})-[:`{v.PROV_DERIVED_FROM}`]->(d)
                  -[:`{v.MEMORY_RATIONALE_IN}`]->(i)
                  <-[:`{v.IBIS_RESPONDS_TO}`]-(p)
                  <-[:`{v.IBIS_SUPPORTS}`]-(a)
                  <-[:`{v.MEMORY_GROUNDS}`]-(e)
                RETURN d.`{v.MEMORY_ANSWER}` AS answer, e.`{v.DCTERMS_DESC}` AS evidence
            """
            result = await mcp.call_tool(
                "GraphQuery", {"cypher": cypher, "params": {"id": items[0]["id"]}}
            )
            if result.isError:
                raise RuntimeError(result.content[0].text)
            row = json.loads(result.content[0].text)["results"][0]
            lines.extend([f"決定 {row['answer']}", f"発言 {row['evidence']}"])

        elif mode == "procedure":
            created = await mcp.call_tool(
                "ProcedureCreate",
                {
                    "scope_id": orders,
                    "title": "注文CSVの確認",
                    "body": "CSVの先頭3バイトが EF BB BF か確認する。",
                },
            )
            if created.isError:
                raise RuntimeError(created.content[0].text)
            hits = await mcp.call_tool(
                "GraphSearch",
                {"query": "注文ファイルの検査方法", "scope_id": orders, "types": ["Procedure"]},
            )
            if hits.isError:
                raise RuntimeError(hits.content[0].text)
            matches = json.loads(hits.content[0].text)["results"]
            if not matches:
                raise RuntimeError(
                    "手順が見つかりません。埋め込みモデルの呼び出し権限を確認してください。"
                )
            hit = matches[0]
            lines.append(f"{hit['method']} {hit['text']}")
            proc = await mcp.call_tool("ProcedureGet", {"procedure_id": hit["id"]})
            if proc.isError:
                raise RuntimeError(proc.content[0].text)
            lines.append(json.loads(proc.content[0].text)["body"])
            rating = await mcp.call_tool("AnnotationCreate", {"target_id": hit["id"], "rating": 5})
            if rating.isError:
                raise RuntimeError(rating.content[0].text)
            lines.append(f"平均評価 {json.loads(rating.content[0].text)['new_avg_rating']}")

    return lines


async def list_rules(mcp: ClientSession, name: str, scope_id: str) -> str:
    result = await mcp.call_tool("ConstraintList", {"scope_id": scope_id, "scope_walk": "exact"})
    if result.isError:
        raise RuntimeError(result.content[0].text)
    data = json.loads(result.content[0].text)
    return f"{name} {data['count']} {[item['text'] for item in data['constraints']]}"


graph_file = Path(".nm-demo-graph")


def create_graph():
    client = boto3.client("neptune-graph")
    if graph_file.exists():
        raise RuntimeError(
            "既存のグラフを確認してください。削除する場合は demo.py delete を実行します。"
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
    parser.add_argument("mode", choices=["create", "write", "read", "procedure", "delete"])
    mode = parser.parse_args().mode
    if mode == "create":
        create_graph()
    elif mode in ("write", "read", "procedure"):
        os.environ["NEPTUNE_GRAPH_ID"] = graph_file.read_text().strip()
        print(*asyncio.run(main(mode)), sep="\n")
    elif mode == "delete":
        client = boto3.client("neptune-graph")
        gid = graph_file.read_text().strip()
        graph = client.get_graph(graphIdentifier=gid)
        if not graph["name"].startswith("nm-demo-"):
            raise ValueError(gid)
        print(gid, client.delete_graph(graphIdentifier=gid, skipSnapshot=True)["status"])
        graph_file.unlink()
