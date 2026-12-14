# /// script
# requires-python = ">=3.12"
# dependencies = ["mcp>=2", "httpx", "uvicorn", "websockets", "pillow", "pypdfium2", "zeroconf"]
# ///
"""Home Hub MCP 다리: Home Assistant 가 찾은 집 안 기기를 그때그때 도구로 내놓고, 모르는 기기는 「사용법 카드」로 더한다.

실행: uv run mcp/ha_bridge.py            (stdio)
      uv run mcp/ha_bridge.py http       (Streamable HTTP, http://127.0.0.1:8767/mcp)
      uv run mcp/ha_bridge.py cards      (카드 목록)
      uv run mcp/ha_bridge.py approve <카드 id>   (사람이 터미널에서 승인. 에이전트는 승인할 수 없다)
      uv run mcp/ha_bridge.py reject <카드 id>

Home Assistant 주소는 HA_URL(기본 http://127.0.0.1:8123), 토큰은 HA_TOKEN 또는 HA_TOKEN_FILE 이 가리키는 json 의 "token".
포트는 HOMEHUB_MCP_PORT, 테일넷으로 들어오는 Host 는 HOMEHUB_MCP_HOSTS 에 적는다.

사용법 카드는 코드가 아니라 설명서다. 서버는 카드에 적힌 정해진 종류의 동작만 실행한다.
  kind "ipp"  : 네트워크 프린터에 IPP 로 인쇄, 취소, 상태 조회
  kind "http" : 집 안(사설 주소) 기기에 정해 둔 HTTP 요청
흐름: card_discover(네트워크에서 기기 찾기) → card_propose(등록과 기기 확인) → 사람이 approve → card_run.
카드에는 집마다 다른 주소가 들어가므로 mcp/cards/ 는 git 에 올리지 않는다.
"""
from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import os
import re
import socket
import struct
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

ROOT = Path(__file__).resolve().parent.parent
HA = os.environ.get("HA_URL", "http://127.0.0.1:8123").rstrip("/")
TOKEN_FILE = Path(os.environ.get("HA_TOKEN_FILE", ROOT / "_작업/spike/ha/_secrets/ha.json"))
CARDS = Path(os.environ.get("HOMEHUB_CARDS", ROOT / "mcp/cards"))
ALIASES = CARDS / "_aliases.json"
PRINT_DIR = Path(os.environ.get("HOMEHUB_PRINT_DIR", ROOT / "_작업/print"))
# 에이전트가 부르면 안 되는 Home Assistant 관리 동작
BLOCKED_DOMAINS = {"homeassistant", "hassio", "backup", "recorder", "logger", "system_log", "frontend",
                   "shell_command", "python_script", "pyscript", "config", "persistent_notification"}

INSTRUCTIONS = """집 안 기기 허브. Home Assistant 가 네트워크에서 찾은 기기를 연결하고 다룬다.
처음에는 home_discover 로 찾은 기기를 보고, home_setup 으로 한 단계씩 연결한다(TV 화면의 승인이나 코드 입력은 사용자에게 안내한다).
연결된 기기는 home_devices 로 찾고, home_actions 로 할 수 있는 동작을 본 뒤 home_do 로 실행한다.
Home Assistant 가 못 다루는 기기는 card_propose 로 사용법 카드를 올린다. 카드는 사용자가 터미널에서 승인해야 쓸 수 있다.
사용자가 부르는 이름(「거실 불」)은 home_alias 로 기기에 붙여 둔다."""

mcp = MCPServer("homehub", instructions=INSTRUCTIONS)


# ---------- Home Assistant ----------

def _token() -> str:
    if t := os.environ.get("HA_TOKEN"):
        return t
    try:
        return json.loads(TOKEN_FILE.read_text())["token"]
    except Exception:
        raise ToolError(f"Home Assistant 토큰이 없다. HA_TOKEN 을 주거나 {TOKEN_FILE} 을 만든다.")


async def _ha(method: str, path: str, body=None):
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.request(method, HA + path, json=body, headers={"Authorization": "Bearer " + _token()})
    except httpx.HTTPError as e:
        raise ToolError(f"Home Assistant({HA})에 닿지 않는다: {e}")
    if r.status_code >= 400:
        raise ToolError(f"Home Assistant 가 거절했다({r.status_code}): {r.text[:300]}")
    return r.json() if r.content else None


async def _ha_ws(*msgs: dict) -> list:
    import websockets

    out = []
    async with websockets.connect(HA.replace("http", "ws", 1) + "/api/websocket", max_size=None) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": _token()}))
        if json.loads(await ws.recv()).get("type") != "auth_ok":
            raise ToolError("Home Assistant 토큰이 맞지 않는다.")
        for i, m in enumerate(msgs, 1):
            await ws.send(json.dumps({"id": i, **m}))
            r = json.loads(await ws.recv())
            if not r.get("success"):
                raise ToolError(f"Home Assistant 오류: {r.get('error')}")
            out.append(r["result"])
    return out


def _aliases() -> dict[str, list[str]]:
    try:
        return json.loads(ALIASES.read_text())
    except Exception:
        return {}


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def _flow_view(f: dict) -> dict:
    """설정 단계 하나를 에이전트가 사용자에게 안내할 수 있는 모양으로 줄인다."""
    out = {"flow_id": f.get("flow_id"), "기기 종류": f.get("handler"), "상태": f.get("type"), "단계": f.get("step_id")}
    if f.get("type") == "form":
        out["입력할 것"] = [{"이름": x.get("name"), "형식": x.get("type") or next(iter(x.get("selector", {})), None),
                         "필수": x.get("required", False)} for x in f.get("data_schema") or []]
        out["다음"] = "입력할 것이 비어 있으면 answers 없이 home_setup 을 다시 불러 확인한다. 있으면 사용자에게 물어 answers 로 넘긴다."
    elif f.get("type") == "menu":
        out["고를 것"] = f.get("menu_options")
        out["다음"] = 'answers 에 {"next_step_id": "<고른 것>"} 을 넘긴다.'
    elif f.get("type") == "create_entry":
        out["결과"] = f"연결됨: {f.get('title')}"
    elif f.get("type") == "abort":
        out["결과"] = f"중단됨: {f.get('reason')}"
    for k in ("description_placeholders", "errors"):
        if f.get(k):
            out[k] = f[k]
    return out


@mcp.tool()
async def home_discover() -> dict:
    """집 네트워크에서 찾았지만 아직 연결하지 않은 기기와, 이미 연결된 것을 보여 준다. 셋업의 첫 단계다."""
    flows, entries = await _ha_ws({"type": "config_entries/flow/progress"}, {"type": "config_entries/get"})
    found = [{"flow_id": f["flow_id"], "기기 종류": f["handler"],
              "이름": ((f.get("context") or {}).get("title_placeholders") or {}).get("name")} for f in flows]
    return {"찾은 기기(연결 대기)": found,
            "연결된 것": [{"종류": e["domain"], "이름": e["title"], "상태": e["state"]} for e in entries],
            "다음": "연결하려면 home_setup(flow_id=...) 을 부른다. 목록에 없는 종류는 home_setup(kind=\"<통합 이름>\") 으로 시작한다."}


@mcp.tool()
async def home_setup(flow_id: str = "", kind: str = "", answers: dict | None = None) -> dict:
    """기기 연결을 한 단계 진행한다. 돌려준 「입력할 것」을 사용자에게 묻고, 답을 answers 에 담아 같은 flow_id 로 다시 부른다.

    flow_id: home_discover 가 준 값. 이어서 진행할 때도 같은 값을 쓴다.
    kind: 찾은 목록에 없는 기기를 직접 시작할 때의 Home Assistant 통합 이름(예: webostv, androidtv_remote, ipp).
    answers: 이 단계의 입력값. 처음 부를 때는 비운다. TV 화면에 뜨는 승인이나 코드는 사용자가 직접 보고 알려 준다.
    """
    base = "/api/config/config_entries/flow"
    if not flow_id:
        if not kind:
            raise ToolError("flow_id 나 kind 중 하나를 준다.")
        return _flow_view(await _ha("POST", base, {"handler": kind, "show_advanced_options": False}))
    if answers is None:
        return _flow_view(await _ha("GET", f"{base}/{flow_id}"))
    return _flow_view(await _ha("POST", f"{base}/{flow_id}", answers))


@mcp.tool()
async def home_devices(query: str = "", kind: str = "") -> list[dict]:
    """연결된 기기(엔티티)를 찾는다. 이름, 붙여 둔 별칭, 종류로 고른다.

    query: 이름이나 별칭의 일부(「거실」, 「주방 스피커」). 비우면 전부.
    kind: 종류로 좁힌다(media_player, light, switch, sensor, climate 등).
    """
    al, q = _aliases(), _norm(query)
    out = []
    for e in await _ha("GET", "/api/states"):
        eid, name = e["entity_id"], e["attributes"].get("friendly_name", "")
        if kind and not eid.startswith(kind + "."):
            continue
        names = [name, eid, *al.get(eid, [])]
        if q and not any(q in _norm(n) for n in names):
            continue
        out.append({"id": eid, "이름": name, "별칭": al.get(eid, []), "상태": e["state"],
                    **{k: v for k, v in e["attributes"].items()
                       if k in ("volume_level", "app_name", "media_title", "brightness", "temperature",
                                "current_temperature", "unit_of_measurement", "device_class")}})
    return out[:80]


@mcp.tool()
async def home_actions(device_id: str) -> list[dict]:
    """이 기기에 쓸 수 있는 동작과 인자를 보여 준다. Home Assistant 가 지금 아는 목록을 그대로 읽으므로 기기가 늘면 저절로 늘어난다."""
    domain = device_id.split(".", 1)[0]
    for d in await _ha("GET", "/api/services"):
        if d["domain"] == domain:
            return [{"동작": n, "설명": v.get("description") or v.get("name"),
                     "인자": {k: (f.get("description") or next(iter(f.get("selector", {})), "")) for k, f in v.get("fields", {}).items()}}
                    for n, v in d["services"].items()]
    raise ToolError(f"{domain} 종류에 쓸 수 있는 동작이 없다.")


@mcp.tool()
async def home_do(device_id: str, action: str, data: dict | None = None) -> dict:
    """기기에 동작을 실행한다. 먼저 home_actions 로 동작 이름과 인자를 확인한다.

    예: home_do("media_player.jubang_seupikeo", "volume_set", {"volume_level": 0.3})
    """
    domain = device_id.split(".", 1)[0]
    if domain in BLOCKED_DOMAINS:
        raise ToolError(f"{domain} 은 관리용이라 여기서 실행하지 않는다.")
    await _ha("POST", f"/api/services/{domain}/{action}", {"entity_id": device_id, **(data or {})})
    s = await _ha("GET", f"/api/states/{device_id}")
    return {"실행": f"{domain}.{action}", "지금 상태": s["state"]}


@mcp.tool()
async def home_alias(device_id: str, names: list[str]) -> dict:
    """사용자가 부르는 이름을 기기에 붙인다(「거실 불」, 「안방 보일러」). 같은 기기에 다시 부르면 바꿔 쓴다."""
    await _ha("GET", f"/api/states/{device_id}")  # 없는 기기면 여기서 오류
    al = _aliases()
    al[device_id] = [n.strip() for n in names if n.strip()]
    CARDS.mkdir(parents=True, exist_ok=True)
    ALIASES.write_text(json.dumps(al, ensure_ascii=False, indent=2))
    return {"기기": device_id, "별칭": al[device_id]}


# ---------- IPP (네트워크 프린터) ----------

IPP_OPS = {"print": 0x0002, "validate": 0x0004, "cancel": 0x0008, "jobs": 0x000A, "attrs": 0x000B}
T_INT, T_BOOL, T_ENUM, T_KEYWORD, T_URI, T_CHARSET, T_LANG, T_MIME, T_NAME = 0x21, 0x22, 0x23, 0x44, 0x45, 0x47, 0x48, 0x49, 0x42


def _ipp_attr(tag: int, name: str, value) -> bytes:
    if tag in (T_INT, T_ENUM):
        v = struct.pack(">i", value)
    elif tag == T_BOOL:
        v = b"\x01" if value else b"\x00"
    else:
        v = str(value).encode()
    n = name.encode()
    return struct.pack(">BH", tag, len(n)) + n + struct.pack(">H", len(v)) + v


def _ipp_encode(op: int, uri: str, op_attrs: list = (), job_attrs: list = (), doc: bytes = b"") -> bytes:
    b = struct.pack(">HHI", 0x0200, op, 1) + b"\x01"
    b += _ipp_attr(T_CHARSET, "attributes-charset", "utf-8") + _ipp_attr(T_LANG, "attributes-natural-language", "en")
    b += _ipp_attr(T_URI, "printer-uri", uri) + _ipp_attr(T_NAME, "requesting-user-name", "homehub")
    for a in op_attrs:
        b += _ipp_attr(*a)
    if job_attrs:
        b += b"\x02" + b"".join(_ipp_attr(*a) for a in job_attrs)
    return b + b"\x03" + doc


def _ipp_decode(b: bytes) -> tuple[int, dict]:
    status, pos, attrs, last = struct.unpack(">H", b[2:4])[0], 8, {}, None
    while pos < len(b):
        tag = b[pos]
        pos += 1
        if tag == 0x03:
            break
        if tag < 0x10:  # 묶음 구분
            continue
        nl = struct.unpack(">H", b[pos:pos + 2])[0]
        name = b[pos + 2:pos + 2 + nl].decode(errors="replace")
        pos += 2 + nl
        vl = struct.unpack(">H", b[pos:pos + 2])[0]
        raw = b[pos + 2:pos + 2 + vl]
        pos += 2 + vl
        val = struct.unpack(">i", raw)[0] if tag in (T_INT, T_ENUM) and vl == 4 else bool(raw[0]) if tag == T_BOOL and vl else raw.decode(errors="replace")
        last = name or last
        attrs.setdefault(last, []).append(val)
    return status, attrs


async def _ipp(uri: str, op: str, op_attrs: list = (), job_attrs: list = (), doc: bytes = b"") -> dict:
    u = urlsplit(uri)
    url = f"{'https' if u.scheme == 'ipps' else 'http'}://{u.hostname}:{u.port or 631}{u.path}"
    try:
        async with httpx.AsyncClient(timeout=120, verify=False) as c:  # 프린터는 자체 서명 인증서를 쓴다. 집 안 주소만 받는다
            r = await c.post(url, content=_ipp_encode(IPP_OPS[op], uri, op_attrs, job_attrs, doc), headers={"Content-Type": "application/ipp"})
    except httpx.HTTPError as e:
        raise ToolError(f"프린터({u.hostname})에 닿지 않는다: {e}")
    if r.status_code != 200 or len(r.content) < 8:
        raise ToolError(f"프린터가 IPP 로 답하지 않았다(HTTP {r.status_code}). 주소와 경로를 확인한다.")
    status, attrs = _ipp_decode(r.content)
    if status >= 0x0400:
        raise ToolError(f"프린터가 거절했다(IPP 0x{status:04x}): {attrs.get('status-message') or attrs.get('detailed-status-message') or ''}")
    return attrs


def _a4_jpegs(data: bytes, name: str, color: bool) -> list[bytes]:
    """PDF 나 이미지를 A4 300dpi JPEG 쪽들로 바꾼다. 프린터가 JPEG 와 래스터만 받는다."""
    from PIL import Image

    pages = []
    if data[:5] == b"%PDF-" or name.lower().endswith(".pdf"):
        import pypdfium2

        pdf = pypdfium2.PdfDocument(data)
        if len(pdf) > 10:
            raise ToolError(f"{len(pdf)}쪽이다. 한 번에 10쪽까지만 인쇄한다.")
        pages = [p.render(scale=300 / 72).to_pil() for p in pdf]
    else:
        pages = [Image.open(io.BytesIO(data))]
    out = []
    for im in pages:
        im = im.convert("RGB" if color else "L")
        if im.width > im.height:
            im = im.rotate(90, expand=True)
        W, H, M = 2480, 3508, 60
        im.thumbnail((W - 2 * M, H - 2 * M))
        page = Image.new(im.mode, (W, H), "white")
        page.paste(im, ((W - im.width) // 2, (H - im.height) // 2))
        buf = io.BytesIO()
        page.save(buf, "JPEG", quality=90, dpi=(300, 300))
        out.append(buf.getvalue())
    return out


async def _load_doc(source: str) -> tuple[bytes, str]:
    if re.match(r"https?://", source):
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
            r = await c.get(source)
        if r.status_code >= 400:
            raise ToolError(f"문서를 받지 못했다({r.status_code}).")
        if len(r.content) > 30_000_000:
            raise ToolError("30MB 가 넘는 문서는 받지 않는다.")
        return r.content, urlsplit(source).path
    p = (PRINT_DIR / source).resolve()
    if PRINT_DIR.resolve() not in p.parents or not p.is_file():
        raise ToolError(f"파일은 {PRINT_DIR} 안에 있는 것만 인쇄한다. 그 밖의 문서는 http(s) 주소로 준다.")
    return p.read_bytes(), p.name


async def _ipp_run(card: dict, action: str, args: dict) -> dict:
    uri = card["ipp"]["uri"]
    if action == "status":
        a = await _ipp(uri, "attrs")
        jobs = await _ipp(uri, "jobs")
        state = {3: "대기", 4: "인쇄 중", 5: "멈춤"}.get((a.get("printer-state") or [0])[0], "?")
        return {"프린터": (a.get("printer-make-and-model") or [""])[0], "상태": state,
                "사유": a.get("printer-state-reasons"), "대기 중인 작업": jobs.get("job-id", [])}
    if action == "cancel":
        await _ipp(uri, "cancel", [(T_INT, "job-id", int(args["job_id"]))])
        return {"취소": args["job_id"]}
    if action in ("print", "validate"):
        color, copies = bool(args.get("color", False)), max(1, min(int(args.get("copies", 1)), 5))
        job = [(T_INT, "copies", copies), (T_KEYWORD, "print-color-mode", "color" if color else "monochrome"),
               (T_KEYWORD, "media", "iso_a4_210x297mm")]
        if action == "validate":  # 종이를 쓰지 않는다
            await _ipp(uri, "validate", [(T_MIME, "document-format", "image/jpeg")], job)
            return {"확인": "프린터가 이 설정의 인쇄를 받는다(인쇄하지 않음)."}
        data, name = await _load_doc(str(args.get("source", "")))
        pages = _a4_jpegs(data, name, color)
        ids = []
        for i, pg in enumerate(pages, 1):
            r = await _ipp(uri, "print", [(T_NAME, "job-name", f"{Path(name).name or 'homehub'} {i}/{len(pages)}"),
                                          (T_MIME, "document-format", "image/jpeg")], job, pg)
            ids += r.get("job-id", [])
        return {"인쇄 보냄": f"{len(pages)}쪽 × {copies}부, {'컬러' if color else '흑백'}", "job_id": ids}
    raise ToolError("ipp 카드의 동작은 status, validate, print, cancel 이다.")


# ---------- 사용법 카드 ----------

def _private_host(host: str) -> str:
    """집 안(사설) 주소만 받는다. 이름은 풀어서 본다."""
    try:
        ip = socket.gethostbyname(host)
    except OSError:
        raise ToolError(f"{host} 를 찾지 못한다.")
    a = ipaddress.ip_address(ip)
    if not a.is_private or a.is_loopback:
        raise ToolError(f"{host}({ip})는 집 안 주소가 아니다. 카드는 집 안 기기만 다룬다.")
    return ip


def _card_path(cid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", cid):
        raise ToolError("카드 id 는 영문 소문자, 숫자, 하이픈으로 짓는다.")
    return CARDS / f"{cid}.json"


def _card_hash(card: dict) -> str:
    body = {k: card.get(k) for k in ("id", "kind", "ipp", "http", "actions")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def _load_card(cid: str) -> dict:
    p = _card_path(cid)
    if not p.exists():
        raise ToolError(f"카드 {cid} 가 없다.")
    return json.loads(p.read_text())


def _approved(card: dict) -> bool:
    return card.get("status") == "approved" and card.get("approved_hash") == _card_hash(card)


async def _verify(card: dict) -> dict:
    """카드가 말하는 기기가 실제로 그 기기인지 기기에게 직접 물어 확인한다."""
    if card["kind"] == "ipp":
        uri = card["ipp"]["uri"]
        ip = _private_host(urlsplit(uri).hostname)
        a = await _ipp(uri, "attrs")
        model = (a.get("printer-make-and-model") or [""])[0]
        want = " ".join(x for x in (card.get("maker"), card.get("model")) if x)
        ok = all(_norm(w) in _norm(model) for w in want.split()) if want else False
        return {"주소": ip, "기기가 밝힌 모델": model, "카드의 제조사·모델과 일치": ok,
                "받는 형식": a.get("document-format-supported"), "양면": a.get("sides-supported"),
                "색": a.get("print-color-mode-supported"), "JPEG 인쇄 가능": "image/jpeg" in (a.get("document-format-supported") or [])}
    if card["kind"] == "http":
        ip = _private_host(urlsplit(card["http"]["base"]).hostname)
        try:
            async with httpx.AsyncClient(timeout=8, verify=False) as c:
                r = await c.get(card["http"]["base"])
            seen = {"응답": r.status_code, "server": r.headers.get("server")}
        except httpx.HTTPError as e:
            seen = {"응답": f"닿지 않음: {e}"}
        return {"주소": ip, **seen, "카드의 제조사·모델과 일치": "확인하지 못함(HTTP 기기는 스스로 모델을 밝히지 않는다)"}
    raise ToolError("kind 는 ipp 나 http 다.")


DISCOVER_TYPES = {"_ipp._tcp.local.": "ipp", "_ipps._tcp.local.": "ipps"}


@mcp.tool()
async def card_discover(seconds: float = 3.0) -> list[dict]:
    """집 네트워크에서 카드로 등록할 수 있는 기기(지금은 IPP 프린터)를 mDNS 로 찾는다. Home Assistant 없이도 된다.

    돌려주는 uri 를 그대로 card_propose 의 ipp.uri 에 쓴다. 주소를 지어내지 말고 여기서 찾은 것만 쓴다.
    """
    import asyncio
    from zeroconf import ServiceStateChange
    from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

    found: dict[str, str] = {}

    def on_change(zeroconf, service_type, name, state_change):
        if state_change is not ServiceStateChange.Removed:
            found[name] = service_type

    azc = AsyncZeroconf()
    try:
        browser = AsyncServiceBrowser(azc.zeroconf, list(DISCOVER_TYPES), handlers=[on_change])
        await asyncio.sleep(max(1.0, min(float(seconds), 10.0)))
        out = []
        for name, stype in sorted(found.items()):
            info = AsyncServiceInfo(stype, name)
            if not await info.async_request(azc.zeroconf, 2000) or not info.server:
                continue
            props = {k.decode(errors="ignore"): (v or b"").decode(errors="ignore") for k, v in info.properties.items()}
            scheme = DISCOVER_TYPES[stype]
            host = info.server.rstrip(".")
            out.append({"이름": name.removesuffix("." + stype), "종류": "ipp", "모델": props.get("ty") or props.get("product", "").strip("()"),
                        "uri": f"{scheme}://{host}:{info.port}/{props.get('rp', 'ipp/print').lstrip('/')}",
                        "받는 형식": props.get("pdl", ""), "컬러": props.get("Color", ""), "양면": props.get("Duplex", "")})
        await browser.async_cancel()
    finally:
        await azc.async_close()
    return out or [{"결과": "찾은 기기가 없다. 기기 전원과 같은 네트워크인지 확인한다."}]


@mcp.tool()
async def card_propose(card: dict) -> dict:
    """Home Assistant 가 못 다루는 기기의 사용법 카드를 올린다. 올리면 서버가 기기에 직접 물어 확인하고, 사용자의 승인을 기다린다.

    card 형식:
      id: 영문 소문자·숫자·하이픈.   name: 사용자가 부를 이름.   aliases: 다른 이름들.
      maker, model: 제조사와 모델.   evidence: 이 사용법의 근거(제조사 문서 주소나 「기기가 스스로 밝힘」).
      kind "ipp":  ipp: {"uri": "ipp://<집 안 주소>:631/ipp/print"}  (ipps 는 프린터의 옛 암호 방식 때문에 안 맺어질 수 있다)  → 동작은 status, validate, print, cancel 로 정해져 있다.
      kind "http": http: {"base": "http://<집 안 주소>"},
                   actions: [{"name", "description", "method": GET|POST|PUT, "path": "/x/{인자}", "body": {...}(선택)}]
    근거는 제조사 공식 문서나 기기가 스스로 내준 정보여야 한다. 추측한 주소나 명령은 올리지 않는다.
    """
    cid = card.get("id", "")
    p = _card_path(cid)
    if card.get("kind") == "http":
        for a in card.get("actions") or []:
            if a.get("method", "GET").upper() not in ("GET", "POST", "PUT") or not str(a.get("path", "")).startswith("/"):
                raise ToolError("http 동작은 GET, POST, PUT 과 / 로 시작하는 path 만 된다.")
    clean = {k: card.get(k) for k in ("id", "name", "aliases", "maker", "model", "evidence", "kind", "ipp", "http", "actions")}
    clean["verification"] = await _verify(clean)
    clean["status"] = "pending"
    CARDS.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(clean, ensure_ascii=False, indent=2))
    return {"카드": cid, "상태": "승인 대기", "기기 확인": clean["verification"],
            "다음": f"사용자에게 확인 결과를 보여 주고, 서버 터미널에서 `uv run mcp/ha_bridge.py approve {cid}` 로 승인하게 안내한다. 승인 전에는 실행되지 않는다."}


@mcp.tool()
async def card_list() -> list[dict]:
    """사용법 카드와 각 카드의 상태, 쓸 수 있는 동작을 보여 준다."""
    out = []
    for p in sorted(CARDS.glob("[!_]*.json")):
        c = json.loads(p.read_text())
        acts = ["status", "validate", "print(source, color, copies)", "cancel(job_id)"] if c["kind"] == "ipp" else [a["name"] for a in c.get("actions") or []]
        out.append({"id": c["id"], "이름": c.get("name"), "별칭": c.get("aliases"), "종류": c["kind"],
                    "상태": "승인됨" if _approved(c) else "승인 대기", "동작": acts})
    return out


@mcp.tool()
async def card_run(card_id: str, action: str, args: dict | None = None) -> dict:
    """승인된 카드의 동작을 실행한다.

    ipp 카드: status / validate(종이 없이 확인) / print {"source": "<http(s) 주소 또는 인쇄 폴더 안 파일 이름>", "color": false, "copies": 1} / cancel {"job_id": n}
              PDF 와 이미지를 받는다. 이 프린터는 단면만 되고 컬러는 느리다.
    http 카드: 카드에 적힌 동작 이름과 path 의 {인자}.
    """
    card, args = _load_card(card_id), args or {}
    if not _approved(card):
        raise ToolError(f"카드 {card_id} 는 아직 승인되지 않았다. 사용자가 서버 터미널에서 `uv run mcp/ha_bridge.py approve {card_id}` 를 실행해야 한다.")
    if card["kind"] == "ipp":
        _private_host(urlsplit(card["ipp"]["uri"]).hostname)
        return await _ipp_run(card, action, args)
    act = next((a for a in card.get("actions") or [] if a["name"] == action), None)
    if not act:
        raise ToolError(f"이 카드에 {action} 동작이 없다.")
    _private_host(urlsplit(card["http"]["base"]).hostname)
    try:
        path = act["path"].format(**{k: re.sub(r"[^\w.\-]", "", str(v)) for k, v in args.items()})
    except KeyError as e:
        raise ToolError(f"인자 {e} 가 필요하다.")
    async with httpx.AsyncClient(timeout=20, verify=False) as c:
        r = await c.request(act.get("method", "GET").upper(), card["http"]["base"].rstrip("/") + path, json=act.get("body"))
    return {"응답": r.status_code, "내용": r.text[:1000]}


# ---------- 실행 ----------

def _cli_cards() -> None:
    for p in sorted(CARDS.glob("[!_]*.json")):
        c = json.loads(p.read_text())
        print(f"{c['id']:24} {'승인됨' if _approved(c) else '승인 대기':8} {c['kind']:5} {c.get('name')}")


def _cli_decide(cid: str, approve: bool) -> None:
    card = _load_card(cid)
    if not approve:
        card["status"], card["approved_hash"] = "rejected", None
        _card_path(cid).write_text(json.dumps(card, ensure_ascii=False, indent=2))
        return print(f"{cid}: 거절함")
    if not sys.stdin.isatty():
        sys.exit("승인은 사람이 터미널에서 직접 한다.")
    print(json.dumps({k: card.get(k) for k in ("id", "name", "maker", "model", "evidence", "kind", "ipp", "http", "actions", "verification")},
                     ensure_ascii=False, indent=2))
    if input("\n이 카드를 승인할까요? (yes 를 입력) ").strip().lower() != "yes":
        return print("승인하지 않음")
    card["status"], card["approved_hash"] = "approved", _card_hash(card)
    _card_path(cid).write_text(json.dumps(card, ensure_ascii=False, indent=2))
    print(f"{cid}: 승인함")


def run_http() -> None:
    from mcp.server.transport_security import TransportSecuritySettings

    extra = [h.strip() for h in os.environ.get("HOMEHUB_MCP_HOSTS", "").split(",") if h.strip()]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"] + [x for h in extra for x in (h, h + ":*")],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
        + [x for h in extra for x in ("https://" + h, "https://" + h + ":*")],
    )
    mcp.run("streamable-http", host="127.0.0.1", port=int(os.environ.get("HOMEHUB_MCP_PORT", "8767")), transport_security=security)


if __name__ == "__main__":
    mode = (sys.argv[1] if len(sys.argv) > 1 else "stdio").lstrip("-")
    if mode in ("http", "streamable-http"):
        run_http()
    elif mode == "stdio":
        mcp.run()
    elif mode == "cards":
        _cli_cards()
    elif mode in ("approve", "reject") and len(sys.argv) > 2:
        _cli_decide(sys.argv[2], mode == "approve")
    else:
        sys.exit("쓰는 법: ha_bridge.py [stdio|http|cards|approve <id>|reject <id>]")
