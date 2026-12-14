"""Google TV 리모컨: Android TV 리모컨 프로토콜(6466, 페어링 6467)."""
from __future__ import annotations

import os
from pathlib import Path

from androidtvremote2 import AndroidTVRemote, CannotConnect, ConnectionClosed, InvalidAuth
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from cast import casts

SECRETS = Path(__file__).parent / "_secrets"  # 페어링 인증서. git 에 올리지 않는다
TV_KEYS = {
    "DPAD_UP", "DPAD_DOWN", "DPAD_LEFT", "DPAD_RIGHT", "DPAD_CENTER", "HOME", "BACK", "SETTINGS",
    "VOLUME_UP", "VOLUME_DOWN", "VOLUME_MUTE", "MEDIA_PLAY_PAUSE", "MEDIA_NEXT", "MEDIA_PREVIOUS",
    "MEDIA_REWIND", "MEDIA_FAST_FORWARD", "MEDIA_STOP",
}

router = APIRouter()


class Tv:
    """Google TV 리모컨 연결 하나."""

    def __init__(self) -> None:
        self.remote: AndroidTVRemote | None = None
        self.host: str | None = None
        self.state = "기기 없음"  # 기기 없음, 페어링 필요, 코드 대기, 연결됨, 연결 안 됨
        self.error: str | None = None

    def find_host(self) -> str | None:
        if os.environ.get("TV_HOST"):
            return os.environ["TV_HOST"]
        for c in casts.values():
            if c.cast_info.cast_type != "audio":
                return c.cast_info.host
        return None

    def make(self) -> AndroidTVRemote | None:
        self.host = self.find_host()
        if not self.host:
            self.state = "기기 없음"
            return None
        SECRETS.mkdir(mode=0o700, exist_ok=True)
        self.remote = AndroidTVRemote(
            "TV-Hub", str(SECRETS / "atv-cert.pem"), str(SECRETS / "atv-key.pem"), self.host)
        return self.remote

    async def connect(self) -> None:
        self.error = None
        if self.remote:
            self.remote.disconnect()
        r = self.make()
        if not r:
            return
        if await r.async_generate_cert_if_missing():
            for f in SECRETS.iterdir():
                f.chmod(0o600)
        try:
            await r.async_connect()
        except InvalidAuth:
            self.state = "페어링 필요"
            return
        except (CannotConnect, ConnectionClosed, OSError) as e:
            self.state, self.error = "연결 안 됨", str(e)
            return
        r.keep_reconnecting(lambda: setattr(self, "state", "페어링 필요"))
        # TV 전원이 뽑히면 연결이 끊긴다. 다시 붙을 때까지 「연결 안 됨」으로 보인다
        r.add_is_available_updated_callback(lambda ok: setattr(self, "state", "연결됨" if ok else "연결 안 됨"))
        self.state = "연결됨"

    def ready(self) -> AndroidTVRemote:
        if self.state != "연결됨" or not self.remote:
            raise HTTPException(409, f"Google TV 가 {self.state} 상태다.")
        return self.remote

    def describe(self) -> dict:
        r = self.remote
        connected = self.state == "연결됨" and r is not None
        return {
            "state": self.state, "error": self.error, "host": self.host,
            "is_on": r.is_on if connected else None,
            "current_app": r.current_app if connected else None,
            "volume": r.volume_info if connected else None,
            "device": r.device_info if connected else None,
        }


tv = Tv()


class Code(BaseModel):
    code: str


class Key(BaseModel):
    key: str


class Link(BaseModel):
    link: str


class Text(BaseModel):
    text: str


class Power(BaseModel):
    on: bool


def tv_send(fn, *args) -> dict:
    try:
        fn(*args)
    except ConnectionClosed as e:
        tv.state, tv.error = "연결 안 됨", str(e)
        raise HTTPException(409, "Google TV 와 연결이 끊겼다. 「다시 연결」을 누른다.")
    return {"ok": True}


@router.get("/api/tv")
def tv_status():
    return tv.describe()


@router.post("/api/tv/connect")
async def tv_connect():
    await tv.connect()
    return tv.describe()


@router.post("/api/tv/pair/start")
async def tv_pair_start():
    r = tv.make()
    if not r:
        raise HTTPException(404, "Google TV 를 찾지 못했다.")
    await r.async_generate_cert_if_missing()
    for f in SECRETS.iterdir():
        f.chmod(0o600)
    try:
        await r.async_start_pairing()
    except (CannotConnect, ConnectionClosed, OSError) as e:
        raise HTTPException(502, f"페어링을 시작하지 못했다: {e}")
    tv.state = "코드 대기"
    return tv.describe()


@router.post("/api/tv/pair/finish")
async def tv_pair_finish(body: Code):
    if tv.state != "코드 대기" or not tv.remote:
        raise HTTPException(409, "먼저 「페어링 시작」을 누른다.")
    try:
        await tv.remote.async_finish_pairing(body.code.strip())
    except InvalidAuth:
        raise HTTPException(400, "코드가 맞지 않는다. 「페어링 시작」부터 다시 한다.")
    except ConnectionClosed:
        tv.state = "페어링 필요"
        raise HTTPException(409, "TV 가 페어링을 닫았다. 「페어링 시작」부터 다시 한다.")
    await tv.connect()
    return tv.describe()


@router.post("/api/tv/key")
def tv_key(body: Key):
    if body.key not in TV_KEYS:
        raise HTTPException(400, "보낼 수 없는 키다.")
    return tv_send(tv.ready().send_key_command, body.key)


@router.post("/api/tv/power")
def tv_power(body: Power):
    """리모컨 프로토콜의 전원은 토글이다. 지금 상태가 바라는 것과 다를 때만 보낸다."""
    r = tv.ready()
    if r.is_on is None:
        raise HTTPException(409, "TV 가 켜져 있는지 아직 모른다.")
    if r.is_on == body.on:
        return {"ok": True, "sent": False}
    tv_send(r.send_key_command, "POWER")
    return {"ok": True, "sent": True}


@router.post("/api/tv/app")
def tv_app(body: Link):
    link = body.link.strip()
    if not link:
        raise HTTPException(400, "앱 주소나 패키지 이름이 없다.")
    return tv_send(tv.ready().send_launch_app_command, link)


@router.post("/api/tv/text")
def tv_text(body: Text):
    return tv_send(tv.ready().send_text, body.text)


from tv_adb import router as adb_router  # noqa: E402  ADB 무선 디버깅 기능 (/api/tv/adb/...)

router.include_router(adb_router)
