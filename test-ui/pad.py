"""안드로이드 패드: ADB 무선 디버깅으로 읽고 조작한다. 맥의 adb 명령을 부른다.

무선 디버깅은 재부팅하거나 Wi-Fi 를 다시 잡으면 포트가 바뀐다. 그래서 기기 일련번호를 기억해 두고
mDNS(_adb-tls-connect._tcp)에서 같은 일련번호의 새 포트를 찾아 다시 붙는다.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

ADB = os.environ.get("ADB") or shutil.which("adb") or "/opt/homebrew/bin/adb"
SECRETS = Path(__file__).parent / "_secrets"
SAVED = SECRETS / "pad.json"  # 마지막으로 붙은 주소와 일련번호. git 에 올리지 않는다
CONNECT, PAIRING = "_adb-tls-connect._tcp.local.", "_adb-tls-pairing._tcp.local."
PKG = re.compile(r"[A-Za-z]\w*(\.\w+)+")
ADDR = re.compile(r"\d{1,3}(\.\d{1,3}){3}:\d{2,5}")
LOST = re.compile(r"^(error: (device|closed|no devices|protocol)|adb: device|error: more than one)", re.M)
PAD_KEYS = {
    "HOME", "BACK", "APP_SWITCH", "MENU", "ENTER", "VOLUME_UP", "VOLUME_DOWN", "VOLUME_MUTE",
    "MEDIA_PLAY_PAUSE", "MEDIA_NEXT", "MEDIA_PREVIOUS", "MEDIA_STOP", "BRIGHTNESS_UP", "BRIGHTNESS_DOWN",
}
NEVER_BLOCK = ("android", "com.android.systemui", "com.android.settings", "com.android.shell")
RETRY_EVERY = 30  # 끊긴 뒤 자동으로 다시 붙어 보는 간격(초)

router = APIRouter()


async def adb(*args: str, timeout: float = 12.0) -> tuple[int, bytes, str]:
    p = await asyncio.create_subprocess_exec(
        ADB, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        await p.wait()
        return 124, b"", "error: device 응답 시간 초과"
    return p.returncode or 0, out, err.decode(errors="replace").strip()


def browse(stype: str, wait: float = 1.5) -> list[dict]:
    """mDNS 에서 ADB 서비스를 찾는다. 이름은 adb-<일련번호>-<임의 글자> 꼴이다."""
    from zeroconf import ServiceBrowser, Zeroconf

    zc, found = Zeroconf(), {}

    class Listener:
        def add_service(self, zc, t, name):
            info = zc.get_service_info(t, name, 1000)
            if info and info.parsed_addresses():
                found[name] = {"name": name.split(".")[0], "host": info.parsed_addresses()[0], "port": info.port}

        update_service = add_service

        def remove_service(self, *a):
            pass

    try:
        ServiceBrowser(zc, stype, Listener())
        time.sleep(wait)
    finally:
        zc.close()
    return list(found.values())


def sections(text: str) -> dict[str, str]:
    """`echo @@이름; 명령` 을 이어 붙인 출력을 이름별로 나눈다."""
    out, key = {}, None
    for ln in text.splitlines():
        if ln.startswith("@@"):
            key = ln[2:].strip()
            out[key] = ""
        elif key:
            out[key] += ln + "\n"
    return out


def script(parts: dict[str, str]) -> str:
    return "; ".join(f"echo @@{k}; {v}" for k, v in parts.items())


STATUS = script({
    "power": "dumpsys power | grep -E 'mWakefulness='",
    "battery": "dumpsys battery | grep -E 'level|powered'",
    "window": "dumpsys window | grep -E 'mCurrentFocus=|mFocusedApp=|mDreamingLockscreen=|isKeyguardShowing=|mShowingLockscreen='",
    "volume": "cmd media_session volume --stream 3 --get 2>&1 | tail -1",
})
APPS = script({
    "launch": "cmd package query-activities --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER",
    "third": "pm list packages -3",
    "flags": "dumpsys package packages | grep -E '^  Package \\[|^    User 0:'",
})
USAGE = ("dumpsys usagestats | sed -n '/In-memory daily stats/,/In-memory weekly stats/p' "
         "| grep -E 'package=.*totalTime'")


def clock(s: str) -> int:
    """「1:02:03」, 「02:03」 같은 시간을 초로."""
    n = 0
    for part in s.split(":"):
        n = n * 60 + int(part or 0)
    return n


class Pad:
    """패드 하나와의 ADB 연결."""

    def __init__(self) -> None:
        self.addr: str | None = None    # 지금 붙는 주소 ip:port
        self.serial: str | None = None  # 기기 일련번호(mDNS 이름에 들어 있다)
        self.info: dict = {}
        self.state = "기기 모름"  # 기기 모름, 페어링 필요, 연결 안 됨, 연결됨
        self.error: str | None = None
        self.last_try = 0.0
        self.lock = asyncio.Lock()
        if os.environ.get("PAD_HOST"):
            self.addr = os.environ["PAD_HOST"]
        elif SAVED.is_file():
            d = json.loads(SAVED.read_text())
            self.addr, self.serial, self.info = d.get("addr"), d.get("serial"), d.get("info", {})
        if self.addr or self.serial:
            self.state = "연결 안 됨"

    def save(self) -> None:
        SECRETS.mkdir(mode=0o700, exist_ok=True)
        SAVED.write_text(json.dumps({"addr": self.addr, "serial": self.serial, "info": self.info}, ensure_ascii=False))
        SAVED.chmod(0o600)

    async def try_addr(self, addr: str) -> bool:
        _, out, err = await adb("connect", addr, timeout=8)
        msg = (out.decode(errors="replace") + err).strip()
        if "connected to" not in msg:
            if "authenticate" in msg:
                self.state = "페어링 필요"
            self.error = msg
            return False
        _, out, err = await adb("-s", addr, "get-state", timeout=5)
        if out.decode().strip() != "device":
            self.error = err or out.decode().strip()
            if "unauthorized" in self.error:
                self.state = "페어링 필요"
            await adb("disconnect", addr, timeout=5)
            return False
        rc, out, _ = await adb("-s", addr, "shell", "getprop ro.product.manufacturer; getprop ro.product.model; "
                               "getprop ro.build.version.release; getprop ro.build.version.sdk; getprop ro.serialno")
        v = out.decode(errors="replace").splitlines() + [""] * 5
        if self.addr and self.addr != addr:
            await adb("disconnect", self.addr, timeout=5)  # 옛 포트의 죽은 항목을 치운다
        self.addr, self.serial = addr, v[4].strip() or self.serial
        self.info = {"manufacturer": v[0].strip(), "model": v[1].strip(), "android": v[2].strip(), "sdk": v[3].strip()}
        self.state, self.error = "연결됨", None
        self.save()
        return True

    async def connect(self, hint_host: str | None = None, hint_name: str | None = None) -> None:
        """기억한 주소로 붙어 보고, 안 되면 mDNS 에서 같은 기기의 새 포트를 찾는다."""
        async with self.lock:
            self.last_try, self.error = time.monotonic(), None
            if self.addr and await self.try_addr(self.addr):
                return
            host = hint_host or (self.addr.rsplit(":", 1)[0] if self.addr else None)
            for s in await asyncio.to_thread(browse, CONNECT):
                same = (self.serial and self.serial in s["name"]) or (hint_name and s["name"].startswith(hint_name)) \
                    or (host and s["host"] == host)
                if same and await self.try_addr(f"{s['host']}:{s['port']}"):
                    return
            if self.state != "페어링 필요":
                self.state = "연결 안 됨" if (self.addr or self.serial) else "기기 모름"

    async def sh(self, cmd: str, timeout: float = 12.0) -> str:
        if self.state != "연결됨" or not self.addr:
            raise HTTPException(409, f"패드가 {self.state} 상태다.")
        _, out, err = await adb("-s", self.addr, "shell", cmd, timeout=timeout)
        if LOST.search(err):
            self.state, self.error = "연결 안 됨", err
            raise HTTPException(409, "패드와 연결이 끊겼다. 「다시 연결」을 누른다.")
        return out.decode(errors="replace") + (("\n" + err) if err else "")

    async def describe(self) -> dict:
        if self.state == "연결 안 됨" and time.monotonic() - self.last_try > RETRY_EVERY and not self.lock.locked():
            asyncio.get_running_loop().create_task(self.connect())  # 재부팅 뒤 바뀐 포트를 알아서 다시 찾는다
        d = {"state": self.state, "error": self.error, "addr": self.addr, "serial": self.serial, "device": self.info,
             "awake": None, "locked": None, "battery": None, "charging": None, "app": None, "volume": None}
        if self.state != "연결됨":
            return d
        try:
            s = sections(await self.sh(STATUS))
        except HTTPException:
            d["state"], d["error"] = self.state, self.error
            return d
        if m := re.search(r"mWakefulness=(\w+)", s.get("power", "")):
            d["awake"] = m.group(1) == "Awake"
        if m := re.search(r"level: (\d+)", s.get("battery", "")):
            d["battery"] = int(m.group(1))
        d["charging"] = bool(re.search(r"powered: true", s.get("battery", "")))
        w = s.get("window", "")
        if m := re.search(r"mCurrentFocus=Window\{\S+ \S+ ([\w.]+)/", w) or re.search(r"mFocusedApp=.*? ([\w.]+)/", w):
            d["app"] = m.group(1)
        elif m := re.search(r"mCurrentFocus=Window\{\S+ \S+ ([^}]+)\}", w):
            d["app"] = m.group(1)
        locks = re.findall(r"(?:mDreamingLockscreen|isKeyguardShowing|mShowingLockscreen)=(true|false)", w)
        d["locked"] = ("true" in locks) if locks else None
        if m := re.search(r"volume is (\d+) in range \[(\d+)\.\.(\d+)\]", s.get("volume", "")):
            d["volume"] = {"level": int(m.group(1)), "min": int(m.group(2)), "max": int(m.group(3))}
        return d


pad = Pad()


class Pair(BaseModel):
    code: str
    addr: str | None = None  # 페어링 창에 뜬 ip:port. 비우면 mDNS 에서 찾는다


class Screen(BaseModel):
    on: bool


class Key(BaseModel):
    key: str


class Level(BaseModel):
    level: int


class Package(BaseModel):
    package: str


class Block(BaseModel):
    package: str
    blocked: bool


class Url(BaseModel):
    url: str


class Text(BaseModel):
    text: str


class Note(BaseModel):
    title: str = "TV Hub"
    text: str


def pkg(name: str) -> str:
    name = name.strip()
    if not PKG.fullmatch(name):
        raise HTTPException(400, "패키지 이름이 아니다.")
    return name


@router.get("/api/pad")
async def pad_status():
    return await pad.describe()


@router.post("/api/pad/connect")
async def pad_connect():
    await pad.connect()
    return await pad.describe()


@router.get("/api/pad/discover")
async def pad_discover():
    """지금 네트워크에 보이는 ADB 무선 디버깅 기기. 패드가 아닌 것(Google TV 스틱 등)도 섞여 있다."""
    c, p = await asyncio.gather(asyncio.to_thread(browse, CONNECT), asyncio.to_thread(browse, PAIRING))
    return {"connect": c, "pairing": p}


@router.post("/api/pad/pair")
async def pad_pair(body: Pair):
    code = body.code.strip()
    if not re.fullmatch(r"\d{6}", code):
        raise HTTPException(400, "코드는 숫자 6자리다.")
    addr = (body.addr or "").strip()
    if not addr:
        found = await asyncio.to_thread(browse, PAIRING)
        if len(found) != 1:
            raise HTTPException(404, f"페어링 중인 기기를 {len(found)}대 찾았다. 패드 화면의 IP:포트를 직접 넣는다.")
        addr = f"{found[0]['host']}:{found[0]['port']}"
    if not ADDR.fullmatch(addr):
        raise HTTPException(400, "주소는 192.0.2.10:37123 꼴이다.")
    _, out, err = await adb("pair", addr, code, timeout=20)
    msg = (out.decode(errors="replace") + err).strip()
    if "Successfully paired" not in msg:
        raise HTTPException(400, f"페어링하지 못했다: {msg}")
    guid = re.search(r"guid=(adb-[\w-]+)", msg)
    pad.addr = None  # 페어링 포트와 접속 포트는 다르다. 접속 포트는 mDNS 에서 찾는다
    await pad.connect(hint_host=addr.rsplit(":", 1)[0], hint_name=guid.group(1) if guid else None)
    return await pad.describe()


@router.post("/api/pad/screen")
async def pad_screen(body: Screen):
    """WAKEUP 과 SLEEP 은 토글이 아니라서 지금 상태와 상관없이 보내도 된다. 잠금이 걸린 패드는 끄면 잠긴다."""
    await pad.sh(f"input keyevent {'KEYCODE_WAKEUP' if body.on else 'KEYCODE_SLEEP'}")
    return {"ok": True}


@router.post("/api/pad/key")
async def pad_key(body: Key):
    if body.key not in PAD_KEYS:
        raise HTTPException(400, "보낼 수 없는 키다.")
    await pad.sh(f"input keyevent KEYCODE_{body.key}")
    return {"ok": True}


@router.post("/api/pad/volume")
async def pad_volume(body: Level):
    out = await pad.sh(f"cmd media_session volume --stream 3 --set {max(0, min(body.level, 100))} 2>&1; "
                       "cmd media_session volume --stream 3 --get 2>&1 | tail -1")
    m = re.search(r"volume is (\d+) in range \[(\d+)\.\.(\d+)\]", out)
    return {"ok": True, "level": int(m.group(1)) if m else None, "max": int(m.group(3)) if m else None}


@router.get("/api/pad/apps")
async def pad_apps():
    """홈 화면에 아이콘이 있는 앱과 따로 설치한 앱. 차단(suspended), 사용 중지(disabled) 여부를 함께 준다."""
    s = sections(await pad.sh(APPS, timeout=30))
    launch = set(re.findall(r"^\s*([\w.]+)/[\w.$]+\s*$", s.get("launch", ""), re.M))
    third = set(re.findall(r"^package:([\w.]+)", s.get("third", ""), re.M))
    flags, cur = {}, None
    for ln in s.get("flags", "").splitlines():
        if m := re.match(r"\s*Package \[([\w.]+)\]", ln):
            cur = m.group(1)
        elif cur and "User 0:" in ln:
            en = re.search(r"enabled=(\d)", ln)
            flags[cur] = {"blocked": "suspended=true" in ln, "disabled": bool(en and en.group(1) in "234"),
                          "installed": "installed=false" not in ln}
            cur = None
    names = {p for p in launch | third if flags.get(p, {}).get("installed", True)}
    names |= {p for p, f in flags.items() if f["blocked"]}
    return sorted(({"package": p, "launcher": p in launch, "user": p in third,
                    "blocked": flags.get(p, {}).get("blocked", False),
                    "disabled": flags.get(p, {}).get("disabled", False)} for p in names),
                  key=lambda a: (not a["user"], a["package"]))


@router.post("/api/pad/app/start")
async def pad_app_start(body: Package):
    out = await pad.sh(f"monkey -p {pkg(body.package)} -c android.intent.category.LAUNCHER 1 2>&1")
    if "No activities found" in out or "Error" in out:
        raise HTTPException(400, f"앱을 열지 못했다: {out.strip().splitlines()[-1]}")
    return {"ok": True}


@router.post("/api/pad/app/stop")
async def pad_app_stop(body: Package):
    await pad.sh(f"am force-stop {pkg(body.package)}")
    return {"ok": True}


@router.post("/api/pad/app/block")
async def pad_app_block(body: Block):
    """앱을 정지(suspend)시킨다. 아이콘은 남지만 회색이 되고 눌러도 열리지 않는다. 데이터는 그대로다."""
    p = pkg(body.package)
    if body.blocked and (p in NEVER_BLOCK or p.startswith("com.android.systemui")):
        raise HTTPException(400, "이 앱은 차단하지 않는다.")
    if body.blocked:
        out = await pad.sh(f"pm suspend --user 0 {p} 2>&1; am force-stop {p}")
    else:
        out = await pad.sh(f"pm unsuspend --user 0 {p} 2>&1")
    if "new suspended state" not in out:
        raise HTTPException(400, f"바꾸지 못했다: {out.strip()}")
    return {"ok": True, "blocked": body.blocked}


@router.post("/api/pad/open")
async def pad_open(body: Url):
    url = body.url.strip()
    if not re.match(r"^[a-z][a-z0-9+.-]*:", url):
        raise HTTPException(400, "https:// 같은 주소가 아니다.")
    out = await pad.sh(f"am start -a android.intent.action.VIEW -d {shlex.quote(url)} 2>&1")
    if "Error" in out:
        raise HTTPException(400, f"열지 못했다: {out.strip().splitlines()[-1]}")
    return {"ok": True}


@router.post("/api/pad/text")
async def pad_text(body: Text):
    if not body.text.isascii():
        raise HTTPException(400, "ADB 글자 입력은 영문과 숫자만 된다.")
    await pad.sh("input text " + shlex.quote(body.text.replace(" ", "%s")))
    return {"ok": True}


@router.post("/api/pad/notify")
async def pad_notify(body: Note):
    out = await pad.sh(f"cmd notification post -S bigtext -t {shlex.quote(body.title)} tvhub {shlex.quote(body.text)} 2>&1")
    if "posting" not in out.lower():
        raise HTTPException(400, f"알림을 보내지 못했다: {out.strip()}")
    return {"ok": True}


@router.get("/api/pad/usage")
async def pad_usage():
    """오늘 앱별 사용 시간(초). 안드로이드가 스스로 세는 값이다."""
    out = await pad.sh(USAGE, timeout=30)
    rows = {}
    for m in re.finditer(r'package=([\w.]+).*?totalTime(?:Used|InForeground)="?([\d:]+)"?', out):
        sec = clock(m.group(2))
        if sec:
            rows[m.group(1)] = max(sec, rows.get(m.group(1), 0))
    return sorted(({"package": p, "seconds": s} for p, s in rows.items()), key=lambda r: -r["seconds"])


@router.get("/api/pad/shot.png")
async def pad_shot():
    if pad.state != "연결됨" or not pad.addr:
        raise HTTPException(409, f"패드가 {pad.state} 상태다.")
    _, out, err = await adb("-s", pad.addr, "exec-out", "screencap", "-p", timeout=20)
    if not out.startswith(b"\x89PNG"):
        raise HTTPException(502, f"화면을 받지 못했다: {err or '빈 응답'}")
    return Response(out, media_type="image/png", headers={"cache-control": "no-store"})
