from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from demo import main


async def ping(request):
    return JSONResponse({"status": "Healthy"})


async def invoke(request):
    mode = (await request.json()).get("mode")
    if mode not in ("write", "read", "procedure"):
        return JSONResponse({"error": "invalid mode"}, status_code=400)
    return JSONResponse({"lines": await main(mode)})


app = Starlette(
    routes=[
        Route("/ping", ping),
        Route("/invocations", invoke, methods=["POST"]),
    ]
)
