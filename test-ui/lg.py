"""LG webOS TV 리모컨: aiowebostv(wss 3001 을 먼저, 안 되면 ws 3000)로 직접 붙는다."""
from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path

import aiohttp
from aiowebostv import WebOsClient
from aiowebostv.exceptions import (
    WebOsTvCommandError, WebOsTvError, WebOsTvPairError, WebOsTvServiceNotFoundError,
)
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

SECRETS = Path(__file__).parent / "_secrets"  # 클라이언트 키. git 에 올리지 않는다
KEY_FILE = SECRETS / "lg-key.json"
DEVICE_FILE = SECRETS / "lg-device.json"  # 찾은 TV 의 주소와 MAC. 집마다 다르므로 git 에 올리지 않는다
MAC_RE = re.compile(r"(?:[0-9A-Fa-f]{1,2}[:-]){5}[0-9A-Fa-f]{1,2}")
SSDP_ST = "urn:lge-com:service:webos-second-screen:1"
LG_BUTTONS = {
    "UP", "DOWN", "LEFT", "RIGHT", "ENTER", "BACK", "HOME", "MENU", "EXIT", "INFO", "MYAPPS",
    "RECENT", "INPUT_HUB", "QMENU", "GUIDE", "RED", "GREEN", "YELLOW", "BLUE",
    *"0123456789",
    "VOLUMEUP", "VOLUMEDOWN", "MUTE", "CHANNELUP", "CHANNELDOWN", "PLAY", "PAUSE", "STOP",
    "REWIND", "FASTFORWARD", "DASH", "CC", "ASTERISK", "LIST", "AD", "SAP", "PROGRAM",
    "3D_MODE", "ASPECT_RATIO",
}
SOUND_OUTPUTS = (
    "tv_speaker", "external_optical", "external_arc", "lineout", "headphone",
    "external_speaker", "tv_external_speaker", "tv_speaker_headphone", "bt_soundbar",
)
YOUTUBE_APP = "youtube.leanback.v4"
YOUTUBE_ID = re.compile(r"(?:[?&]v=|youtu\.be/|/shorts/|/embed/|/live/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])")
YOUTUBE_BARE = re.compile(r"[A-Za-z0-9_-]{11}")
# 실제로 꽂힌 기기(사용자 확인 2026-12-13). TV 의 이름표가 어긋나 있어도 이 이름과 별칭으로 찾는다
LG_INPUT_NAMES = {
    "com.webos.app.hdmi1": ("닌텐도 스위치", ["스위치", "닌텐도", "switch", "게임기"]),
    "com.webos.app.hdmi2": ("Google TV 스틱", ["스틱", "구글 TV", "구글티비", "크롬캐스트", "chromecast"]),
    "com.webos.app.hdmi3": ("Hello TV 셋톱박스", ["셋톱", "셋톱박스", "케이블", "헬로", "방송"]),
}


def input_item(v: dict) -> dict:
    """TV 가 준 입력 하나를 화면·MCP 가 쓰는 모양으로 바꾼다."""
    name, aliases = LG_INPUT_NAMES.get(v.get("appId"), (None, []))
    return {"id": v.get("appId"), "label": name or v.get("label"), "tv_label": v.get("label"),
            "aliases": aliases, "connected": v.get("connected")}


ALLOW_WAIT = 3.0  # 이 시간 안에 안 끝나면 TV 에 허용 창이 떠 있다고 본다
ENSURE_WAIT = 6.0  # 요청 때 다시 붙을 때 기다리는 시간

router = APIRouter()


def norm_mac(text: str | None) -> str | None:
    """글 안의 MAC 주소를 AA:BB:CC:DD:EE:FF 꼴로. 없으면 None."""
    m = MAC_RE.search(text or "")
    if not m:
        return None
    return ":".join(part.zfill(2) for part in re.split("[:-]", m.group(0))).upper()


def discover_lg(timeout: float = 2.5) -> str | None:
    """SSDP 로 집 네트워크의 LG webOS TV 를 찾아 주소를 돌려준다. 켜져 있어야 답한다."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
           f'MAN: "ssdp:discover"\r\nMX: 2\r\nST: {SSDP_ST}\r\n\r\n').encode()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        try:
            s.sendto(msg, ("239.255.255.250", 1900))
            _, addr = s.recvfrom(2048)
            return addr[0]
        except OSError:
            return None


def arp_mac(host: str) -> str | None:
    """이 컴퓨터의 ARP 표에서 host 의 MAC 을 읽는다(맥·리눅스·윈도우의 arp -a)."""
    try:
        out = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        if re.search(rf"(?<![\d.]){re.escape(host)}(?![\d.])", line):
            return norm_mac(line)
    return None


def wake_on_lan(mac: str, host: str | None = None) -> None:
    """매직 패킷(FF*6 + MAC*16)을 UDP 브로드캐스트로 보낸다."""
    raw = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    packet = b"\xff" * 6 + raw * 16
    targets = ["255.255.255.255"]
    if host and host.count(".") == 3:  # TV 가 있는 /24 의 브로드캐스트 주소
        targets.append(host.rsplit(".", 1)[0] + ".255")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for target in targets:
            for port in (9, 7):
                s.sendto(packet, (target, port))


class Lg:
    """LG TV 연결 하나. 끊기면 다음 요청 때 다시 붙는다."""

    def __init__(self) -> None:
        saved = self.load_device()
        # 주소: 환경 변수 → 전에 찾아 둔 것 → 연결할 때 SSDP 로 찾는다
        self.host: str | None = os.environ.get("LG_HOST") or saved.get("host")
        self.mac: str | None = norm_mac(os.environ.get("LG_MAC")) or saved.get("mac")
        self.client: WebOsClient | None = None
        self.task: asyncio.Task | None = None
        self.started = 0.0
        self.last_try = 0.0
        self.error: str | None = None
        self.denied = False  # 허용 창을 안 눌러 막혔다

    # 찾은 기기(주소, MAC)
    @staticmethod
    def load_device() -> dict:
        try:
            return json.loads(DEVICE_FILE.read_text())
        except (OSError, ValueError):
            return {}

    def save_device(self) -> None:
        SECRETS.mkdir(mode=0o700, exist_ok=True)
        DEVICE_FILE.write_text(json.dumps({"host": self.host, "mac": self.mac}))
        DEVICE_FILE.chmod(0o600)

    def learn_mac(self, client: WebOsClient) -> None:
        """붙은 TV 의 MAC 을 알아 둔다. 꺼진 TV 를 Wake-on-LAN 으로 깨울 때 쓴다."""
        mac = norm_mac(str((client.tv_info.software or {}).get("device_id") or "")) \
            or (arp_mac(self.host) if self.host else None)
        if mac and (mac != self.mac or self.load_device().get("host") != self.host):
            self.mac = mac
        if self.host and self.load_device() != {"host": self.host, "mac": self.mac}:
            self.save_device()

    # 키 파일
    def load_key(self) -> str | None:
        if not self.host:
            return None
        try:
            return json.loads(KEY_FILE.read_text()).get(self.host)
        except (OSError, ValueError):
            return None

    def save_key(self, key: str) -> None:
        SECRETS.mkdir(mode=0o700, exist_ok=True)
        data = {}
        try:
            data = json.loads(KEY_FILE.read_text())
        except (OSError, ValueError):
            pass
        data[self.host] = key
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        KEY_FILE.chmod(0o600)

    # 연결
    @property
    def connected(self) -> bool:
        return bool(self.client and self.client.is_connected())

    @property
    def pending(self) -> bool:
        return bool(self.task and not self.task.done())

    @property
    def state(self) -> str:
        if self.connected:
            return "연결됨"
        if self.pending:
            waiting = time.monotonic() - self.started > ALLOW_WAIT and not self.load_key()
            return "허용 필요" if waiting else "연결 중"
        return "허용 필요" if self.denied else "연결 안 됨"

    def start(self) -> None:
        """연결을 백그라운드에서 시작한다. 이미 하는 중이면 그대로 둔다."""
        if self.connected or self.pending:
            return
        self.last_try = time.monotonic()
        self.started = self.last_try
        self.error, self.denied = None, False
        self.client = None
        self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        if not self.host:
            self.host = await asyncio.to_thread(discover_lg)
            if not self.host:
                self.error = "집 네트워크에서 LG TV 를 찾지 못했다. TV 를 켜고 다시 해 본다(주소를 알면 LG_HOST 로 준다)"
                return
        client = self.client = WebOsClient(self.host, client_key=self.load_key())
        try:
            await client.connect()
        except WebOsTvPairError as e:
            self.denied = True
            self.error = f"TV 에서 허용을 눌러야 한다 ({e})"
            return
        except (WebOsTvError, OSError, asyncio.TimeoutError) as e:
            self.error = str(e) or type(e).__name__
            return
        if client.client_key and client.client_key != self.load_key():
            self.save_key(client.client_key)
        await asyncio.to_thread(self.learn_mac, client)

    async def connect(self, wait: float = ENSURE_WAIT) -> None:
        self.start()
        if self.task:
            await asyncio.wait({self.task}, timeout=wait)

    async def close(self) -> None:
        if self.client:
            try:
                await self.client.disconnect()
            except Exception:
                pass

    async def ready(self) -> WebOsClient:
        if not self.connected:
            if self.denied:  # 사용자가 눌러서 다시 시도하는 것이니 다시 붙는다
                self.denied = False
            await self.connect()
        if not self.connected or not self.client:
            raise HTTPException(409, f"LG TV 가 {self.state} 상태다. " + (self.error or ""))
        return self.client

    def refresh_in_background(self) -> None:
        """상태를 읽을 때 끊겨 있으면 10초에 한 번 다시 붙어 본다(허용 거부 뒤에는 안 한다)."""
        if not self.connected and not self.pending and not self.denied \
                and (self.load_key() or not self.host) and time.monotonic() - self.last_try > 10:
            self.start()

    def describe(self) -> dict:
        self.refresh_in_background()
        out: dict = {"state": self.state, "error": self.error, "host": self.host,
                     "mac": self.mac, "has_key": bool(self.load_key())}
        c = self.client
        if not (self.connected and c):
            return out
        t, info = c.tv_state, c.tv_info
        sw, sysi = info.software, info.system
        status = t.volume_status or {}
        volume = t.volume if t.volume is not None else status.get("volume")
        cur = t.current_app_id
        inputs = [input_item(v) for v in t.inputs.values()]
        in_label = next((i["label"] for i in inputs if i["id"] == cur), None)
        out.update({
            "model": sysi.get("modelName") or sw.get("model_name"),
            "webos": sw.get("product_name") and f"{sw.get('product_name')} (OS {sw.get('os_version') or info.hello.get('deviceOSVersion') or '?'})",
            "webos_version": sw.get("os_version") or info.hello.get("deviceOSVersion"),
            "firmware": sw.get("major_ver") and f"{sw.get('major_ver')}.{sw.get('minor_ver')}",
            "is_on": t.is_on,
            "power_state": (t.power_state or {}).get("state"),
            "current_app_id": cur,
            "current_app": in_label or (t.apps.get(cur) or {}).get("title") or cur,
            "volume": volume,
            "volume_max": status.get("maxVolume") or 100,
            "muted": t.muted if t.muted is not None else status.get("muteStatus"),
            "sound_output": t.sound_output,
            "sound_outputs": list(SOUND_OUTPUTS),
            "input": cur if any(i["id"] == cur for i in inputs) else None,
            "input_label": in_label,
            "app_count": len(t.apps),
            "inputs": inputs,
        })
        return out


lg = Lg()


class Level(BaseModel):
    level: int


class Step(BaseModel):
    dir: str  # up, down


class Mute(BaseModel):
    muted: bool


class Button(BaseModel):
    button: str


class App(BaseModel):
    app_id: str
    params: dict | None = None


class CloseApp(BaseModel):
    app_id: str


class SoundOutput(BaseModel):
    output: str


class Screen(BaseModel):
    on: bool


class Text(BaseModel):
    text: str = ""
    enter: bool = False
    clear: bool = False


class Youtube(BaseModel):
    video: str


class Buttons(BaseModel):
    buttons: list[str]
    delay: float = 0.25


class InputId(BaseModel):
    input_id: str


class Toast(BaseModel):
    message: str


class Media(BaseModel):
    action: str  # play, pause, stop


class Power(BaseModel):
    on: bool


async def run(coro):
    """TV 명령을 보내고 라이브러리 오류를 HTTP 오류로 바꾼다."""
    try:
        return await coro
    except WebOsTvCommandError as e:
        raise HTTPException(502, f"TV 가 명령을 거부했다: {e}")
    except (WebOsTvError, OSError, asyncio.TimeoutError) as e:
        raise HTTPException(409, f"LG TV 와 연결이 끊겼다. 「다시 연결」을 누른다. ({e})")


@router.get("/api/lg")
async def lg_status():  # async 여야 한다. 스레드에서 돌면 재연결할 이벤트 루프가 없어 500 이 난다
    return lg.describe()


@router.post("/api/lg/connect")
async def lg_connect():
    lg.denied = False
    await lg.connect(wait=ALLOW_WAIT + 1)  # 허용 창이 뜨면 기다리지 않고 돌려준다. 눌리면 이어서 연결된다
    return lg.describe()


@router.post("/api/lg/volume")
async def lg_volume(body: Level):
    c = await lg.ready()
    await run(c.set_volume(max(0, min(100, body.level))))
    return {"ok": True}


@router.post("/api/lg/volume_step")
async def lg_volume_step(body: Step):
    if body.dir not in ("up", "down"):
        raise HTTPException(400, "up 또는 down 이다.")
    c = await lg.ready()
    await run(c.volume_up() if body.dir == "up" else c.volume_down())
    return {"ok": True}


@router.post("/api/lg/mute")
async def lg_mute(body: Mute):
    c = await lg.ready()
    await run(c.set_mute(body.muted))
    return {"ok": True}


@router.post("/api/lg/button")
async def lg_button(body: Button):
    if body.button not in LG_BUTTONS:
        raise HTTPException(400, "보낼 수 없는 키다.")
    c = await lg.ready()
    await run(c.button(body.button))
    return {"ok": True}


@router.get("/api/lg/apps")
async def lg_apps():
    c = await lg.ready()
    apps = c.tv_state.apps or await run(c.get_apps()) or {}
    items = apps.values() if isinstance(apps, dict) else apps
    return sorted(({"id": a["id"], "title": a.get("title") or a["id"]} for a in items),
                  key=lambda a: a["title"].lower())


@router.post("/api/lg/app")
async def lg_app(body: App):
    c = await lg.ready()
    if body.app_id not in c.tv_state.apps:
        raise HTTPException(400, "설치된 앱이 아니다.")
    if body.params:
        await run(c.launch_app_with_params(body.app_id, body.params))
    else:
        await run(c.launch_app(body.app_id))
    return {"ok": True}


@router.post("/api/lg/close_app")
async def lg_close_app(body: CloseApp):
    c = await lg.ready()
    if body.app_id not in c.tv_state.apps:
        raise HTTPException(400, "설치된 앱이 아니다.")
    await run(c.close_app(body.app_id))
    return {"ok": True}


def youtube_id(video: str) -> str | None:
    """유튜브 주소(watch?v=, youtu.be/, shorts/)나 11자 id 에서 영상 id 를 뽑는다."""
    v = video.strip()
    if m := YOUTUBE_ID.search(v):
        return m.group(1)
    return v if YOUTUBE_BARE.fullmatch(v) else None


@router.post("/api/lg/youtube")
async def lg_youtube(body: Youtube):
    vid = youtube_id(body.video)
    if not vid:
        raise HTTPException(400, "유튜브 영상 주소나 11자 id 가 아니다.")
    c = await lg.ready()
    await run(c.launch_app_with_params(YOUTUBE_APP, {"contentTarget": f"https://www.youtube.com/tv?v={vid}"}))
    return {"ok": True, "video_id": vid}


@router.get("/api/lg/inputs")
async def lg_inputs():
    c = await lg.ready()
    items = await run(c.get_inputs()) or []
    return [input_item(i) for i in items]


@router.post("/api/lg/input")
async def lg_input(body: InputId):
    c = await lg.ready()
    if body.input_id not in c.tv_state.inputs:
        raise HTTPException(400, "없는 입력이다.")
    # tv/switchInput 은 앱 id 가 아니라 입력 id(HDMI_3)를 받는다. 앱 id 를 주면 'no such input' 이 난다
    for _ in range(3):  # 바로 앞 전환이 끝나기 전에 보내면 TV 가 성공이라 답하고도 안 바꾼다. 바뀐 것을 보고 끝낸다
        await run(c.set_input(c.tv_state.inputs[body.input_id]["id"]))
        for _ in range(8):
            await asyncio.sleep(0.5)
            if c.tv_state.current_app_id == body.input_id:
                return {"ok": True}
    raise HTTPException(502, "TV 가 입력을 바꾸지 않았다.")


@router.post("/api/lg/toast")
async def lg_toast(body: Toast):
    text = body.message.strip()
    if not text:
        raise HTTPException(400, "보낼 메시지가 없다.")
    c = await lg.ready()
    await run(c.send_message(text))
    return {"ok": True}


@router.post("/api/lg/media")
async def lg_media(body: Media):
    c = await lg.ready()
    fn = {"play": c.play, "pause": c.pause, "stop": c.stop,
          "rewind": c.rewind, "fast_forward": c.fast_forward}.get(body.action)
    if not fn:
        raise HTTPException(400, "play, pause, stop, rewind, fast_forward 중 하나다.")
    await run(fn())
    return {"ok": True}


@router.post("/api/lg/buttons")
async def lg_buttons(body: Buttons):
    if not body.buttons:
        raise HTTPException(400, "보낼 키가 없다.")
    if len(body.buttons) > 40:
        raise HTTPException(400, "한 번에 40개까지만 보낼 수 있다.")
    bad = [b for b in body.buttons if b not in LG_BUTTONS]
    if bad:
        raise HTTPException(400, f"보낼 수 없는 키다: {', '.join(bad)}")
    delay = max(0.0, min(5.0, body.delay))
    c = await lg.ready()
    for i, b in enumerate(body.buttons):
        await run(c.button(b))
        if i < len(body.buttons) - 1:
            await asyncio.sleep(delay)
    return {"ok": True, "sent": len(body.buttons)}


@router.get("/api/lg/screenshot")
async def lg_screenshot():
    """TV 화면을 갈무리해 JPEG 로 돌려준다(HDMI 외부 입력도 찍힌다)."""
    c = await lg.ready()
    res = await run(c.request("tv/executeOneShot", {}))
    uri = (res or {}).get("imageUri") or ""
    if not re.match(rf"^https?://{re.escape(lg.host)}(:\d+)?/", uri):
        raise HTTPException(502, "TV 가 돌려준 갈무리 주소가 이 TV 의 것이 아니다.")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
            async with http.get(uri, ssl=False) as r:
                if r.status != 200:
                    raise HTTPException(502, f"갈무리 이미지를 받지 못했다 ({r.status}).")
                data = await r.read()
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
        raise HTTPException(502, f"갈무리 이미지를 받지 못했다 ({e!r}).")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/api/lg/sound_output")
async def lg_sound_output(body: SoundOutput):
    if body.output not in SOUND_OUTPUTS:
        raise HTTPException(400, f"소리 출력은 {', '.join(SOUND_OUTPUTS)} 중 하나다.")
    c = await lg.ready()
    await run(c.change_sound_output(body.output))
    return {"ok": True}


@router.post("/api/lg/screen")
async def lg_screen(body: Screen):
    """화면만 끄고 켠다(소리는 그대로). 새 서비스가 없는 펌웨어면 옛 서비스로 다시 보낸다."""
    c = await lg.ready()
    verb = "turnOnScreen" if body.on else "turnOffScreen"

    async def send() -> str:
        try:
            await c.request(f"com.webos.service.tvpower/power/{verb}", {"standbyMode": "active"})
            return "tvpower"
        except WebOsTvServiceNotFoundError:
            await c.request(f"com.webos.service.tv.power/{verb}")
            return "legacy"

    return {"ok": True, "via": await run(send())}


@router.post("/api/lg/text")
async def lg_text(body: Text):
    if not body.text and not (body.enter or body.clear):
        raise HTTPException(400, "넣을 글자가 없다.")
    c = await lg.ready()
    if body.clear:
        await run(c.request("com.webos.service.ime/deleteCharacters", {"count": 100}))
    if body.text:
        await run(c.request("com.webos.service.ime/insertText", {"text": body.text, "replace": 0}))
    if body.enter:
        await run(c.request("com.webos.service.ime/sendEnterKey"))
    return {"ok": True}


@router.post("/api/lg/power")
async def lg_power(body: Power):
    if body.on:  # 꺼진 TV 에는 연결할 수 없으니 매직 패킷을 직접 보낸다
        if not lg.mac:
            raise HTTPException(409, "TV 의 MAC 주소를 아직 모른다. TV 가 켜져 있을 때 한 번 연결되면 알아 둔다.")
        await asyncio.to_thread(wake_on_lan, lg.mac, lg.host)
        return {"ok": True, "sent": "wake-on-lan"}
    c = await lg.ready()
    await run(c.power_off())
    return {"ok": True, "sent": "power-off"}
