# /// script
# requires-python = ">=3.12"
# dependencies = ["fastapi", "uvicorn", "pychromecast", "httpx", "androidtvremote2", "yt-dlp[default]", "aiowebostv", "mcp>=2"]
# ///
"""TV Hub 를 한 프로세스로 띄운다: 기기 서버(화면과 API)와 MCP 서버(Streamable HTTP)를 함께.

실행: uv run tvhub.py
  - 기기 서버  http://127.0.0.1:8765        (test-ui/server.py 의 app 그대로. 포트는 PORT)
  - MCP        http://127.0.0.1:8766/mcp    (mcp/tvhub_mcp.py 의 도구 그대로. 포트는 TVHUB_MCP_PORT)
둘 중 하나가 죽으면 프로세스 전체가 끝난다. 그래서 MCP 만 살아 있고 뒤의 기기 서버가 꺼진 상태가 생기지 않는다.
테일넷에는 `tailscale serve --bg --https=443 http://127.0.0.1:8766` 이 MCP 포트를 내준다.
그 이름(<기기>.<테일넷>.ts.net)은 TVHUB_MCP_HOSTS 에 적는다. 적지 않으면 tailscale 에 물어 이 맥의 이름을 쓴다.
LG TV 도구는 기본으로 내놓는다. 빼려면 TVHUB_LG=0.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import uvicorn
from fastapi.responses import FileResponse
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE / "test-ui"), str(HERE / "mcp")]
os.environ.setdefault("TVHUB_LG", "1")
os.environ.setdefault("TVHUB_URL", f"http://127.0.0.1:{os.environ.get('PORT', '8765')}")  # MCP 도구는 같은 프로세스의 기기 서버를 부른다

import cast  # noqa: E402
import server  # noqa: E402
import tvhub_mcp  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

MCP_PORT = int(os.environ.get("TVHUB_MCP_PORT", "8766"))


def tailnet_name() -> str | None:
    exe = shutil.which("tailscale") or "/opt/homebrew/bin/tailscale"
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5).stdout
        return json.loads(out)["Self"]["DNSName"].rstrip(".") or None
    except Exception:
        return None


def mcp_app():
    hosts = [h.strip() for h in os.environ.get("TVHUB_MCP_HOSTS", "").split(",") if h.strip()]
    if not hosts and (name := tailnet_name()):
        hosts = [name]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"] + [x for h in hosts for x in (h, h + ":*")],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
        + [x for h in hosts for x in ("https://" + h, "https://" + h + ":*")],
    )
    return tvhub_mcp.mcp.streamable_http_app(transport_security=security, host="127.0.0.1"), hosts


DASH_PORT = int(os.environ.get("TVHUB_DASH_HTTPS", "8444"))  # 테일넷에 대시보드를 내줄 HTTPS 포트. 8443 은 Home Assistant 다리(ha_bridge) 몫으로 비워 둔다


class Call(BaseModel):
    name: str
    arguments: dict = {}


@server.app.get("/api/hub/tools")
async def hub_tools():
    """MCP 서버가 에이전트에게 내놓는 도구 그대로. 대시보드의 「MCP 도구」 화면이 쓴다."""
    return [{"name": t.name, "description": t.description, "inputSchema": t.input_schema} for t in await tvhub_mcp.mcp.list_tools()]


@server.app.post("/api/hub/call")
async def hub_call(body: Call):
    """도구 하나를 에이전트가 부르는 것과 같은 길로 부른다. 결과의 글과 이미지를 그대로 돌려준다."""
    try:
        r = await tvhub_mcp.mcp.call_tool(body.name, body.arguments)
    except Exception as e:  # 도구 오류(ToolError)와 인자 오류를 화면에 보여 준다
        return {"ok": False, "content": [{"type": "text", "text": str(e)}]}
    return {"ok": not getattr(r, "is_error", False),
            "content": [c.model_dump(mode="json", by_alias=True, exclude_none=True) for c in r.content]}


@server.app.get("/api/hub/info")
async def hub_info():
    """이 서버의 주소들. 테일넷 주소는 `uv run tvhub.py tailscale` 로 내줬을 때만 열린다."""
    name = tailnet_name()
    return {"dashboard": f"http://127.0.0.1:{cast.PORT}", "mcp": f"http://127.0.0.1:{MCP_PORT}/mcp",
            "tailnet": name and {"mcp": f"https://{name}/mcp", "dashboard": f"https://{name}:{DASH_PORT}"},
            "tools": len(await tvhub_mcp.mcp.list_tools())}


@server.app.get("/mcp")
def mcp_page():
    return FileResponse(HERE / "test-ui" / "mcp.html")


# 위 네 경로가 cast 의 /api/{dev}/... 보다 먼저 잡히게 맨 앞으로 옮긴다(안 그러면 「hub」 를 기기 이름으로 읽는다)
_routes = server.app.router.routes
_routes[:0] = [_routes.pop() for _ in range(4)][::-1]


def tailscale_serve() -> None:
    """테일넷에 MCP(443)와 대시보드(DASH_PORT)를 HTTPS 로 내준다. `uv run tvhub.py tailscale`."""
    exe = shutil.which("tailscale") or "/opt/homebrew/bin/tailscale"
    for https, port in ((443, MCP_PORT), (DASH_PORT, cast.PORT)):
        r = subprocess.run([exe, "serve", "--bg", f"--https={https}", f"http://127.0.0.1:{port}"], capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"tailscale serve 실패({https} → {port}): {(r.stderr or r.stdout).strip()}")
    name = tailnet_name() or "<이 기기>.<테일넷>.ts.net"
    print(f"MCP:      https://{name}/mcp\n대시보드: https://{name}:{DASH_PORT}\n끄기:     tailscale serve reset")


async def main() -> None:
    app, hosts = mcp_app()
    api = uvicorn.Server(uvicorn.Config(server.app, host="0.0.0.0", port=cast.PORT, log_level="warning"))
    mcp = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=MCP_PORT, log_level="warning"))
    print(f"찾은 기기: {[c.cast_info.friendly_name for c in cast.casts.values()]}")
    print(f"화면: http://127.0.0.1:{cast.PORT}  ·  MCP 도구 직접 부르기: http://127.0.0.1:{cast.PORT}/mcp"
          + "".join(f"  ·  https://{h}:{DASH_PORT} (tailscale serve 로 내줬을 때)" for h in hosts))
    print(f"MCP:  http://127.0.0.1:{MCP_PORT}/mcp" + "".join(f"  ·  https://{h}/mcp" for h in hosts), flush=True)
    tasks = [asyncio.create_task(api.serve()), asyncio.create_task(mcp.serve())]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)  # 하나가 끝나면 나머지도 내린다
    api.should_exit = mcp.should_exit = True
    await asyncio.gather(*tasks, return_exceptions=True)
    if any(t.exception() for t in tasks if not t.cancelled()):
        sys.exit(1)


if __name__ == "__main__":
    if sys.argv[1:] == ["tailscale"]:
        tailscale_serve()
        sys.exit(0)
    cast.discover()  # 이벤트 루프가 돌기 전에 찾는다. 루프 안에서 부르면 기기를 하나도 못 찾는다
    asyncio.run(main())
