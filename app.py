"""AgentCore Runtimeで手元と同じrun_agentを実行する。"""

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from agent import run_agent


async def ping(request):
    return JSONResponse({"status": "Healthy"})


async def invoke(request):
    body = await request.json()
    prompt = body.get("prompt")
    record = body.get("record", False)
    if not isinstance(prompt, str) or not prompt.strip() or not isinstance(record, bool):
        return JSONResponse({"error": "invalid prompt or record"}, status_code=400)
    lines = await run_in_threadpool(run_agent, prompt, record)
    return JSONResponse({"lines": lines})


app = Starlette(
    routes=[
        Route("/ping", ping),
        Route("/invocations", invoke, methods=["POST"]),
    ]
)
