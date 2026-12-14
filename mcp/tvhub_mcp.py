# /// script
# requires-python = ">=3.12"
# dependencies = ["mcp>=2", "httpx", "uvicorn"]
# ///
"""TV Hub MCP 서버: 집 안 기기(스피커, Google TV 스틱)를 말로 조작하도록 test-ui 의 HTTP API 를 감싼다.

실행: uv run mcp/tvhub_mcp.py          (stdio, 기본)
      uv run mcp/tvhub_mcp.py http     (Streamable HTTP, http://127.0.0.1:8766/mcp)
HTTP 는 이 맥(127.0.0.1)에만 연다. 다른 기기에서 쓰려면 `tailscale serve` 가 이 포트를 테일넷에 HTTPS 로 내준다.
그때 들어오는 Host(<기기>.<테일넷>.ts.net)를 환경 변수 TVHUB_MCP_HOSTS 에 적어 허용한다. 포트는 TVHUB_MCP_PORT.
TV Hub HTTP 서버(test-ui/server.py)가 꺼져 있으면 이 MCP 서버가 스스로 띄운다. 이미 떠 있으면 그것을 쓴다.
주소는 환경 변수 TVHUB_URL (기본 http://127.0.0.1:8765).
처음 쓸 때는 `setup_status` 부터 부른다. 찾은 기기와 준비 상태, 다음에 할 일 한 가지를 알려 준다.
LG TV 도구(lg_*)는 환경 변수 TVHUB_LG=1 을 줬을 때만 내놓는다.

Google TV 스틱 도구는 두 묶음이다.
- 디버그 모드 없이 동작: 리모컨 프로토콜과 Cast 로 간다(/api/tv/..., /api/{기기}/...).
- 디버그 모드 필요: 스틱의 무선 디버깅이 켜져 있고 ADB 가 붙어 있어야 한다(/api/tv/adb/...).
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.parse import quote

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

BASE = os.environ.get("TVHUB_URL", "http://127.0.0.1:8765").rstrip("/")

INSTRUCTIONS = """집 안의 스피커와 Google TV 스틱을 조작한다.
처음 쓰거나 기기가 말을 듣지 않으면 `setup_status` 부터 부른다. 찾은 기기, 준비 상태, 다음에 할 일 한 가지가 나온다.
설정은 `setup_status` → (필요하면) `setup_remote_pair` → (선택) `setup_debug_mode` 순서다. 사용자가 TV 에서 누를 것은 한 단계씩만 전한다.
스틱 도구는 설명 첫 줄에 [디버그 모드 없이 동작] 이나 [디버그 모드 필요] 가 적혀 있다. 디버그 모드는 선택이다. 못 쓰는 때는 둘이다: 스틱의 무선 디버깅이 꺼진 때, 서버에서 쓰지 않게 해 둔 때(`tv_debug_use`). 오류 글이 어느 쪽인지 알려 준다. 둘 다 하루 시청 한도는 지켜지지 않는다.
토크백: TV 를 켜거나 무언가를 트는 도구는 끝나면 스피커가 「~했습니다」, 「~하고 있어요」로 스스로 알린다. 따로 말하게 할 필요가 없다.
여러 단계를 거쳐 몇 초 넘게 걸릴 일(찾아서 틀기 등)을 시작할 때는 먼저 `talkback` 으로 「알겠습니다. ~ 찾고 있어요」처럼 한마디 하고 일을 시작한다.
유튜브에서 찾아 트는 일은 브라우저로 찾지 말고 `youtube_play`(검색어나 채널의 최신 영상)를 쓴다. 한 번에 찾아서 튼다."""

mcp = MCPServer("muse-tv-mcp", instructions=INSTRUCTIONS)
LG = os.environ.get("TVHUB_LG") == "1"
lg_tool = mcp.tool() if LG else (lambda f: f)  # LG 도구는 TVHUB_LG=1 일 때만 등록한다

OFF_MSG = "TV Hub 서버가 꺼져 있고 스스로 띄우지도 못했다. `cd test-ui && uv run server.py` 로 켠다."


# ---------------------------------------------------------------- HTTP

SERVER_DIR = Path(__file__).resolve().parent.parent / "test-ui"
server_tried = False


async def start_server() -> bool:
    """TV Hub 서버가 꺼져 있으면 띄우고, 응답할 때까지 기다린다. 이 맥의 주소일 때만 한다. 한 번만 시도한다."""
    global server_tried
    u = urlsplit(BASE)
    uv = shutil.which("uv") or next((x for x in (str(Path.home() / ".local/bin/uv"), "/opt/homebrew/bin/uv") if Path(x).is_file()), None)
    if server_tried or u.hostname not in ("127.0.0.1", "localhost") or not uv or not (SERVER_DIR / "server.py").is_file():
        return False
    server_tried = True
    port = u.port or 80
    log = open(Path(tempfile.gettempdir()) / f"tvhub-server-{port}.log", "ab")
    subprocess.Popen([uv, "run", "server.py"], cwd=SERVER_DIR, env={**os.environ, "PORT": str(port)},
                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    async with httpx.AsyncClient(base_url=BASE, timeout=3) as c:
        for _ in range(45):  # 처음에는 의존성을 받느라 오래 걸릴 수 있다
            await asyncio.sleep(1)
            try:
                await c.get("/api/devices")
                return True
            except httpx.HTTPError:
                pass
    return False


async def api(method: str, path: str, body: dict | None = None):
    try:
        async with httpx.AsyncClient(base_url=BASE, timeout=330 if path.endswith("/install") else 30) as c:
            t0 = time.time()
            try:
                r = await c.request(method, path, json=body)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if not await start_server():
                    raise
                r = await c.request(method, path, json=body)
            # 언제 무엇을 불렀고 얼마나 걸렸는지 남긴다. 호출 사이의 빈 시간이 에이전트 쪽에서 쓴 시간이다
            print(f"{time.strftime('%H:%M:%S')} {method} {path.split('?')[0]} {r.status_code} {time.time() - t0:.2f}s", file=sys.stderr, flush=True)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise ToolError(f"{OFF_MSG} (주소: {BASE})")
    except httpx.HTTPError as e:
        raise ToolError(f"TV Hub 서버와 통신하지 못했다 ({BASE}): {e!r}")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except Exception:
            detail = r.text[:200]
        raise ToolError(f"TV Hub 서버 오류 {r.status_code}: {detail}")
    return r.json()


# ---------------------------------------------------------------- 스틱의 디버그 모드(ADB)

ADB_OFF = ("스틱의 무선 디버깅이 꺼져 있거나 연결이 끊겼다. 스틱의 설정 → 시스템 → 개발자 옵션 → 무선 디버깅을 켠다. "
           "이 도구는 디버그 모드가 필요하다. 리모컨·Cast 도구(tv_power, tv_press, tv_type, tv_open_app, play)는 그대로 된다.")


ADB_UNUSED = ("서버에서 디버그 모드(ADB)를 쓰지 않게 해 두었다. 이 도구는 디버그 모드가 필요하다. "
              "다시 쓰려면 `tv_debug_use(True)` 를 부른다. 리모컨·Cast 도구는 그대로 된다.")


async def adb_info() -> dict:
    """서버가 아는 디버그 모드 상태 {connected, use, error}. 세 상태의 판별은 여기서만 한다:
    붙음(connected), 안 붙음(use 이고 not connected: 무선 디버깅이 꺼져 있다), 서버에서 쓰지 않음(use 가 False).
    서버가 꺼져 있으면 그 오류를 그대로 올린다."""
    try:
        return await api("GET", "/api/tv/adb")
    except ToolError as e:
        if OFF_MSG in str(e):
            raise
        return {"connected": False, "use": True, "error": "TV Hub 서버가 옛 판이라 디버그 모드 기능이 없다. 서버를 껐다 켠다."}


async def adb_on() -> bool:
    """스틱에 ADB 가 붙어 있는가. 못 쓰는 까닭이 필요하면 `adb_info` 를 쓴다."""
    return bool((await adb_info()).get("connected"))


def adb_why(st: dict) -> str:
    """디버그 모드를 못 쓰는 까닭을 한 문장으로. 대체 경로로 갈 때 사용자에게 알리는 데 쓴다."""
    return "서버에서 디버그 모드를 쓰지 않게 해 두어서" if st.get("use") is False else "스틱의 무선 디버깅이 꺼져 있어서"


def adb_down(st: dict) -> str:
    """디버그 모드가 필요한 도구가 못 할 때의 오류 글."""
    return ADB_UNUSED if st.get("use") is False else ADB_OFF


async def adb(method: str, path: str, body: dict | None = None):
    """디버그 모드가 필요한 호출. 안 붙어 있으면 켜는 법을, 서버에서 꺼 두었으면 그 사실을 알려 준다."""
    st = await adb_info()
    if not st.get("connected"):
        raise ToolError(adb_down(st))
    return await api(method, "/api/tv/adb" + path, body)


# ---------------------------------------------------------------- 기기 고르기

SPEAKER_WORDS = ("스피커", "speaker", "nest", "네스트", "오디오", "audio")
TV_WORDS = ("tv", "티비", "텔레비전", "tv스틱", "스틱", "구글tv", "구글 tv", "google tv", "chromecast", "크롬캐스트")


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def names(devs: list[dict]) -> str:
    return ", ".join(f"「{d['name']}」({'스피커' if d['type'] == 'audio' else 'TV'})" for d in devs) or "없음"


async def pick(query: str | None, *, kind: str | None = None) -> dict:
    """이름(부분 일치), id, 종류(스피커/TV)로 Cast 기기 하나를 고른다. kind 는 'audio' 나 'cast'."""
    devs = await api("GET", "/api/devices")
    pool = [d for d in devs if kind is None or (d["type"] == "audio") == (kind == "audio")]
    q = norm(query or "")
    if not q:
        if len(pool) == 1:
            return pool[0]
        raise ToolError(f"기기를 정해 주어야 한다. 지금 있는 기기: {names(devs)}")
    for d in devs:
        if d["id"] == query:
            return d
    exact = [d for d in pool if norm(d["name"]) == q]
    part = [d for d in pool if q in norm(d["name"]) or norm(d["name"]) in q]
    if exact or len(part) == 1:
        return (exact or part)[0]
    if len(part) > 1:
        raise ToolError(f"「{query}」에 맞는 기기가 여럿이다: {names(part)}. 이름을 정확히 말해 달라.")
    if any(w in q for w in SPEAKER_WORDS):
        sp = [d for d in pool if d["type"] == "audio"]
        if len(sp) == 1:
            return sp[0]
    if any(w in q for w in TV_WORDS):
        tvs = [d for d in pool if d["type"] != "audio"]
        if len(tvs) == 1:
            return tvs[0]
    raise ToolError(f"「{query}」라는 기기를 찾지 못했다. 지금 있는 기기: {names(devs)}")


def line(d: dict) -> str:
    kind = "스피커" if d["type"] == "audio" else "Google TV 스틱"
    vol = "?" if d["volume"] is None else f"{round(d['volume'] * 100)}"
    s = f"- {d['name']} ({kind}, {d['model']}): 볼륨 {vol}" + (" 음소거" if d["muted"] else "")
    if d["type"] != "audio" and d["standby"] is not None:
        s += ", 화면 대기 중" if d["standby"] else ", 화면 켜짐"
    s += f", 앱 {d['app']}" if d["app"] else ", 실행 중인 Cast 앱 없음"
    if d["title"]:
        s += f", 재생 {d['player']}: {d['title']}" + (f" - {d['artist']}" if d["artist"] else "")
    elif d["player"] not in (None, "UNKNOWN", "IDLE"):
        s += f", 재생 상태 {d['player']}"
    if d.get("queue"):
        s += f", 다음 곡 {len(d['queue'])}개({', '.join(d['queue'])})"
    if p := d.get("pending"):
        s += f", 유튜브 재생 {p['state']}" + (f"({p['error']})" if p.get("error") else "")
    if not d["connected"]:
        s += " [연결 끊김]"
    return s


# ---------------------------------------------------------------- 도구: 상태

@mcp.tool()
async def list_devices() -> str:
    """집 안 기기와 지금 상태를 모두 보여 준다. 무엇을 조작할지 모르거나, 조작한 결과를 확인하고 싶을 때 쓴다.

    스피커와 Google TV 스틱의 이름, 볼륨, 음소거, 지금 앱, 재생 중인 제목, Google TV 리모컨 연결 상태(전원, 현재 앱),
    그리고 스틱의 디버그 모드(ADB) 연결 여부를 돌려준다. 디버그 모드가 꺼져 있으면 「디버그 모드 필요」 도구는 쓸 수 없다.
    다른 도구의 `device` 인자에 쓸 이름도 여기서 알 수 있다.
    """
    devs = await api("GET", "/api/devices")
    out = ["기기:"] + [line(d) for d in devs] if devs else ["Cast 기기를 찾지 못했다. 서버에서 다시 찾기가 필요하다."]
    tv = await api("GET", "/api/tv")
    t = f"Google TV 리모컨: {tv['state']}"
    if tv["state"] == "연결됨":
        t += f", 전원 {'켜짐' if tv['is_on'] else '꺼짐'}, 현재 앱 {tv['current_app']}"
    elif tv.get("error"):
        t += f" ({tv['error']})"
    st = await adb_info()
    if st.get("connected"):
        a = "스틱 디버그 모드(ADB): 연결됨. 앱 목록, 사용 시간, 자녀 제어, 앱 종료·설치 도구를 쓸 수 있다."
    elif st.get("use") is False:
        a = ("스틱 디버그 모드(ADB): 서버에서 쓰지 않음. 리모컨·Cast 도구만 된다. 하루 시청 한도는 지켜지지 않는다. "
             "다시 쓰려면 `tv_debug_use(True)`.")
    else:
        a = ("스틱 디버그 모드(ADB): 안 붙음(무선 디버깅이 꺼져 있거나 페어링 전). 리모컨·Cast 도구만 된다. 하루 시청 한도는 지켜지지 않는다. "
             "켜려면 스틱의 설정 → 시스템 → 개발자 옵션 → 무선 디버깅.")
    extra = []
    if LG:
        try:
            extra = [f"LG TV: {(await api('GET', '/api/lg'))['state']} (자세히는 lg_status)"]
        except ToolError:
            extra = ["LG TV: 상태를 읽지 못했다"]
    return "\n".join(out + [t, a] + extra)


# ---------------------------------------------------------------- 도구: 처음 설정

DEBUG_MENU = "TV 리모컨으로 설정(톱니바퀴) → 시스템 → 개발자 옵션 → 무선 디버깅"
DEV_OPTIONS = "개발자 옵션이 안 보이면: 설정 → 시스템 → 정보 → 맨 아래 「Android TV OS 빌드」를 7번 누른다."
NO_DEBUG_OK = ("디버그 모드 없이도 되는 것: 전원, 리모컨 키, 글자 입력, 유튜브·넷플릭스 열기, 영상 주소를 TV 로 보내기, 볼륨. "
               "디버그 모드가 있어야 되는 것: 앱 목록, 사용 시간, 자녀 제어(앱 막기, 하루 한도), 앱 종료·설치, SmartTube 로 광고 없이 재생.")


@mcp.tool()
async def setup_status() -> str:
    """처음 설정의 출발점. 네트워크에서 찾은 스피커와 Google TV 스틱, 각각의 준비 상태, 그리고 다음에 할 일 한 가지를 알려 준다.

    처음 쓸 때, 기기가 말을 듣지 않을 때, 「설정 어디까지 됐어?」에 쓴다. TV Hub 서버가 꺼져 있으면 스스로 띄운다.
    돌아온 「다음에 할 일」을 사용자에게 그대로 안내하고, 사용자가 했다고 하면 다시 이 도구를 부른다.
    """
    devs = await api("GET", "/api/devices")
    speakers = [d for d in devs if d["type"] == "audio"]
    sticks = [d for d in devs if d["type"] != "audio"]
    out = ["1. 네트워크에서 찾은 기기"]
    out += [f"   - 스피커 「{d['name']}」 ({d['model']}, {d['ip']}): {'연결됨' if d['connected'] else '연결 끊김'}" for d in speakers]
    out += [f"   - Google TV 스틱 「{d['name']}」 ({d['model']}, {d['ip']}): Cast {'연결됨' if d['connected'] else '연결 끊김'}" for d in sticks]
    if not devs:
        return "\n".join(out + ["   - 없음", "", "다음에 할 일: 스피커와 TV 스틱의 전원이 켜져 있고 이 컴퓨터와 같은 Wi-Fi 에 있는지 확인한 뒤 "
                                "`setup_rescan` 을 부른다."])
    nxt = None
    if not sticks:
        out.append("2. Google TV 스틱: 찾지 못했다. 스피커 도구는 지금 바로 쓸 수 있다.")
        nxt = "스틱도 쓰려면 TV 와 스틱을 켜고 같은 Wi-Fi 에 있는지 확인한 뒤 `setup_rescan` 을 부른다. 스피커만 쓸 거면 설정은 끝났다."
    else:
        tv = await api("GET", "/api/tv")
        if tv["state"] in ("기기 없음", "연결 안 됨"):  # 서버가 뜬 뒤에 스틱이 켜졌을 수 있다. 한 번 다시 붙어 본다
            tv = await api("POST", "/api/tv/connect")
        st = tv["state"]
        out.append(f"2. 스틱 리모컨 연결: {st}" + (f" ({tv['error']})" if tv.get("error") else "")
                   + (f", 전원 {'켜짐' if tv['is_on'] else '꺼짐'}" if st == "연결됨" else ""))
        if st == "페어링 필요":
            nxt = ("TV 를 켜 두고 `setup_remote_pair` 를 code 없이 부른다. TV 화면에 6자리 코드가 뜬다. "
                   "사용자에게 그 코드를 물어 `setup_remote_pair(code=...)` 로 넣는다.")
        elif st == "코드 대기":
            nxt = "TV 화면에 떠 있는 6자리 코드를 사용자에게 물어 `setup_remote_pair(code=...)` 로 넣는다."
        elif st != "연결됨":
            nxt = "스틱이 응답하지 않는다. TV 와 스틱의 전원을 확인하고(스틱 전원선이 꽂혀 있는지) `setup_rescan` 을 부른다."
        adb = await adb_info()
        if adb["connected"]:
            out.append("3. 디버그 모드(선택): 연결됨. 앱 목록, 사용 시간, 자녀 제어, 앱 종료·설치를 쓸 수 있다.")
        elif adb.get("use") is False:
            out.append("3. 디버그 모드(선택): 서버에서 쓰지 않게 해 두었다. 무선 디버깅이 켜져 있어도 쓰지 않는다.")
            if not nxt:
                return "\n".join(out + ["", "기본 설정은 끝났다. 스피커와 스틱의 리모컨·Cast 도구를 바로 쓸 수 있다.", NO_DEBUG_OK,
                                        "다음에 할 일(선택): 디버그 모드 기능을 다시 쓰려면 `tv_debug_use(True)` 를 부른다. 필요 없으면 여기서 끝이다."])
        else:
            out.append(f"3. 디버그 모드(선택): 안 붙음. {adb.get('error') or ''}".rstrip())
            if not nxt:
                out.append("")
                out.append("기본 설정은 끝났다. 스피커와 스틱의 리모컨·Cast 도구를 바로 쓸 수 있다.")
                out.append(NO_DEBUG_OK)
                return "\n".join(out + ["다음에 할 일(선택): 디버그 모드 기능도 쓰려면 `setup_debug_mode` 를 인자 없이 부른다. 필요 없으면 여기서 끝이다."])
    if nxt:
        return "\n".join(out + ["", "다음에 할 일: " + nxt])
    return "\n".join(out + ["", "모두 준비됨. 스피커, 스틱의 리모컨·Cast 도구, 디버그 모드 도구를 모두 쓸 수 있다."])


@mcp.tool()
async def setup_rescan() -> str:
    """네트워크에서 기기를 다시 찾고 스틱 리모컨에 다시 붙는다. 기기를 방금 켰거나 `setup_status` 에 기기가 안 보일 때 쓴다."""
    await api("POST", "/api/rescan")
    try:
        await api("POST", "/api/tv/connect")
    except ToolError:
        pass
    return await setup_status()


@mcp.tool()
async def setup_remote_pair(code: str | None = None) -> str:
    """스틱 리모컨 페어링. 한 번만 하면 된다. 디버그 모드와는 다른 것이고, 스틱 도구를 쓰려면 꼭 필요하다.

    code 없이 부르면 페어링을 시작한다: TV 화면에 6자리 코드(숫자와 A~F)가 뜬다. TV 가 켜져 있어야 한다.
    code 를 주면 그 코드로 페어링을 끝낸다. 코드는 사용자가 TV 화면에서 읽어 알려 준다.
    """
    if code is None:
        st = await api("GET", "/api/tv")
        if st["state"] == "연결됨":
            return "리모컨은 이미 페어링돼 연결돼 있다. 다시 할 필요가 없다."
        await api("POST", "/api/tv/pair/start")
        return ("페어링을 시작했다. TV 화면에 6자리 코드가 떴다. 사용자에게 그 코드를 물어 `setup_remote_pair(code=...)` 로 넣는다. "
                "코드가 안 보이면 TV 가 켜져 있고 스틱 화면이 선택돼 있는지 확인한다.")
    st = await api("POST", "/api/tv/pair/finish", {"code": code})
    if st["state"] == "연결됨":
        return "리모컨 페어링이 끝났다. 이제 전원, 리모컨 키, 앱 열기를 쓸 수 있다. `setup_status` 로 나머지를 확인한다."
    return f"페어링은 했지만 연결 상태가 {st['state']} 다. `setup_status` 를 다시 부른다."


@mcp.tool()
async def setup_debug_mode(port: int | None = None, code: str | None = None) -> str:
    """선택 단계: 스틱의 디버그 모드(무선 디버깅)를 연결한다. 앱 목록, 사용 시간, 자녀 제어, 앱 종료·설치에 필요하다.

    인자 없이 부르면 지금 상태를 보고 TV 에서 무엇을 누를지 한 단계를 안내한다.
    port, code 를 주면 페어링한다: TV 의 무선 디버깅 화면에서 「페어링 코드로 기기 페어링」을 눌렀을 때 뜨는
    「IP 주소 및 포트」의 콜론 뒤 숫자가 port, 「Wi-Fi 페어링 코드」 6자리가 code 다. 페어링은 한 번만 하면 된다.
    """
    info = await adb_info()
    if info.get("use") is False:  # 꺼 둔 채로는 페어링해도 붙지 않는다. 무선 디버깅 안내를 하면 틀린 안내가 된다
        return ("서버에서 디버그 모드를 쓰지 않게 해 두었다. 먼저 `tv_debug_use(True)` 로 다시 쓰게 한 뒤 "
                "`setup_debug_mode` 를 인자 없이 부른다.")
    if port is not None and code is not None:
        st = await api("POST", "/api/tv/adb/pair", {"port": port, "code": code})
        if st["connected"]:
            return "디버그 모드 페어링과 연결이 끝났다. TV 의 페어링 창은 닫아도 된다. 이제 [디버그 모드 필요] 도구를 쓸 수 있다."
        return f"페어링은 됐지만 아직 붙지 않았다: {st.get('error')}. 무선 디버깅이 켜진 채로 `setup_debug_mode` 를 인자 없이 다시 부른다."
    st = info
    if st["connected"]:
        return "디버그 모드는 이미 연결돼 있다. 더 할 일이 없다."
    err = st.get("error") or ""
    if "옛 판" in err:
        return err
    if "꺼져" in err:  # mDNS 에 무선 디버깅이 안 보인다
        return (f"스틱의 무선 디버깅이 꺼져 있다. 사용자에게 안내한다: {DEBUG_MENU} 를 「사용」으로 켠다. {DEV_OPTIONS} "
                "켰다고 하면 `setup_debug_mode` 를 다시 부른다. " + NO_DEBUG_OK)
    return ("무선 디버깅은 켜져 있지만 이 컴퓨터가 아직 페어링되지 않았다. 사용자에게 안내한다: "
            f"{DEBUG_MENU} 화면에서 「페어링 코드로 기기 페어링」을 누른다. 뜨는 창의 「IP 주소 및 포트」에서 콜론 뒤 숫자(포트)와 "
            "「Wi-Fi 페어링 코드」 6자리를 알려 달라고 한다. 창은 닫지 않는다. 받으면 `setup_debug_mode(port=..., code=...)` 로 넣는다.")


@mcp.prompt(name="first_setup", title="처음 설정", description="스피커와 Google TV 스틱을 처음부터 한 단계씩 설정한다.")
def first_setup() -> str:
    return ("집 안의 스피커와 Google TV 스틱을 쓸 수 있게 설정해 줘. `setup_status` 를 불러 지금 상태를 보고, "
            "「다음에 할 일」을 한 번에 한 단계씩만 나에게 알려 줘. 내가 했다고 하면 `setup_status` 를 다시 불러 확인하고 다음 단계로 가. "
            "디버그 모드는 선택이니, 그것 없이 되는 것과 안 되는 것을 알려 주고 켤지 물어봐.")


# ---------------------------------------------------------------- 도구: 스피커·Cast

@mcp.tool()
async def set_volume(level: int, device: str = "스피커", relative: bool = False) -> str:
    """스피커나 Cast 기기의 볼륨을 정한다. 「주방 스피커 볼륨 30」, 「소리 좀 줄여」 같은 말에 쓴다.

    level: 0~100. relative 가 False 면 이 값으로 맞춘다(예: 30). relative 가 True 면 지금 값에 더한다(예: -10 은 10 줄임, 15 는 15 올림).
    device: 기기 이름(「주방 스피커」, 「거실」)이나 종류(「스피커」, 「TV」). 기본은 스피커.
    Google TV 의 TV 볼륨(리모컨 볼륨 키)은 `tv_press` 의 「볼륨 올림」「볼륨 내림」을 쓴다. 이 도구는 Cast 쪽 볼륨이다.
    """
    d = await pick(device)
    cur = round((d["volume"] or 0) * 100)
    target = cur + level if relative else level
    target = max(0, min(100, target))
    await api("POST", f"/api/{d['id']}/volume", {"level": target / 100})
    return f"「{d['name']}」 볼륨을 {cur}에서 {target}(으)로 바꿨다."


@mcp.tool()
async def mute(muted: bool = True, device: str = "스피커") -> str:
    """스피커나 Cast 기기를 음소거하거나 해제한다. 「스피커 조용히 해」, 「소리 다시 켜」에 쓴다.

    muted: True 면 음소거, False 면 해제.
    device: 기기 이름이나 종류(「스피커」, 「거실」). 기본은 스피커.
    """
    d = await pick(device)
    await api("POST", f"/api/{d['id']}/mute", {"muted": muted})
    return f"「{d['name']}」 음소거를 {'켰다' if muted else '풀었다'}."


@mcp.tool()
async def play(url: str, device: str = "스피커", title: str | None = None, enqueue: bool = False) -> str:
    """주소, 유튜브 링크, 즐겨찾기를 기기에서 재생한다. 영상 주소나 웹 페이지 주소를 주고 device 를 TV 로 하면 TV 에서 재생한다.

    「이 유튜브 스피커로 틀어」, 「라디오 틀어 줘」, 「이 주소 TV 에서 틀어」, 「이것도 다음에 틀어」에 쓴다. 디버그 모드 없이 동작한다.
    url: 아래 중 하나.
      - http:// 나 https:// 로 시작하는 주소:
        소리/영상 파일(mp3, m4a, mp4, webm), 스트리밍 목록(HLS .m3u8, DASH .mpd), 라디오 스트림,
        유튜브 영상 링크(youtube.com/watch?v=..., youtu.be/...),
        영상이 들어 있는 웹 페이지 주소(페이지 안의 영상 스트림을 찾아 보낸다. 몇 초 걸리고, 로그인이 필요하거나 보호된 영상은 안 된다)
      - 라디오 방송국이나 즐겨찾기 이름(예: 「KBS 클래식FM」, 「MBC FM4U」, 「국악방송」, 「Groove Salad」). 별칭이나 이름의 일부만 써도 된다.
        서버의 방송국 표와 즐겨찾기에 없으면 공개 방송국 목록(radio-browser.info)에서 찾아 가장 많이 듣는 것을 튼다. 어떤 것이 틀어졌는지는 돌아온 제목으로 알 수 있다.
        무엇이 있는지는 `favorites`, 후보를 먼저 보려면 `radio_search`.
    device: 기기 이름이나 종류. 기본은 스피커. 스피커는 유튜브에서 소리만 뽑아 틀고(몇 초 걸린다), 화면이 있는 「거실」은 YouTube 앱에서 영상을 연다.
    title: 화면에 보일 제목(선택).
    enqueue: True 면 지금 재생 중인 것을 끊지 않고 그 뒤에 이어서 나오게 대기열에 붙인다. 재생 중인 것이 없으면 바로 재생한다.
    검색어만으로는 틀 수 없다. 영상 주소가 필요하다. TV 화면에서 직접 검색하려면 `tv_open_app` 과 `tv_type` 을 쓴다.
    """
    d = await pick(device)
    if url.startswith(("http://", "https://")):
        r = await api("POST", f"/api/{d['id']}/play_url", {"url": url, "title": title, "enqueue": enqueue, "wait": False})
        if r.get("pending"):  # 스피커 유튜브: 소리 주소를 찾는 몇 초를 기다리지 않는다
            return (f"「{d['name']}」에 유튜브 재생을 요청했다. 소리 주소를 찾는 중이라 5초쯤 뒤에 나온다. "
                    "안 나오면 `list_devices` 에 사유가 보인다.")
    else:  # 방송국이나 즐겨찾기 이름. 서버가 이름을 맞추고, 주소가 매번 바뀌는 방송국은 그때 주소를 받아 온다
        r = await api("POST", f"/api/{d['id']}/play_name", {"name": url, "enqueue": enqueue})
    how = r.get("via")
    name = r.get("title") or title
    head = f"「{d['name']}」의 대기열에 붙였다." if r.get("enqueued") else f"「{d['name']}」에서 재생을 시작했다."
    warn = " 이 스트림은 원래 사이트 정보(Referer 등)를 요구해 기기에서 안 열릴 수 있다. 안 나오면 `list_devices` 로 확인한다." if r.get("needs_headers") else ""
    return head + (f" ({how})" if how else "") + (f" 제목: {name}" if name else "") + warn


@mcp.tool()
async def radio_search(query: str) -> str:
    """라디오 방송국을 이름으로 찾는다. 「재즈 라디오 뭐 있어」, 「KBS 채널 뭐 있어」, 「BBC 라디오 찾아 줘」에 쓴다.

    query: 방송국 이름이나 그 일부(예: 「KBS」, 「jazz」, 「BBC Radio 4」).
    서버의 방송국 표와 공개 방송국 목록(radio-browser.info)에서 찾아 이름과 주소를 돌려준다. 한국 방송국을 먼저 찾고 없으면 전 세계에서 찾는다.
    틀려면 `play` 의 url 에 그 이름(방송국 표에 있는 것)이나 주소를 넣는다. 「라디오 틀어」처럼 이름이 분명하면 찾지 말고 바로 `play` 에 이름을 넣어도 된다.
    """
    found = await api("GET", f"/api/radio/search?q={quote(query)}")
    if not found:
        return f"「{query}」에 맞는 방송국을 찾지 못했다."
    return "\n".join(f"- {f['name']}" + (f" ({f['country']}, {f['codec']}): {f['url']}" if f.get("url") else " [방송국 표, 이름으로 재생]")
                     for f in found)


@mcp.tool()
async def favorites(action: str = "list", name: str | None = None, url: str | None = None, note: str | None = None) -> str:
    """틀 수 있는 라디오 방송국과 즐겨찾기를 보거나, 즐겨찾기를 더하거나 뺀다. 「라디오 뭐 있어」, 「즐겨찾기 뭐 있어」, 「이 주소를 재즈 라디오로 저장해」에 쓴다.

    유튜브 영상 주소도 저장할 수 있다. 「이 노래 주말 아침 노래로 기억해」처럼 다시 틀 것을 모아 두는 곳이다.
    action: 목록(list), 추가(add, name 과 url 필요), 빼기(remove, name 필요. 사용자가 더한 것만 뺄 수 있다).
    note: 추가할 때 함께 적어 둘 말(누가 좋아하는지, 어떤 때 듣는지). 이름처럼 검색된다.
    저장한 것을 틀 때는 `play` 의 url 자리에 이름이나 note 의 일부를 넣는다(예: 「주말 아침」).
    """
    a = {"list": "list", "목록": "list", "add": "add", "추가": "add", "저장": "add",
         "remove": "remove", "빼기": "remove", "삭제": "remove"}.get(norm(action))
    if not a:
        raise ToolError("action 은 목록, 추가, 빼기 중 하나여야 한다.")
    if a == "list":
        favs = await api("GET", "/api/favorites")
    elif a == "add":
        if not name or not url:
            raise ToolError("추가하려면 name 과 url 이 필요하다.")
        favs = await api("POST", "/api/favorites", {"name": name, "url": url, "note": note})
    else:
        if not name:
            raise ToolError("뺄 즐겨찾기의 name 이 필요하다.")
        favs = await api("POST", "/api/favorites/remove", {"name": name})
    return "라디오·즐겨찾기:\n" + ("\n".join(
        f"- {f['name']}" + (f" (별칭: {', '.join(f['aliases'])})" if f.get("aliases") else "")
        + (" [라디오]" if f.get("station") else f": {f['url']}" + (" (기본)" if f["builtin"] else ""))
        + (f" — {f['note']}" if f.get("note") else "") for f in favs) or "없음")


@mcp.tool()
async def youtube_search(query: str, limit: int = 5, channel_latest: bool = False) -> str:
    """유튜브에서 검색어로 영상을 찾아 제목과 주소를 돌려준다. 「뉴진스 신곡 찾아 줘」, 「아이들 볼 만한 과학 영상」에 쓴다.

    channel_latest 가 True 면 query 를 채널 이름으로 보고 그 채널의 최신 영상을 새것부터 보여 준다(「폭간트 채널 최근 영상 뭐 있어」).

    로그인 없이 하는 공개 검색이다. 사용자의 유튜브 계정 추천이나 시청 기록은 볼 수 없다.
    찾은 주소는 `play`(스피커, 소리만)나 `tv_play_youtube`(TV, 광고 없이)에 넘긴다. 바로 틀려면 `youtube_play` 를 쓴다.
    """
    if channel_latest:
        ch = await api("GET", f"/api/youtube/channel?q={quote(query)}&limit={limit}")
        found = [{**v, "channel": ch.get("channel")} for v in ch.get("videos") or []]
    else:
        found = await api("GET", f"/api/youtube/search?q={quote(query)}&limit={limit}")
    if not found:
        return f"「{query}」로 찾은 영상이 없다."
    return "\n".join(f"{i}. {v['title']} — {v.get('channel') or '?'}"
                     + (f", {v['seconds'] // 60}:{v['seconds'] % 60:02d}" if v.get("seconds") else ", 실시간" if v.get("live") else "")
                     + f"\n   {v['url']}" for i, v in enumerate(found, 1))


@mcp.tool()
async def youtube_play(query: str, device: str = "거실", channel_latest: bool = False, ctx: Context | None = None) -> str:
    """유튜브에서 찾아 바로 튼다. 「TV 에 뽀로로 틀어 줘」, 「스피커로 아이유 밤편지 틀어 줘」, 「폭간트 채널 최신 영상 틀어 줘」에 쓴다.

    query: 검색어. channel_latest 가 True 면 채널 이름으로 보고 그 채널의 가장 새 영상을 튼다.
    device: 「거실」(TV, 화면이 꺼져 있으면 스스로 켠다)이나 「스피커」(소리만).
    TV 는 디버그 모드가 있으면 SmartTube 로 광고 없이, 없으면(무선 디버깅이 꺼짐, 또는 서버에서 쓰지 않게 함) 기본 유튜브 앱으로(광고) 열고 그 까닭을 알려 준다. 스피커는 디버그 모드와 무관하다.
    찾기 시작할 때와 틀었을 때 스피커가 한마디씩 알린다(토크백).
    무엇이 틀어졌는지 제목과 주소를 돌려준다. 다른 결과를 고르려면 `youtube_search` 로 본 뒤 주소로 튼다.
    """
    await tell(ctx, 1, 3, f"유튜브에서 「{query}」 찾는 중")
    d = await pick(device)
    if d["type"] != "audio":  # 스피커로 틀 때는 곧 나올 소리와 겹치지 않게 말하지 않는다
        await talk(f"알겠습니다. {query} 찾고 있어요.")
    if channel_latest:
        ch = await api("GET", f"/api/youtube/channel?q={quote(query)}&limit=1")
        found = [{**v, "channel": ch.get("channel")} for v in ch.get("videos") or []]
    else:
        found = await api("GET", f"/api/youtube/search?q={quote(query)}&limit=1")
    if not found:
        raise ToolError(f"「{query}」로 찾은 영상이 없다.")
    v = found[0]
    await tell(ctx, 2, 3, f"찾음: {v['title']}. 「{d['name']}」에 보내는 중")
    if d["type"] == "audio":
        await api("POST", f"/api/{d['id']}/play_url", {"url": v["url"], "wait": False})
        how = f"「{d['name']}」에 재생을 요청했다(5초쯤 뒤에 소리가 난다)."
    else:
        woke = await screen_on()
        st = await adb_info()
        if st.get("connected"):
            await api("POST", "/api/tv/adb/open", {"url": v["url"], "package": "org.smarttube.stable"})
            how = "TV 의 SmartTube 로 열었다(광고 없음)." + woke
        else:
            await tv_ready()
            await api("POST", "/api/tv/app", {"link": v["url"]})
            how = f"{adb_why(st)} TV 의 기본 유튜브 앱으로 열었다(광고가 나온다)." + woke
        await api("POST", "/api/watch/opened", {"title": v["title"], "url": v["url"], "channel": v.get("channel")})
        await talk("찾았어요. TV를 켜고 틀고 있어요." if woke else "찾았어요. TV에서 틀었습니다.")
    return f"{how} 제목: {v['title']} — {v.get('channel') or '?'} ({v['url']})"


@mcp.tool()
async def media_control(action: str, device: str = "스피커", seconds: float | None = None) -> str:
    """재생 중인 것을 제어한다. 「일시정지」, 「다시 재생」, 「멈춰」, 「30초 뒤로」에 쓴다.

    action: 재생(play, 일시정지된 것을 이어서), 일시정지(pause), 정지(stop, 재생을 끝내고 대기열도 비움), 종료(quit, 기기의 Cast 앱을 닫음),
            탐색(seek, seconds 로 이동), 앞으로(forward, seconds 만큼 건너뜀), 뒤로(back, seconds 만큼 되돌림),
            다음(next, 대기열의 다음 곡), 이전(previous, 대기열의 앞 곡).
    device: 기기 이름이나 종류. 기본은 스피커.
    seconds: 탐색이면 이동할 위치(초, 예: 90), 앞으로/뒤로면 건너뛸 길이(초, 예: 30).
    라이브 스트림이나 길이를 모르는 것은 탐색이 안 된다.
    """
    a = norm(action)
    amap = {"재생": "play", "play": "play", "resume": "play", "이어서": "play",
            "일시정지": "pause", "pause": "pause", "정지": "stop", "stop": "stop", "멈춰": "stop",
            "종료": "quit", "quit": "quit", "닫기": "quit",
            "탐색": "seek", "seek": "seek", "앞으로": "forward", "forward": "forward", "뒤로": "back", "back": "back",
            "다음": "next", "next": "next", "다음곡": "next", "이전": "prev", "previous": "prev", "prev": "prev", "이전곡": "prev"}
    if a not in amap:
        raise ToolError("action 은 재생, 일시정지, 정지, 종료, 탐색, 앞으로, 뒤로, 다음, 이전 중 하나여야 한다.")
    a = amap[a]
    d = await pick(device)
    if a in ("play", "pause", "stop", "next", "prev"):
        await api("POST", f"/api/{d['id']}/media", {"action": a})
        return f"「{d['name']}」 {dict(play='이어서 재생', pause='일시정지', stop='정지', next='다음 곡으로 넘기기', prev='이전 곡으로 돌아가기')[a]} 명령을 보냈다."
    if a == "quit":
        await api("POST", f"/api/{d['id']}/quit")
        return f"「{d['name']}」의 Cast 앱을 닫았다."
    if seconds is None:
        raise ToolError("seconds(초)가 필요하다.")
    if not d["can_seek"]:
        raise ToolError(f"「{d['name']}」에서 지금 재생 중인 것은 탐색할 수 없다(재생 중이 아니거나 라이브다).")
    pos = seconds if a == "seek" else d["position"] + (seconds if a == "forward" else -seconds)
    pos = max(0.0, min(pos, d["duration"] or pos))
    await api("POST", f"/api/{d['id']}/seek", {"position": pos, "paused": d["player"] == "PAUSED"})
    return f"「{d['name']}」 재생 위치를 {round(pos)}초로 옮겼다."


@mcp.tool()
async def say(text: str, device: str = "스피커", voice: str | None = None,
              at: str | None = None, in_minutes: float | None = None, rate: float = 1.2) -> str:
    """스피커로 문장을 소리 내어 읽는다. 지금 바로, 또는 정한 시각에. 「스피커로 5분 남았다고 말해」, 「9시에 잘 시간이라고 말해 줘」, 「10분 뒤에 불 끄라고 해」에 쓴다.

    text: 읽을 문장. 말하는 사람의 시점이 아니라 스피커가 그대로 읽을 문장으로 쓴다(예: 「5분 남았습니다」).
    device: 기기 이름이나 종류. 기본은 스피커. 듣던 라디오나 음악이 있으면 말한 뒤 다시 튼다. 긴 글도 된다.
    voice: 쓰지 않는다. 항상 구글 음성(남성)으로 읽는다. 구글이 응답하지 않으면 오류가 난다.
    rate: 읽는 속도. 기본 1.2(조금 빠르게), 1 이 보통.
    at: 말할 시각 "HH:MM"(24시간, 예: "21:00"). 이미 지난 시각이면 내일 그 시각.
    in_minutes: 지금부터 몇 분 뒤(예: 10, 0.5). at 과 함께 쓰지 않는다. 둘 다 비우면 지금 바로 말한다.
    예약 목록과 취소는 `schedules` 로 한다. 매일 되풀이하거나, 말하기가 아닌 예약(라디오 켜기, 끄기)은 `schedule` 을 쓴다.
    """
    if at is not None and in_minutes is not None:
        raise ToolError("at 과 in_minutes 는 하나만 쓴다.")
    d = await pick(device)
    body = {"text": text, "voice": voice, "rate": rate}
    if at is not None:
        body["at"] = at
    if in_minutes is not None:
        body["delay"] = in_minutes * 60
    r = await api("POST", f"/api/{d['id']}/say", body)
    if j := r.get("scheduled"):
        return f"「{d['name']}」가 {j['when'].replace('T', ' ')} 에 말하도록 예약했다(번호 {j['id']}): {text}"
    return f"「{d['name']}」로 말했다: {text}" + (f" (끝나면 「{r['resumes']}」로 돌아간다)" if r.get("resumes") else "")


def job_line(j: dict) -> str:
    what = {"say": f"말하기 「{j['text']}」", "play": f"재생 「{j['name']}」", "stop": "끄기",
            "volume": f"볼륨 {round((j['level'] or 0) * 100)}"}.get(j["action"], j["action"])
    return (f"- {j['id']}: {j['when'].replace('T', ' ')}" + (" 매일" if j["daily"] else "") + f" 「{j['device']}」 {what} [{j['state']}]"
            + (f" ({j['error']})" if j["error"] else ""))


@mcp.tool()
async def schedule(action: str, device: str = "스피커", at: str | None = None, in_minutes: float | None = None,
                   daily: bool = False, name: str | None = None, text: str | None = None, level: int | None = None) -> str:
    """정한 시각에 스피커가 할 일을 예약한다. 「아침 7시에 KBS 클래식 틀어 줘」, 「매일 밤 10시에 꺼 줘」, 「30분 뒤에 꺼」(취침 타이머), 「매일 8시에 학교 갈 시간이라고 말해」에 쓴다.

    action: 재생(play, name 에 방송국·즐겨찾기 이름이나 주소), 끄기(stop, 재생을 멈추고 앱을 닫음), 말하기(say, text 에 문장), 볼륨(volume, level 에 0~100).
    at: 시각 "HH:MM"(24시간). 이미 지난 시각이면 내일. in_minutes: 지금부터 몇 분 뒤. 둘 중 하나는 꼭 준다.
    daily: True 면 매일 그 시각에 되풀이한다(at 과 함께).
    예약은 서버 파일에 남아 서버를 다시 켜도 유지된다. 다만 그 시각에 TV Hub 서버(이 맥)가 켜져 있어야 실행된다. 목록과 취소는 `schedules`.
    """
    a = {"play": "play", "재생": "play", "틀기": "play", "켜기": "play", "stop": "stop", "끄기": "stop", "정지": "stop",
         "say": "say", "말하기": "say", "volume": "volume", "볼륨": "volume"}.get(norm(action))
    if not a:
        raise ToolError("action 은 재생, 끄기, 말하기, 볼륨 중 하나여야 한다.")
    if (at is None) == (in_minutes is None):
        raise ToolError("at 과 in_minutes 중 하나만 준다.")
    d = await pick(device)
    body = {"action": a, "at": at, "delay": None if in_minutes is None else in_minutes * 60, "daily": daily,
            "name": name, "text": text, "level": None if level is None else level / 100}
    j = (await api("POST", f"/api/{d['id']}/schedule", body))["scheduled"]
    return "예약했다.\n" + job_line(j)


@mcp.tool()
async def schedules(cancel: str | None = None) -> str:
    """예약해 둔 일(말하기, 라디오 켜기, 끄기)을 보거나 취소한다. 「예약 뭐 있어」, 「아침 라디오 예약 취소해」에 쓴다.

    cancel: 취소할 예약의 번호(예약할 때 알려 준 값, 이 도구의 목록에도 나온다). 비우면 목록만 보여 준다.
    """
    if cancel:
        return "취소했다.\n" + job_line(await api("POST", f"/api/schedules/{cancel}/cancel", {}))
    jobs = await api("GET", "/api/schedules")
    return "예약:\n" + "\n".join(job_line(j) for j in jobs) if jobs else "예약이 없다."


@mcp.tool()
async def speaker_info(device: str = "스피커") -> str:
    """스피커에 맞춰 둔 알람과 타이머, 블루투스 연결, 야간 모드, 이퀄라이저, 스피커 그룹을 읽는다. 「알람 몇 시에 맞춰져 있어」, 「타이머 남았어?」, 「블루투스 뭐 연결돼 있어」에 쓴다.

    읽기만 한다. 알람·타이머를 만들거나 바꾸는 것은 이 도구로 못 한다(스피커에 말로 하거나 구글 홈 앱에서 한다).
    """
    d = await pick(device, kind="audio")
    o = await api("GET", f"/api/{d['id']}/overview")

    def t(x):
        return (x or "?").replace("T", " ")

    def items(xs, f):
        return ", ".join(f(x) for x in xs) or "없음"

    nm, bt, eq = o["night_mode"], o["bluetooth"], o["equalizer"]
    w = (nm.get("windows") or [None])[0]
    return "\n".join([
        f"「{d['name']}」",
        "- 알람: " + items(o["alarms"], lambda a: t(a["when"]) + (f" {a['label']}" if a.get("label") else "")
                         + (" (반복)" if a.get("repeat_days") else "")),
        "- 타이머: " + items(o["timers"], lambda x: t(x["when"]) + " 에 울림"
                          + (f" ({x['minutes']}분짜리)" if x.get("minutes") else "") + (f" {x['label']}" if x.get("label") else "")),
        f"- 블루투스: 페어링 모드 {'켜짐' if bt['pairing_mode'] else '꺼짐'}, 연결 {items(bt['connected'], str)}, 짝지은 기기 {items(bt['paired'], str)}",
        f"- 야간 모드: {'켜짐' if nm['enabled'] else '꺼짐'}" + (f"({w['start_hour']:g}시부터 {w['length_hours']:g}시간)" if w else "")
        + f", 방해 금지 {'켜짐' if nm['do_not_disturb'] else '꺼짐'}",
        f"- 이퀄라이저: 저음 {eq['bass_db']} dB, 고음 {eq['treble_db']} dB",
        "- 알람·타이머 볼륨: " + ("?" if o.get("alarm_volume") is None else str(round(o["alarm_volume"] * 100)))
        + f", 알림 {'켜짐' if o.get('notifications_enabled') else '꺼짐' if o.get('notifications_enabled') is False else '?'}",
        f"- 스피커 그룹: {items(o['groups'], str)}",
        f"- 펌웨어 {o['firmware']}, 켜진 지 {o['uptime_hours']}시간, Wi-Fi {o['wifi']}",
    ])


# ---------------------------------------------------------------- 도구: Google TV

async def tv_ready() -> dict:
    st = await api("GET", "/api/tv")
    if st["state"] != "연결됨":
        raise ToolError(f"Google TV 리모컨이 {st['state']} 상태다." + (f" ({st['error']})" if st.get("error") else "")
                        + " 필요하면 `POST /api/tv/connect` 로 다시 연결하거나 서버 화면(/tv)에서 페어링한다.")
    return st


@mcp.tool()
async def tv_power(on: bool) -> str:
    """[디버그 모드 없이 동작] Google TV 를 켜거나 끈다. 「거실 TV 켜」, 「TV 꺼」에 쓴다.

    on: True 면 켜기, False 면 끄기. 이미 그 상태면 아무것도 보내지 않는다.
    """
    if on:  # 스틱만이 아니라 TV 본체까지 켠다
        note = await screen_on()
        await talk("TV를 켜고 있어요." if note else "TV는 이미 켜져 있어요.")
        return note.strip() or "스틱과 TV 본체가 이미 켜져 있다."
    await tv_ready()
    r = await api("POST", "/api/tv/power", {"on": on})
    await talk("TV를 껐습니다." if r.get("sent") else "TV는 이미 꺼져 있어요.")
    return "TV 를 껐다." if r.get("sent") else "TV 가 이미 꺼져 있다."


async def tell(ctx: Context | None, step: int, total: int, message: str) -> None:
    """여러 단계를 거치는 도구가 지금 무엇을 하는지 에이전트 쪽에 중계한다. 받는 쪽이 안 보여 줘도 도구는 그대로 돈다."""
    if ctx is None:
        return
    try:
        await ctx.report_progress(step, total, message)
        await ctx.info(message)
    except Exception:
        pass


async def talk(text: str) -> None:
    """스피커로 한마디 알린다(토크백). 기다리지 않고, 실패해도 하던 일을 막지 않는다."""
    try:
        await api("POST", "/api/talkback", {"text": text})
    except ToolError:
        pass


@mcp.tool()
async def talkback(text: str | None = None, on: bool | None = None) -> str:
    """스피커가 한마디로 진행 상황을 알리게 한다. 오래 걸릴 일을 시작할 때 「알겠습니다. 폭간트 최신 영상을 찾고 있어요」처럼 쓴다.

    text: 스피커가 읽을 짧은 한 문장. 「알겠습니다」, 「~하고 있어요」, 「~했습니다」, 「~되었어요」 꼴로 쓴다. 바로 돌아온다.
    on: 토크백을 켜거나 끈다(「스피커 알림 꺼 줘」). text 없이 on 만 줄 수 있다.
    TV 를 켜거나 트는 도구는 끝날 때 스스로 알리므로, 그 결과를 이것으로 다시 말하지 않는다.
    """
    r = await api("POST", "/api/talkback", {"text": text, "on": on})
    state = "켜져" if r["talkback"] else "꺼져"
    return (f"스피커로 알렸다: {text}" if r.get("spoken") else f"알리지 않았다(토크백이 {state} 있다).") if text else f"토크백이 {state} 있다."


async def screen_on() -> str:
    """스틱과 TV 본체가 꺼져 있으면 켜는 신호를 보낸다. 켜질 때까지 기다리지 않는다. 보낸 것이 있으면 한 줄로 알려 준다."""
    try:
        r = await api("POST", "/api/tv/wake", {"wait": 0})
    except ToolError:
        return ""  # 옛 서버거나 스틱이 안 붙었다. 재생은 그대로 시도한다
    if not r.get("sent"):
        return ""
    return f" 화면이 꺼져 있어 켜는 신호를 먼저 보냈다({', '.join(r['sent'])}). TV 본체는 10초쯤 뒤에 켜진다."


@mcp.tool()
async def tv_screen() -> str:
    """[디버그 모드 없이 동작, 켜져 있으면 더 자세히] 거실 화면의 전원 상태: 스틱이 깨어 있는지, TV 본체가 켜져 있는지, HDMI-CEC 설정.

    「TV 켜져 있어?」, 「CEC 켜져 있어?」에 쓴다. 재생 도구(`tv_open_app`, `tv_play_youtube`)는 화면이 꺼져 있으면 스스로 켜므로
    재생 전에 이것을 부를 필요는 없다.
    """
    s = await api("GET", "/api/tv/screen")
    st = {} if s.get("adb") else await adb_info()
    word = {True: "켜짐", False: "꺼짐", None: "모름"}
    lines = [f"스틱: {word[s['stick_awake']]}", f"TV 본체(LG): {'켜짐' if s['tv_on'] else '꺼짐(네트워크에 없음)'}"]
    if c := s.get("cec"):
        lines.append(f"HDMI-CEC: {'켜짐' if c['enabled'] else '꺼짐'}, 스틱이 켜질 때 TV 도 켜기 {'켜짐' if c['wake_tv_on_play'] else '꺼짐'}, "
                     f"스틱을 끌 때 TV 도 끄기 {'꺼짐' if c['power_control_mode'] == 'none' else c['power_control_mode']}, "
                     f"스틱이 마지막으로 들은 TV 전원 {c['tv_power']}")
    else:
        lines.append(f"HDMI-CEC: {adb_why(st)} 읽지 못했다.")
        if s["stick_awake"] is None:
            lines[0] = "스틱: 모름(리모컨이 안 붙어 있고 디버그 모드도 없다)"
    return "\n".join(lines)


APPS = {  # 별칭 -> 패키지. 2026-12-13 앱 정리 뒤 스틱에 남은 것을 ADB 로 확인했다
    "youtube": "com.google.android.youtube.tv", "유튜브": "com.google.android.youtube.tv",
    "youtubekids": "com.google.android.youtube.tvkids", "유튜브키즈": "com.google.android.youtube.tvkids",
    "youtubemusic": "com.google.android.youtube.tvmusic", "유튜브뮤직": "com.google.android.youtube.tvmusic",
    "smarttube": "org.smarttube.stable", "스마트튜브": "org.smarttube.stable",
    "netflix": "com.netflix.ninja", "넷플릭스": "com.netflix.ninja",
    "disney+": "com.disney.disneyplus", "disneyplus": "com.disney.disneyplus",
    "디즈니플러스": "com.disney.disneyplus", "디즈니+": "com.disney.disneyplus",
    "primevideo": "com.amazon.amazonvideo.livingroom", "프라임비디오": "com.amazon.amazonvideo.livingroom",
    "coupangplay": "com.coupang.mobile.play", "쿠팡플레이": "com.coupang.mobile.play",
    "spotify": "com.spotify.tv.android", "스포티파이": "com.spotify.tv.android",
    "nova": "org.courville.nova",
    "synologyphotos": "com.synology.projectkailash", "시놀로지포토": "com.synology.projectkailash",
    "playstore": "com.android.vending", "플레이스토어": "com.android.vending",
    "설정": "com.android.tv.settings", "settings": "com.android.tv.settings",
}
# 디버그 모드 없이 리모컨 프로토콜로 여는 주소(스틱에서 열리는 것을 확인한 것만).
# 이 스틱은 market://launch 와 패키지 이름만으로는 열리지 않는다
REMOTE_LINKS = {"com.google.android.youtube.tv": "https://www.youtube.com", "com.netflix.ninja": "netflix://"}
PKG_RE = r"[A-Za-z][\w]*(\.[\w]+)+"


def app_package(app: str) -> str:
    """앱 이름이나 패키지 이름을 패키지 이름으로."""
    a = app.strip()
    if norm(a) in APPS:
        return APPS[norm(a)]
    if re.fullmatch(PKG_RE, a):
        return a
    raise ToolError(f"「{app}」은 모르는 앱이다. 아는 이름: {', '.join(sorted({k for k in APPS if k.isascii()}))}. "
                    "패키지 이름(com.xxx.yyy)을 직접 줄 수도 있다. 설치된 앱은 `tv_apps` 로 본다.")


def app_link(app: str) -> str | None:
    """딥링크면 주소를, 앱이면 None 을 돌려준다."""
    a = app.strip()
    key = norm(a)
    if m := re.fullmatch(r"(?:netflix|넷플릭스)(?:작품|title)?[:#]?(\d{5,10})", key):  # 「netflix 80057281」
        return f"https://www.netflix.com/title/{m.group(1)}"
    if re.fullmatch(r"\d{5,10}", a):
        return f"https://www.netflix.com/title/{a}"
    return a if "://" in a else None


@mcp.tool()
async def tv_open_app(app: str) -> str:
    """[디버그 모드 없이 동작: 유튜브, 넷플릭스, 딥링크 / 그 밖의 앱은 디버그 모드 필요] Google TV 에서 앱이나 화면을 연다.

    「유튜브 열어」, 「넷플릭스 틀어」, 「이 영상 TV 로 열어」에 쓴다.
    app: 아래 중 하나.
      - 앱 이름: youtube, netflix 는 디버그 모드 없이 열린다.
        youtube kids, youtube music, smarttube, disney+, prime video, 쿠팡플레이, spotify, nova, play store, 설정과
        `tv_apps` 의 패키지 이름은 디버그 모드가 켜져 있어야 열린다.
      - 넷플릭스 작품 번호(숫자만, 예: 80057281): 그 작품을 바로 재생한다 (디버그 모드 없이)
      - 딥링크: https://www.youtube.com/watch?v=... 처럼 앱이 처리하는 주소. 유튜브 영상은 바로 재생된다 (디버그 모드 없이)
    광고 없이 유튜브 영상을 틀려면 `tv_play_youtube` 를 쓴다. TV 가 꺼져 있으면 스스로 켠 뒤 연다(스틱과 TV 본체 모두).
    """
    await tv_ready()
    woke = await screen_on()
    if link := app_link(app):
        await api("POST", "/api/tv/app", {"link": link})
        return f"TV 에서 열도록 보냈다. ({link})" + woke
    p = app_package(app)
    if p in REMOTE_LINKS:  # 디버그 모드 없이 되는 길이 있으면 그 길로 간다
        await api("POST", "/api/tv/app", {"link": REMOTE_LINKS[p]})
        await talk(f"TV를 켜고 {app} 여는 중이에요." if woke else f"TV에서 {app} 열었습니다.")
        return f"TV 에서 「{app}」을 열었다. ({REMOTE_LINKS[p]})" + woke
    st = await adb_info()
    if not st.get("connected"):
        raise ToolError(f"「{app}」은 디버그 모드가 있어야 열 수 있다. " + adb_down(st))
    await api("POST", "/api/tv/adb/launch", {"package": p})
    await talk(f"TV를 켜고 {app} 여는 중이에요." if woke else f"TV에서 {app} 열었습니다.")
    return f"TV 에서 「{app}」을 열었다. ({p})" + woke


@mcp.tool()
async def tv_play_youtube(url: str, ctx: Context | None = None) -> str:
    """[디버그 모드 필요, 없으면 광고 있는 유튜브 앱으로 대신 연다] 유튜브 영상을 TV 의 SmartTube 로 광고 없이 튼다.

    「이 영상 TV 에서 광고 없이 틀어」에 쓴다.
    url: 유튜브 영상 주소(https://www.youtube.com/watch?v=... 나 https://youtu.be/...). 검색어로는 못 튼다.
    디버그 모드를 못 쓰면(무선 디버깅이 꺼져 있거나 서버에서 쓰지 않게 해 둠) 기본 유튜브 앱으로 열고(광고가 나온다) 그 까닭을 알려 준다.
    """
    u = url.strip()
    if not re.match(r"https://(www\.|m\.)?(youtube\.com|youtu\.be)/", u):
        raise ToolError("유튜브 영상 주소가 아니다.")
    await tell(ctx, 1, 2, "스틱과 TV 본체 전원 확인 중")
    woke = await screen_on()
    await tell(ctx, 2, 2, ("TV 를 켜는 신호를 보냈다. " if woke else "") + "영상을 여는 중")
    st = await adb_info()
    if st.get("connected"):
        await api("POST", "/api/tv/adb/open", {"url": u, "package": "org.smarttube.stable"})
        await api("POST", "/api/watch/opened", {"url": u})
        await talk("TV를 켜고 영상을 틀고 있어요." if woke else "TV에서 영상을 틀었습니다.")
        return "SmartTube 로 영상을 열었다(광고 없음)." + woke
    await tv_ready()
    await api("POST", "/api/tv/app", {"link": u})
    await api("POST", "/api/watch/opened", {"url": u})
    how = "광고 없이 틀려면 `tv_debug_use(True)` 로 다시 쓰게 한다." if st.get("use") is False else "광고 없이 틀려면 스틱의 무선 디버깅을 켠다."
    return f"{woke.strip()} {adb_why(st)} 기본 유튜브 앱으로 열었다(광고가 나온다). {how}".strip()


@mcp.tool()
async def tv_debug_use(use: bool | None = None) -> str:
    """[디버그 모드 없이 동작] 서버가 스틱의 디버그 모드(ADB)를 쓸지 정하거나 지금 설정을 본다.

    「디버그 모드 쓰지 마」, 「ADB 없이 돌려 봐」, 「디버그 모드 다시 써」에 쓴다.
    use: False 면 무선 디버깅이 켜져 있어도 쓰지 않는다. 그러면 유튜브는 기본 앱으로 열리고(광고), 앱별 시간·제목·앱 막기·하루 한도는 멈춘다.
         True 면 다시 쓴다. 비우면 지금 설정만 알려 준다. 서버를 다시 켜도 유지된다.
    스틱의 무선 디버깅 자체를 켜고 끄지는 않는다. 그것은 TV 의 개발자 옵션에서 한다.
    """
    st = await api("POST", "/api/tv/adb/use", {"use": use}) if use is not None else await api("GET", "/api/tv/adb")
    if not st["use"]:
        return "디버그 모드를 쓰지 않는다. 리모컨·Cast 로만 동작한다."
    return "디버그 모드를 쓴다. " + ("지금 붙어 있다." if st["connected"] else f"지금은 붙어 있지 않다: {st.get('error')}")


@mcp.tool()
async def tv_now() -> str:
    """[디버그 모드 없이 동작, 켜져 있으면 더 자세히] 거실 TV 화면에 지금 무엇이 나오는지 본다.

    「TV 에서 지금 뭐 보고 있어?」에 쓴다. TV 본체가 켜져 있는지, 어느 입력인지(스틱, 게임기, 셋톱), 스틱의 앱과 재생 제목을 알려 준다.
    디버그 모드가 켜져 있으면: 스틱의 앱과 재생 상태, 앱이 알려 주는 제목(유튜브는 나오고 SmartTube·넷플릭스는 안 나온다).
    디버그 모드가 없으면(무선 디버깅이 꺼짐, 또는 서버에서 쓰지 않게 함): TV 가 켜져 있고 스틱 입력이라는 것까지. 스틱의 앱은 모르고, 제목은 Cast 로 보낸 것만 안다.
    제목을 모른다고 나오면 `lg_screenshot` 으로 화면을 받아 직접 읽는다.
    """
    n = await api("GET", "/api/watch/now")
    if n["screen"] != "켜짐":
        return f"TV 화면: {n['screen']}."
    where = {"stick": "Google TV 스틱", "input": "다른 입력", "lg": "LG 내장 앱"}.get(n["source"], "모름")
    t = f"TV 화면: 켜짐. {where}: {n['name'] or n['app'] or '모름'}"
    if n["state"]:
        t += f" ({n['state']})"
    if n["title"]:
        t += f"\n제목: {n['title']}"
    if n["unknown"]:
        t += "\n모르는 것: " + ", ".join(n["unknown"])
    if (o := n.get("last_opened")) and not n["title"]:
        t += f"\n서버가 마지막으로 튼 것({o['t'][11:16]}): {o.get('title') or o.get('url')}. 그 뒤 리모컨으로 바꿨을 수 있다."
    if not n["title"]:
        t += "\n제목이 필요하면 `lg_screenshot` 으로 화면을 본다."
    if n["adb"] or n["source"] != "stick":
        return t
    return t + f"\n({adb_why(await adb_info())} 스틱의 앱은 알 수 없다.)"


def clock(sec: int) -> str:
    return f"{sec // 3600}시간 {sec % 3600 // 60}분" if sec >= 3600 else f"{sec // 60}분"


@mcp.tool()
async def tv_watch_log(day: str = "") -> str:
    """[디버그 모드 없이 동작, 켜져 있으면 더 자세히] 거실 TV 로 그날 무엇을 얼마나 봤는지 서버의 기록을 본다.

    「오늘 TV 얼마나 봤어?」, 「오늘 뭐 봤어?」, 「어제 유튜브 몇 분 봤어?」에 쓴다.
    day: YYYY-MM-DD. 비우면 오늘. 하루는 자정에 나뉜다.
    서버가 30초마다 화면을 보고 적은 기록이다. 서버가 꺼져 있던 시간은 빠진다. 누가 봤는지는 모른다.
    디버그 모드가 켜져 있던 동안: 스틱의 앱별 시간, 실제 재생 시간, 앱이 알려 준 제목.
    꺼져 있던 동안: 「Google TV 스틱」으로 뭉쳐서 화면이 켜져 있던 시간만.
    스틱이 스스로 센 값은 `tv_usage` 에 있다(구간이 자정 기준이 아니다).
    """
    r = await api("GET", "/api/watch/log" + (f"?day={quote(day)}" if day else ""))
    if not r["recorded"]:
        return f"{r['day']} 기록이 없다(서버가 꺼져 있었거나 TV 를 켜지 않았다)."
    t = f"{r['day']} 기록 구간 {r['recorded']['first'][11:16]}~{r['recorded']['last'][11:16]}, 화면이 켜져 있던 시간 {clock(r['screen_seconds'])}"
    for a in r["apps"]:
        t += f"\n- {a['name']}: {clock(a['seconds'])}"
        if a["played"]:
            t += f" (재생 {clock(a['played'])})"
        if a["source"] == "stick" and a["adb_seconds"] < a["seconds"]:
            t += " [일부는 디버그 모드를 못 써서 앱을 구분하지 못했다]"
    if r["titles"]:
        t += "\n본 것:" + "".join(f"\n- {x['first']} {x['title']} ({x['app']}, {clock(x['seconds'])})" for x in r["titles"])
    if r["opened"]:
        t += "\n서버가 튼 것:" + "".join(f"\n- {o['t'][11:16]} {o.get('title') or o.get('url')}" for o in r["opened"])
    return t


@mcp.tool()
async def tv_apps() -> str:
    """[디버그 모드 필요] Google TV 에 설치된 앱을 본다. 「TV 에 무슨 앱 있어?」, 「막아 둔 앱 뭐야?」에 쓴다.

    패키지 이름과 막힘 여부가 나온다.
    """
    apps = await adb("GET", "/apps")
    return "\n".join(f"- {a['name'] or a['package']} ({a['package']})" + (" [막힘]" if a["blocked"] else "")
                     + ("" if a["user_installed"] else " [기본 앱]") for a in apps)


@mcp.tool()
async def tv_usage() -> str:
    """[디버그 모드 필요] 스틱이 센 앱별 사용 시간을 본다. 서버 기록(`tv_watch_log`)이 없는 시간까지 볼 때 쓴다.

    스틱이 스스로 센 값이고, 구간은 스틱이 정한다(돌려주는 「집계 구간」을 본다. 자정 기준이 아니라 전날 저녁부터일 수 있다).
    자정부터 센 하루치는 `tv_watch_log` 에 있다. TV 전원을 뽑았다 꽂으면 기록이 다시 시작될 수 있다.
    """
    u = await adb("GET", "/usage")
    rows = [f"- {a['name'] or a['package']}: {a['seconds'] // 60}분 {a['seconds'] % 60}초 (마지막 {a['last_used'][11:16]})"
            for a in u["apps"] if a["package"] not in ("com.google.android.apps.tv.launcherx", "com.android.systemui")]
    return f"집계 구간: {u['range']}\n" + ("\n".join(rows) or "쓴 앱이 없다.")


@mcp.tool()
async def tv_close_app(app: str) -> str:
    """[디버그 모드 필요] Google TV 에서 앱을 강제로 끈다. 「넷플릭스 꺼」, 「유튜브 종료해」에 쓴다.

    app 은 `tv_open_app` 과 같은 이름이나 패키지. 디버그 모드 없이 화면만 벗어나려면 `tv_press` 로 「홈」을 누른다.
    """
    p = app_package(app)
    await adb("POST", "/stop", {"package": p})
    return f"「{app}」을 껐다. ({p})"


@mcp.tool()
async def tv_block_app(app: str, blocked: bool = True, message: str = "지금은 볼 수 없어요") -> str:
    """[디버그 모드 필요] 자녀 제어: Google TV 의 앱 하나를 막거나 푼다. 「유튜브 막아」, 「유튜브 다시 풀어 줘」에 쓴다.

    blocked: True 면 막는다(켜져 있으면 끄고, 열려고 하면 message 가 뜬다). False 면 푼다. 앱과 데이터는 그대로다.
    설정과 Play 스토어는 막을 수 없다. 막아 둔 것은 디버그 모드가 꺼지거나 서버에서 쓰지 않게 해도 그대로 막혀 있고, 풀 때 다시 디버그 모드가 필요하다.
    """
    p = app_package(app)
    if blocked:
        await adb("POST", "/block", {"package": p, "message": message})
        return f"「{app}」을 막았다. ({p})"
    await adb("POST", "/unblock", {"package": p})
    return f"「{app}」을 풀었다. ({p})"


@mcp.tool()
async def tv_allow_only(apps: list[str]) -> str:
    """[디버그 모드 필요] 자녀 제어: 적어 준 앱만 남기고 직접 설치한 나머지 앱을 모두 막는다.

    「유튜브 키즈랑 넷플릭스만 되게 해」에 쓴다.
    apps: 허용할 앱 이름이나 패키지 목록. 빈 목록이면 막아 둔 것을 모두 푼다(「앱 제한 다 풀어」).
    """
    r = await adb("POST", "/allow-only", {"packages": [app_package(a) for a in apps]})
    return f"막은 앱 {len(r['blocked'])}개, 푼 앱 {len(r['unblocked'])}개." + (f" 막힘: {', '.join(r['blocked'])}" if r["blocked"] else "")


@mcp.tool()
async def tv_time_limit(app: str | None = None, minutes: int | None = None) -> str:
    """[디버그 모드 필요] 자녀 제어: 앱의 하루 시청 한도를 정하거나 본다.

    「유튜브 하루 60분만」, 「유튜브 한도 없애」, 「시간 한도 어떻게 돼 있어?」에 쓴다.
    app: 앱 이름이나 패키지. 없으면 지금 한도와 오늘 쓴 시간만 보여 준다.
    minutes: 하루 한도(분). None 이면 그 앱의 한도를 없앤다.
    한도를 넘기면 그날은 앱이 막히고 다음 날 풀린다. TV Hub 서버가 켜져 있고 디버그 모드가 붙어 있는 동안에만 지켜진다.
    디버그 모드가 안 붙어 있거나 서버에서 쓰지 않게 해 둔 동안에는 한도를 읽지도 정하지도 못하고, 이미 걸린 한도도 지켜지지 않는다
    (넘겨도 막히지 않고, 막혀 있던 앱이 다음 날 풀리지도 않는다. 다시 붙으면 다시 지켜진다).
    """
    try:
        if app:
            r = await adb("POST", "/limits", {"package": app_package(app), "minutes": minutes})
        else:
            r = await adb("GET", "/limits")
    except ToolError as e:
        if "디버그 모드가 필요" in str(e):
            raise ToolError(str(e) + " 그동안 하루 시청 한도는 지켜지지 않는다(앱이 막히지도 풀리지도 않는다).") from e
        raise
    if not r["limits"]:
        return "걸어 둔 한도가 없다."
    return "\n".join(f"- {p}: 하루 {m}분, 오늘 {r['used_minutes'].get(p, 0)}분 씀" + (" [오늘 막힘]" if p in r["blocked_today"] else "")
                     for p, m in r["limits"].items())


@mcp.tool()
async def tv_install_apk(path: str) -> str:
    """[디버그 모드 필요] 이 맥에 있는 APK 파일을 Google TV 에 설치한다. path 는 .apk 파일의 절대 경로. 내려받기는 하지 않는다."""
    await adb("POST", "/install", {"path": path})
    return f"설치했다: {path}"


KEYS = {
    "위": "DPAD_UP", "up": "DPAD_UP", "아래": "DPAD_DOWN", "down": "DPAD_DOWN",
    "왼쪽": "DPAD_LEFT", "left": "DPAD_LEFT", "오른쪽": "DPAD_RIGHT", "right": "DPAD_RIGHT",
    "확인": "DPAD_CENTER", "ok": "DPAD_CENTER", "enter": "DPAD_CENTER", "선택": "DPAD_CENTER", "center": "DPAD_CENTER",
    "뒤로": "BACK", "back": "BACK", "홈": "HOME", "home": "HOME", "설정": "SETTINGS", "settings": "SETTINGS",
    "볼륨올림": "VOLUME_UP", "볼륨업": "VOLUME_UP", "volume_up": "VOLUME_UP", "volumeup": "VOLUME_UP",
    "볼륨내림": "VOLUME_DOWN", "볼륨다운": "VOLUME_DOWN", "volume_down": "VOLUME_DOWN", "volumedown": "VOLUME_DOWN",
    "음소거": "VOLUME_MUTE", "mute": "VOLUME_MUTE", "volume_mute": "VOLUME_MUTE",
    "재생": "MEDIA_PLAY_PAUSE", "일시정지": "MEDIA_PLAY_PAUSE", "재생/일시정지": "MEDIA_PLAY_PAUSE",
    "play_pause": "MEDIA_PLAY_PAUSE", "playpause": "MEDIA_PLAY_PAUSE", "play": "MEDIA_PLAY_PAUSE", "pause": "MEDIA_PLAY_PAUSE",
    "다음": "MEDIA_NEXT", "next": "MEDIA_NEXT", "이전": "MEDIA_PREVIOUS", "previous": "MEDIA_PREVIOUS",
    "되감기": "MEDIA_REWIND", "rewind": "MEDIA_REWIND", "빨리감기": "MEDIA_FAST_FORWARD", "fast_forward": "MEDIA_FAST_FORWARD",
    "정지": "MEDIA_STOP", "stop": "MEDIA_STOP",
}


def to_keys(items: list[str]) -> list[str]:
    out = []
    for it in items:
        k, n = it, 1
        if m := re.fullmatch(r"(.+?)\s*[*x×]\s*(\d{1,2})", it.strip()):
            k, n = m.group(1), int(m.group(2))
        key = KEYS.get(norm(k)) or (k.strip().upper() if k.strip().upper().startswith(("DPAD_", "MEDIA_", "VOLUME_")) else None)
        if not key:
            raise ToolError(f"「{it}」은 모르는 키다. 쓸 수 있는 키: 위, 아래, 왼쪽, 오른쪽, 확인, 뒤로, 홈, 설정, 볼륨 올림, "
                            "볼륨 내림, 음소거, 재생/일시정지, 다음, 이전, 되감기, 빨리감기, 정지.")
        out += [key] * n
    return out


@mcp.tool()
async def tv_press(keys: list[str]) -> str:
    """[디버그 모드 없이 동작] Google TV 리모컨 키를 순서대로 누른다. 「아래로 두 번 내려가서 확인」, 「홈으로 가」, 「TV 볼륨 올려」에 쓴다.

    keys: 키 이름 목록, 앞에서부터 차례로 누른다. 예: ["아래", "아래", "확인"], ["홈"], ["볼륨 올림", "볼륨 올림"].
      같은 키를 되풀이하려면 "아래*3" 처럼 쓴다(최대 99).
      쓸 수 있는 키: 위, 아래, 왼쪽, 오른쪽, 확인, 뒤로, 홈, 설정, 볼륨 올림, 볼륨 내림, 음소거,
      재생/일시정지, 다음, 이전, 되감기, 빨리감기, 정지. (영어 up/down/left/right/ok/back/home 도 된다)
    화면은 보이지 않으므로 어디에 있는지 모르면 홈으로 간 뒤 세는 편이 안전하다. 키 사이에 짧은 간격을 둔다.
    """
    if not keys:
        raise ToolError("누를 키가 없다.")
    seq = to_keys(keys)
    if len(seq) > 40:
        raise ToolError("한 번에 40개까지만 누를 수 있다.")
    await tv_ready()
    for i, k in enumerate(seq):
        await api("POST", "/api/tv/key", {"key": k})
        if i < len(seq) - 1:
            await asyncio.sleep(0.25)
    return f"TV 리모컨 키 {len(seq)}개를 보냈다: {' '.join(seq)}"


@mcp.tool()
async def tv_type(text: str) -> str:
    """[디버그 모드 없이 동작] Google TV 의 입력창(검색창 등)에 글자를 넣는다. 「유튜브에서 ○○ 검색해」 처럼 앱을 연 뒤 검색어를 넣을 때 쓴다.

    text: 입력할 글자. 입력창이 이미 선택돼 있어야 한다(보통 `tv_press` 로 검색창으로 이동해 「확인」을 눌러 키보드를 띄운 뒤).
    입력 뒤 검색을 실행하려면 `tv_press` 로 「확인」을 누른다.
    """
    if not text:
        raise ToolError("입력할 글자가 없다.")
    await tv_ready()
    await api("POST", "/api/tv/text", {"text": text})
    return f"TV 에 글자를 보냈다: {text}"


# ---------------------------------------------------------------- 도구: LG TV (webOS)

from mcp.server.mcpserver import Image  # noqa: E402


async def api_bytes(path: str) -> bytes:
    """`api()` 는 JSON 만 받으니 이미지처럼 바이트로 오는 응답은 여기서 받는다."""
    try:
        async with httpx.AsyncClient(base_url=BASE, timeout=30) as c:
            r = await c.get(path)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise ToolError(f"{OFF_MSG} (주소: {BASE})")
    except httpx.HTTPError as e:
        raise ToolError(f"TV Hub 서버와 통신하지 못했다 ({BASE}): {e!r}")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except Exception:
            detail = r.text[:200]
        raise ToolError(f"TV Hub 서버 오류 {r.status_code}: {detail}")
    return r.content


async def lg_ready() -> dict:
    st = await api("GET", "/api/lg")
    if st["state"] != "연결됨":
        raise ToolError(f"LG TV 가 {st['state']} 상태다." + (f" ({st['error']})" if st.get("error") else "")
                        + " TV 가 꺼져 있으면 `lg_power` 로 켠다. 안 켜지면 서버 화면(/lg)에서 「연결 · 허용 요청」을 누른다.")
    return st


@lg_tool
async def lg_status() -> str:
    """LG TV 의 지금 상태를 요약한다. 「LG TV 켜져 있어?」, 「LG TV 지금 뭐 틀어져 있어?」, 조작한 결과를 확인할 때 쓴다.

    켜짐 여부, 지금 앱이나 입력, 볼륨, 음소거, 소리 출력, 입력 목록(이름과 기기 연결 여부)을 돌려준다.
    """
    st = await api("GET", "/api/lg")
    if st["state"] != "연결됨":
        return f"LG TV: {st['state']}" + (f" ({st['error']})" if st.get("error") else "") + ". 꺼져 있으면 `lg_power` 로 켠다."
    vol = "?" if st.get("volume") is None else st["volume"]
    out = [f"LG TV {st.get('model') or ''}: {'켜짐' if st.get('is_on') else '꺼짐(대기)'}",
           f"지금: {st.get('current_app') or '없음'}" + (f" (입력 {st['input_label']})" if st.get("input_label") else ""),
           f"볼륨 {vol}/{st.get('volume_max')}" + (" 음소거" if st.get("muted") else "") + f", 소리 출력 {st.get('sound_output')}",
           "입력: " + ", ".join(f"{i['label']}({'연결됨' if i['connected'] else '연결 안 됨'})" for i in st.get("inputs", []))]
    return "\n".join(out)


@lg_tool
async def lg_power(on: bool) -> str:
    """LG TV 를 켜거나 끈다. 「LG TV 꺼」, 「LG TV 켜」에 쓴다.

    on: True 면 켜기, False 면 끄기. 끄기는 연결된 상태에서만 된다.
    켜기는 Wake-on-LAN 신호만 보낸다. TV 설정이나 대기 상태에 따라 안 켜질 수 있으니, 몇 초 뒤 `lg_status` 로 확인한다.
    화면만 끄고 소리를 듣고 싶으면 `lg_screen` 을 쓴다.
    """
    if not on:
        await lg_ready()
    await api("POST", "/api/lg/power", {"on": on})
    return ("LG TV 에 켜기 신호(Wake-on-LAN)를 보냈다. 안 켜질 수 있으니 몇 초 뒤 `lg_status` 로 확인한다."
            if on else "LG TV 를 껐다.")


@lg_tool
async def lg_volume(level: int | None = None, step: str | None = None, mute: bool | None = None) -> str:
    """LG TV 의 볼륨을 조절한다. 「LG TV 볼륨 20」, 「LG TV 소리 좀 키워」, 「LG TV 음소거」에 쓴다.

    level: 0~100 으로 맞춘다(예: 20).
    step: 한 칸씩. "up" 이나 "down" (올림, 내림도 된다).
    mute: True 면 음소거, False 면 해제.
    셋 중 하나 이상을 준다. 같이 주면 level, step, mute 순서로 적용한다.
    """
    if level is None and step is None and mute is None:
        raise ToolError("level, step, mute 중 하나가 필요하다.")
    done = []
    if level is not None:
        await lg_ready()
        await api("POST", "/api/lg/volume", {"level": max(0, min(100, level))})
        done.append(f"볼륨을 {max(0, min(100, level))}(으)로 맞췄다")
    if step is not None:
        d = {"up": "up", "올림": "up", "올려": "up", "down": "down", "내림": "down", "내려": "down"}.get(norm(step))
        if not d:
            raise ToolError("step 은 up 이나 down 이다.")
        await api("POST", "/api/lg/volume_step", {"dir": d})
        done.append("한 칸 " + ("올렸다" if d == "up" else "내렸다"))
    if mute is not None:
        await api("POST", "/api/lg/mute", {"muted": mute})
        done.append("음소거를 " + ("켰다" if mute else "풀었다"))
    await asyncio.sleep(0.5)
    st = await api("GET", "/api/lg")
    return f"LG TV: {', '.join(done)}. 지금 볼륨 {st.get('volume')}" + (" (음소거)" if st.get("muted") else "") + "."


@lg_tool
async def lg_input(name: str) -> str:
    """LG TV 의 입력(HDMI 등)을 바꾼다. 「LG TV 닌텐도 스위치로 바꿔」, 「HDMI2 로」, 「셋톱으로 돌려」에 쓴다.

    name: 입력 이름의 일부(예: "스위치", "스틱", "셋톱박스", "HDMI2"). 이름, 별칭, HDMI 번호 어느 쪽으로도 찾는다.
      HDMI1 닌텐도 스위치, HDMI2 Google TV 스틱, HDMI3 Hello TV 셋톱박스다.
    못 찾거나 여럿이면 입력 목록을 오류로 알려 준다. 화면이 바뀌므로 사용자가 말했을 때만 쓴다.
    """
    await lg_ready()
    items = await api("GET", "/api/lg/inputs")
    q = norm(name)
    if not q:
        raise ToolError("입력 이름이 비었다.")

    def hay(i: dict) -> list[str]:
        return [norm(i.get("label") or ""), norm(i.get("id") or "").replace("com.webos.app.", ""),
                norm(i.get("tv_label") or ""), *(norm(a) for a in i.get("aliases") or [])]

    exact = [i for i in items if q in hay(i)]
    part = exact or [i for i in items if any(q in h for h in hay(i))]
    if len(part) != 1:
        lst = ", ".join(f"「{i['label']}」({'연결됨' if i['connected'] else '연결 안 됨'})" for i in items)
        raise ToolError(f"「{name}」에 맞는 입력이 {'여럿' if part else '없'}다. 입력 목록: {lst}")
    i = part[0]
    await api("POST", "/api/lg/input", {"input_id": i["id"]})
    return f"LG TV 입력을 「{i['label']}」(으)로 바꿨다." + ("" if i["connected"] else " (그 입력에는 기기가 연결돼 있지 않다)")


LG_APP_ALIASES = {  # 한국어·줄임 별칭 -> TV 앱 제목에 들어 있는 말
    "유튜브": "youtube", "넷플릭스": "netflix", "디즈니플러스": "disney", "디즈니+": "disney", "디즈니": "disney",
    "프라임비디오": "primevideo", "아마존": "primevideo", "웨이브": "wavve", "유튜브키즈": "youtubekids",
}


@lg_tool
async def lg_apps() -> str:
    """LG TV 에 설치된 앱 이름 목록을 보여 준다. 「LG TV 에 무슨 앱 있어?」, 앱 이름을 정확히 모를 때 쓴다."""
    await lg_ready()
    apps = await api("GET", "/api/lg/apps")
    return f"LG TV 앱 {len(apps)}개: " + ", ".join(a["title"] for a in apps)


@lg_tool
async def lg_open_app(name: str) -> str:
    """LG TV 의 내장 앱으로 앱을 연다. 「LG TV 에서 유튜브 열어」, 「LG 내장 넷플릭스 틀어」에 쓴다.

    이 집은 LG 내장 앱을 기본으로는 쓰지 않는다. 유튜브·넷플릭스 등은 HDMI2 의 Google TV 스틱(`tv_*` 도구)으로 보고,
    LG TV 는 전원·볼륨·입력 전환에 쓴다. 사용자가 「LG 내장 앱」이라고 분명히 말했을 때만 이 도구를 쓴다.

    name: 앱 제목의 일부(대소문자, 공백 무시). 한국어 별칭도 된다: 유튜브(YouTube), 넷플릭스(Netflix),
    디즈니플러스(Disney+), 프라임비디오(Prime Video), 웨이브(wavve) 등. 한글 제목은 그대로 부분 일치한다(인터넷, 음악, 왓챠). 못 찾거나 여럿이면 후보를 알려 준다.
    특정 유튜브 영상을 틀려면 `lg_youtube` 를 쓴다. 화면이 바뀌므로 사용자가 말했을 때만 쓴다.
    """
    await lg_ready()
    apps = await api("GET", "/api/lg/apps")
    q = norm(name)
    q = LG_APP_ALIASES.get(q, q)
    exact = [a for a in apps if norm(a["title"]) == q]
    part = exact or [a for a in apps if q in norm(a["title"]) or q in norm(a["id"])]
    if len(part) != 1:
        cand = part or apps
        raise ToolError(f"「{name}」에 맞는 앱이 {'여럿' if part else '없'}다. " + ("후보: " if part else "설치된 앱: ")
                        + ", ".join(a["title"] for a in cand))
    a = part[0]
    await api("POST", "/api/lg/app", {"app_id": a["id"]})
    return f"LG TV 에서 「{a['title']}」을(를) 열도록 보냈다."


LG_KEYS = {
    "위": "UP", "up": "UP", "아래": "DOWN", "down": "DOWN", "왼쪽": "LEFT", "left": "LEFT", "오른쪽": "RIGHT", "right": "RIGHT",
    "확인": "ENTER", "ok": "ENTER", "enter": "ENTER", "선택": "ENTER", "뒤로": "BACK", "back": "BACK",
    "홈": "HOME", "home": "HOME", "메뉴": "MENU", "menu": "MENU", "나가기": "EXIT", "exit": "EXIT", "정보": "INFO", "info": "INFO",
    "내앱": "MYAPPS", "최근": "RECENT", "입력": "INPUT_HUB", "빠른설정": "QMENU", "가이드": "GUIDE",
    "빨강": "RED", "초록": "GREEN", "노랑": "YELLOW", "파랑": "BLUE",
    "볼륨올림": "VOLUMEUP", "볼륨업": "VOLUMEUP", "볼륨내림": "VOLUMEDOWN", "볼륨다운": "VOLUMEDOWN", "음소거": "MUTE", "mute": "MUTE",
    "채널올림": "CHANNELUP", "채널내림": "CHANNELDOWN", "재생": "PLAY", "play": "PLAY", "일시정지": "PAUSE", "pause": "PAUSE",
    "정지": "STOP", "stop": "STOP", "되감기": "REWIND", "빨리감기": "FASTFORWARD", "자막": "CC", "화면비": "ASPECT_RATIO",
    "목록": "LIST", "편성표": "PROGRAM", "대시": "DASH",
}
LG_RAW_KEYS = {*"0123456789", "VOLUMEUP", "VOLUMEDOWN", "MUTE", "CHANNELUP", "CHANNELDOWN", "PLAY", "PAUSE", "STOP",
               "REWIND", "FASTFORWARD", "DASH", "CC", "ASTERISK", "LIST", "AD", "SAP", "PROGRAM", "3D_MODE", "ASPECT_RATIO",
               "UP", "DOWN", "LEFT", "RIGHT", "ENTER", "BACK", "HOME", "MENU", "EXIT", "INFO", "MYAPPS", "RECENT",
               "INPUT_HUB", "QMENU", "GUIDE", "RED", "GREEN", "YELLOW", "BLUE"}


def to_lg_keys(items: list[str]) -> list[str]:
    out = []
    for it in items:
        k, n = it, 1
        if m := re.fullmatch(r"(.+?)\s*[*x×]\s*(\d{1,2})", it.strip()):
            k, n = m.group(1), int(m.group(2))
        key = LG_KEYS.get(norm(k)) or (k.strip().upper() if k.strip().upper() in LG_RAW_KEYS else None)
        if not key:
            raise ToolError(f"「{it}」은 모르는 키다. 쓸 수 있는 키: 위, 아래, 왼쪽, 오른쪽, 확인, 뒤로, 홈, 메뉴, 나가기, 정보, "
                            "빨강, 초록, 노랑, 파랑, 볼륨 올림, 볼륨 내림, 음소거, 채널 올림, 채널 내림, 재생, 일시정지, 정지, "
                            "되감기, 빨리감기, 숫자 0~9, 자막, 화면비, 목록.")
        out += [key] * n
    return out


@lg_tool
async def lg_press(keys: list[str]) -> str:
    """LG TV 리모컨 키를 순서대로 누른다. 「LG TV 아래로 두 번 내려가서 확인」, 「홈으로 가」, 「채널 올려」에 쓴다.

    keys: 키 이름 목록, 앞에서부터 차례로 누른다. 예: ["아래", "아래", "확인"], ["홈"], ["5", "7", "확인"].
      같은 키를 되풀이하려면 "아래*3" 처럼 쓴다(최대 99, 전체 40개까지).
      쓸 수 있는 키: 위, 아래, 왼쪽, 오른쪽, 확인, 뒤로, 홈, 메뉴, 나가기, 정보, 빨강, 초록, 노랑, 파랑, 볼륨 올림, 볼륨 내림,
      음소거, 채널 올림, 채널 내림, 재생, 일시정지, 정지, 되감기, 빨리감기, 숫자 0~9, 자막, 화면비, 목록. (영어 up/down/ok/back/home 도 된다)
    화면이 보이지 않으니 어디에 있는지 모르면 `lg_screenshot` 으로 먼저 본다. 키 사이에 0.25초 간격을 둔다.
    """
    if not keys:
        raise ToolError("누를 키가 없다.")
    seq = to_lg_keys(keys)
    if len(seq) > 40:
        raise ToolError("한 번에 40개까지만 누를 수 있다.")
    await lg_ready()
    await api("POST", "/api/lg/buttons", {"buttons": seq, "delay": 0.25})
    return f"LG TV 리모컨 키 {len(seq)}개를 보냈다: {' '.join(seq)}"


@lg_tool
async def lg_type(text: str, enter: bool = False) -> str:
    """LG TV 의 입력창(검색창 등)에 글자를 넣는다. 「LG TV 유튜브에서 ○○ 검색해」처럼 앱을 연 뒤 검색어를 넣을 때 쓴다.

    text: 입력할 글자. TV 화면에 키보드나 입력창이 떠 있어야 한다(보통 `lg_press` 로 검색창에서 「확인」을 눌러 띄운다).
    enter: True 면 글자를 넣은 뒤 엔터(검색 실행)까지 누른다.
    """
    if not text:
        raise ToolError("입력할 글자가 없다.")
    await lg_ready()
    await api("POST", "/api/lg/text", {"text": text, "enter": enter})
    return f"LG TV 에 글자를 보냈다: {text}" + (" (엔터 포함)" if enter else "")


@lg_tool
async def lg_message(text: str) -> str:
    """LG TV 화면에 잠깐 뜨는 알림 글(토스트)을 보낸다. 「LG TV 에 5분 남았다고 띄워」에 쓴다.

    text: 화면에 띄울 짧은 글.
    """
    await lg_ready()
    await api("POST", "/api/lg/toast", {"message": text})
    return f"LG TV 화면에 글을 띄웠다: {text}"


@lg_tool
async def lg_screenshot() -> Image:
    """LG TV 가 지금 내보내는 화면을 이미지로 받는다(1920x1080 JPEG). 화면이 보이지 않으니 키를 누르기 전후에 이걸로 확인한다.

    「LG TV 지금 뭐 나와?」, 「제대로 열렸는지 봐」, 메뉴 위치를 모를 때 쓴다. 외부 입력(셋톱박스 등) 화면도 찍힌다.
    """
    await lg_ready()
    return Image(data=await api_bytes("/api/lg/screenshot"), format="jpeg")


@lg_tool
async def lg_youtube(video: str) -> str:
    """LG TV 의 내장 앱으로 유튜브 영상을 바로 재생한다. 「LG 내장 유튜브로 이거 틀어」에 쓴다.

    이 집은 LG 내장 앱을 기본으로는 쓰지 않는다. 유튜브·넷플릭스 등은 HDMI2 의 Google TV 스틱(`tv_*` 도구)으로 보고,
    LG TV 는 전원·볼륨·입력 전환에 쓴다. 사용자가 「LG 내장 앱」이라고 분명히 말했을 때만 이 도구를 쓴다.

    video: 영상 주소(youtube.com/watch?v=…, youtu.be/…, youtube.com/shorts/…)나 11자 영상 id.
    검색어만으로는 못 튼다. 검색은 `lg_open_app` 으로 유튜브를 열고 `lg_press`, `lg_type` 으로 한다. 화면이 바뀐다.
    """
    r = await api("POST", "/api/lg/youtube", {"video": video})
    return f"LG TV 에서 유튜브 영상 {r['video_id']} 재생을 보냈다."


@lg_tool
async def lg_media(action: str) -> str:
    """LG TV 의 재생을 제어한다. 「LG TV 일시정지」, 「다시 재생」, 「되감기」에 쓴다.

    action: 재생(play), 일시정지(pause), 정지(stop), 되감기(rewind), 빨리감기(fast_forward).
    """
    a = {"재생": "play", "play": "play", "일시정지": "pause", "pause": "pause", "정지": "stop", "stop": "stop",
         "되감기": "rewind", "rewind": "rewind", "빨리감기": "fast_forward", "fast_forward": "fast_forward",
         "fastforward": "fast_forward"}.get(norm(action))
    if not a:
        raise ToolError("action 은 재생, 일시정지, 정지, 되감기, 빨리감기 중 하나여야 한다.")
    await lg_ready()
    await api("POST", "/api/lg/media", {"action": a})
    return f"LG TV 에 {action} 을(를) 보냈다."


@lg_tool
async def lg_sound_output(output: str) -> str:
    """LG TV 의 소리가 나올 곳을 바꾼다. 「LG TV 소리를 사운드바(광출력)로」, 「TV 스피커로 돌려」에 쓴다.

    output: tv_speaker(TV 내장), external_optical(광출력), external_arc(HDMI ARC), lineout, headphone,
      external_speaker, tv_external_speaker, tv_speaker_headphone, bt_soundbar(블루투스 사운드바) 중 하나.
    지금 값은 `lg_status` 에 나온다. 소리 경로가 바뀌므로 사용자가 말했을 때만 쓴다.
    """
    await lg_ready()
    await api("POST", "/api/lg/sound_output", {"output": output.strip()})
    return f"LG TV 소리 출력을 {output.strip()}(으)로 바꿨다."


@lg_tool
async def lg_screen(on: bool) -> str:
    """LG TV 화면만 끄거나 켠다(소리는 그대로). 「화면만 꺼 줘, 음악은 계속」, 「화면 다시 켜」에 쓴다.

    on: True 면 화면 켜기, False 면 화면 끄기. 전원을 끄는 것이 아니다(전원은 `lg_power`).
    """
    await lg_ready()
    await api("POST", "/api/lg/screen", {"on": on})
    return "LG TV 화면을 " + ("켰다." if on else "껐다(소리는 그대로).")


def run_http() -> None:
    """Streamable HTTP 로 띄운다. 127.0.0.1 에만 열고, Host 헤더는 이 맥과 TVHUB_MCP_HOSTS 에 적은 이름만 받는다."""
    from mcp.server.transport_security import TransportSecuritySettings

    port = int(os.environ.get("TVHUB_MCP_PORT", "8766"))
    extra = [h.strip() for h in os.environ.get("TVHUB_MCP_HOSTS", "").split(",") if h.strip()]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"] + [x for h in extra for x in (h, h + ":*")],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
        + [x for h in extra for x in ("https://" + h, "https://" + h + ":*")],
    )
    mcp.run("streamable-http", host="127.0.0.1", port=port, transport_security=security)


if __name__ == "__main__":
    import sys

    mode = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("TVHUB_MCP", "stdio")).lstrip("-")
    if mode in ("http", "streamable-http"):
        run_http()
    elif mode == "stdio":
        mcp.run()
    else:
        sys.exit("쓰는 법: tvhub_mcp.py [stdio|http]")
