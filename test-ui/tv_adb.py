"""Google TV 의 ADB 무선 디버깅: 앱 목록, 실행, 종료, 설치, 지금 화면, 사용 시간.

리모컨 프로토콜(tv.py)로 안 되는 것을 맡는다. 맥의 adb 를 불러 쓰고, 항상 `-s <스틱>` 으로 스틱만 지정한다.
접속 포트는 TV 가 켤 때마다 바꾸므로 mDNS `_adb-tls-connect._tcp` 로 찾는다.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from zeroconf import ServiceBrowser, Zeroconf

ADB = shutil.which("adb") or "/opt/homebrew/bin/adb"
CONNECT_TYPE = "_adb-tls-connect._tcp.local."
PKG = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+$")

router = APIRouter()


def find_port(host: str, wait: float = 2.0) -> int | None:
    """mDNS 에서 host 의 무선 디버깅 접속 포트를 찾는다."""
    names: list[str] = []

    class Seen:
        def add_service(self, zc, type_, name):
            names.append(name)

        update_service = remove_service = lambda *a: None

    zc = Zeroconf()
    try:
        ServiceBrowser(zc, CONNECT_TYPE, Seen())
        end = time.time() + wait
        while time.time() < end:
            for name in list(names):
                info = zc.get_service_info(CONNECT_TYPE, name, timeout=1000)
                if info and host in info.parsed_addresses():
                    return info.port
            time.sleep(0.2)
    finally:
        zc.close()
    return None


USE_FILE = Path(__file__).parent / f"adb_use-{os.environ.get('PORT', '8765')}.json"  # {"use": bool}. 없으면 쓴다. 서버(포트)마다 따로
ADB_UNUSED = "서버 설정에서 ADB 를 쓰지 않게 해 두었다. 다시 쓰려면 POST /api/tv/adb/use {\"use\": true}."


def load_use() -> bool:
    try:
        return bool(json.loads(USE_FILE.read_text())["use"])
    except (OSError, ValueError, KeyError):
        return True


class Adb:
    """스틱 하나와의 ADB 연결."""

    def __init__(self) -> None:
        self.serial: str | None = None  # "192.0.2.11:40617"
        self.error: str | None = None
        self.use = load_use()  # False 면 무선 디버깅이 켜져 있어도 쓰지 않는다(리모컨·Cast 만으로 동작)

    def set_use(self, use: bool) -> None:
        self.use = use
        USE_FILE.write_text(json.dumps({"use": use}))

    def raw(self, *args: str, timeout: float = 15) -> subprocess.CompletedProcess:
        return subprocess.run([ADB, *args], capture_output=True, timeout=timeout)

    def alive(self) -> bool:
        if not self.serial:
            return False
        try:
            r = self.raw("-s", self.serial, "get-state", timeout=5)
        except subprocess.TimeoutExpired:
            return False
        return r.stdout.strip() == b"device"

    def connect(self, host: str | None) -> bool:
        self.error = None
        if not self.use:
            self.error = ADB_UNUSED
            return False
        if self.alive():
            return True
        if not host:
            self.error = "Google TV 주소를 모른다."
            return False
        port = find_port(host)
        if not port:
            self.error = "무선 디버깅이 꺼져 있다. TV 의 개발자 옵션에서 켠다."
            return False
        self.serial = f"{host}:{port}"
        out = self.raw("connect", self.serial).stdout.decode(errors="replace").strip()
        if not self.alive():
            self.error = f"연결하지 못했다: {out}. 페어링이 안 됐으면 먼저 페어링한다."
            return False
        return True

    def ready(self) -> str:
        from tv import tv  # 순환 import 를 피한다

        if not self.connect(tv.host or tv.find_host()):
            raise HTTPException(409, self.error or "ADB 가 연결되지 않았다.")
        return self.serial  # type: ignore[return-value]

    def shell(self, cmd: str, timeout: float = 15) -> str:
        r = self.raw("-s", self.ready(), "shell", cmd, timeout=timeout)
        return r.stdout.decode(errors="replace")


adb = Adb()


def pkg(name: str) -> str:
    name = name.strip()
    if not PKG.match(name):
        raise HTTPException(400, "패키지 이름이 아니다.")
    return name


class Pair(BaseModel):
    port: int
    code: str


class Package(BaseModel):
    package: str


class Apk(BaseModel):
    path: str


@router.get("/api/tv/adb")
def adb_status():
    from tv import tv

    ok = adb.connect(tv.host or tv.find_host())
    return {"connected": ok, "use": adb.use, "serial": adb.serial if ok else None, "error": adb.error}


class Use(BaseModel):
    use: bool


@router.post("/api/tv/adb/use")
def adb_use(body: Use):
    """ADB 를 쓸지 정한다. 끄면 무선 디버깅이 켜져 있어도 모든 기능이 「디버그 모드 없음」으로 동작한다. 서버를 다시 켜도 유지된다."""
    adb.set_use(body.use)
    return adb_status()


@router.post("/api/tv/adb/pair")
def adb_pair(body: Pair):
    """TV 의 「페어링 코드로 기기 페어링」 화면에 뜬 포트와 6자리 코드로 페어링한다. 한 번만 하면 된다."""
    from tv import tv

    host = tv.host or tv.find_host()
    if not host:
        raise HTTPException(404, "Google TV 를 찾지 못했다.")
    if not re.fullmatch(r"\d{6}", body.code.strip()):
        raise HTTPException(400, "코드는 숫자 6자리다.")
    r = adb.raw("pair", f"{host}:{body.port}", body.code.strip(), timeout=20)
    out = (r.stdout + r.stderr).decode(errors="replace").strip()
    if "Successfully paired" not in out:
        raise HTTPException(400, f"페어링하지 못했다: {out}")
    return adb_status()


@router.get("/api/tv/adb/screen")
def adb_screen():
    """지금 TV 화면을 PNG 로 돌려준다. 재생 중인 영상은 보호돼 검게 나올 수 있다."""
    r = adb.raw("-s", adb.ready(), "exec-out", "screencap", "-p", timeout=20)
    if not r.stdout.startswith(b"\x89PNG"):
        raise HTTPException(502, "화면을 가져오지 못했다.")
    return Response(r.stdout, media_type="image/png")


@router.post("/api/tv/adb/launch")
def adb_launch(body: Package):
    p = pkg(body.package)
    for cat in ("LEANBACK_LAUNCHER", "LAUNCHER"):
        out = adb.shell(f"monkey -p {p} -c android.intent.category.{cat} 1")
        if "Events injected: 1" in out:
            return {"ok": True}
    raise HTTPException(404, f"{p} 를 열지 못했다. 설치돼 있지 않거나 차단돼 있다.")


class Open(BaseModel):
    url: str
    package: str | None = None  # 이 앱으로 연다. 없으면 TV 가 고른다


@router.post("/api/tv/adb/open")
def adb_open(body: Open):
    """주소를 앱으로 연다. 유튜브 영상 주소를 SmartTube 로 열 때 쓴다."""
    url = body.url.strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*:[^\s'\"\\`$;|&<>]+", url):
        raise HTTPException(400, "열 수 없는 주소다.")
    target = f" -p {pkg(body.package)}" if body.package else ""
    out = adb.shell(f"am start -a android.intent.action.VIEW -d '{url}'{target}")
    if "Error" in out:
        raise HTTPException(502, f"열지 못했다: {out.strip()[-200:]}")
    return {"ok": True}


@router.post("/api/tv/adb/stop")
def adb_stop(body: Package):
    adb.shell(f"am force-stop {pkg(body.package)}")
    return {"ok": True}


@router.post("/api/tv/adb/install")
def adb_install(body: Apk):
    """이 맥에 있는 APK 파일을 TV 에 설치한다."""
    path = Path(body.path).expanduser()
    if path.suffix != ".apk" or not path.is_file():
        raise HTTPException(400, "APK 파일이 없다.")
    r = adb.raw("-s", adb.ready(), "install", "-r", str(path), timeout=300)
    out = (r.stdout + r.stderr).decode(errors="replace").strip()
    if "Success" not in out:
        raise HTTPException(502, f"설치하지 못했다: {out[-300:]}")
    return {"ok": True}


# ---------------------------------------------------------------- 앱 목록, 지금 화면, 사용 시간

LEANBACK = "cmd package query-activities --brief -a android.intent.action.MAIN -c android.intent.category.LEANBACK_LAUNCHER"
APP_NAMES = {  # 스틱에서 확인한 패키지. 화면에 보일 이름
    "com.google.android.youtube.tv": "유튜브", "com.google.android.youtube.tvkids": "유튜브 키즈",
    "com.google.android.youtube.tvmusic": "유튜브 뮤직", "com.netflix.ninja": "넷플릭스",
    "com.disney.disneyplus": "디즈니+", "com.amazon.amazonvideo.livingroom": "프라임 비디오",
    "com.coupang.mobile.play": "쿠팡플레이", "com.spotify.tv.android": "스포티파이",
    "org.courville.nova": "Nova 플레이어", "com.synology.projectkailash": "Synology Photos",
    "com.android.vending": "Play 스토어", "com.android.tv.settings": "설정", "com.google.android.videos": "Google TV",
    "com.google.android.play.games": "Play 게임", "org.smarttube.stable": "SmartTube",
}


def clock(s: str) -> int:
    """"01:02:03" 이나 "02:03" 을 초로."""
    n = 0
    for part in s.split(":"):
        n = n * 60 + int(part)
    return n


def package_states() -> dict[str, dict]:
    """패키지별 사용자 0 의 설치, 일시 중지, 사용 여부."""
    out: dict[str, dict] = {}
    name = None
    for line in adb.shell("dumpsys package packages | grep -E '^  Package \\[|^    User 0:'", timeout=30).splitlines():
        if m := re.match(r"\s*Package \[([^\]]+)\]", line):
            name = m.group(1)
        elif name and (m := re.search(r"installed=(\w+).*suspended=(\w+).*enabled=(\d)", line)):
            out[name] = {"installed": m[1] == "true", "suspended": m[2] == "true", "enabled": m[3] in "01"}
    return out


@router.get("/api/tv/adb/apps")
def adb_apps():
    """홈 화면에 뜨는 앱과 직접 설치한 앱. blocked 는 자녀 제어로 막아 둔 것."""
    states = package_states()
    third = {l[8:].strip() for l in adb.shell("pm list packages -3").splitlines() if l.startswith("package:")}
    launch = {l.strip().split("/")[0] for l in adb.shell(LEANBACK).splitlines() if "/" in l}
    apps = []
    for p in sorted(third | launch):
        s = states.get(p, {})
        if not s.get("installed", True):
            continue
        apps.append({"package": p, "name": APP_NAMES.get(p), "user_installed": p in third,
                     "launchable": p in launch, "blocked": s.get("suspended", False), "enabled": s.get("enabled", True)})
    return apps


def foreground() -> str | None:
    m = re.search(r"topResumedActivity=ActivityRecord\{\S+ \S+ ([\w.]+)/", adb.shell("dumpsys activity activities | grep topResumedActivity"))
    return m.group(1) if m else None


@router.get("/api/tv/adb/now")
def adb_now():
    """지금 앞에 있는 앱과 재생 중인 제목. 제목은 앱이 알려 줄 때만 나온다(넷플릭스는 안 알려 준다)."""
    sessions, cur = [], None
    for line in adb.shell("dumpsys media_session").splitlines():
        t = line.strip()
        if t.startswith("package="):
            cur = {"package": t[8:], "state": None, "title": None}
            sessions.append(cur)
        elif cur and (m := re.match(r"state=PlaybackState \{state=(\w+)", t)):
            cur["state"] = m.group(1)
        elif cur and t.startswith("metadata:") and "description=" in t:
            parts = [x for x in t.split("description=", 1)[1].strip().split(", ") if x and x != "null"]
            cur["title"] = " · ".join(parts) or None
    live = [s for s in sessions if s["state"] in ("PLAYING", "PAUSED", "BUFFERING") or s["title"]]
    app = foreground()
    return {"app": app, "name": APP_NAMES.get(app or ""), "playing": live}


@router.get("/api/tv/adb/usage")
def adb_usage():
    """오늘 앱별 사용 시간(초). TV 가 세는 값이라 재부팅하면 그날 기록이 다시 시작될 수 있다."""
    text = adb.shell("dumpsys usagestats", timeout=30)
    block = text.split("In-memory daily stats", 1)[-1].split("In-memory weekly stats", 1)[0]
    rng = re.search(r'timeRange="([^"]+)"', block)
    rows = []
    for m in re.finditer(r'package=(\S+) totalTimeUsed="([\d:]+)" lastTimeUsed="([^"]+)".*?appLaunchCount=(\d+)', block):
        sec = clock(m[2])
        if sec:
            rows.append({"package": m[1], "name": APP_NAMES.get(m[1]), "seconds": sec, "last_used": m[3], "launches": int(m[4])})
    rows.sort(key=lambda r: -r["seconds"])
    return {"range": rng.group(1) if rng else None, "apps": rows}


# ---------------------------------------------------------------- 자녀 제어: 앱 막기, 허용 앱만, 하루 한도

LIMITS = Path(__file__).parent / "tv_limits.json"  # {"limits": {패키지: 분}, "blocked_on": {패키지: 날짜}}
KEEP = {"com.android.vending", "com.android.tv.settings", "com.google.android.apps.tv.launcherx"}  # 막으면 TV 를 못 쓴다
BLOCK_MSG = "지금은 볼 수 없어요"


class Block(BaseModel):
    package: str
    message: str = BLOCK_MSG


class Allow(BaseModel):
    packages: list[str]


class Limit(BaseModel):
    package: str
    minutes: int | None  # None 이면 한도를 없앤다


def block(p: str, message: str = BLOCK_MSG) -> None:
    if p in KEEP:
        raise HTTPException(400, "이 앱은 막을 수 없다.")
    msg = re.sub(r"[^\w\s가-힣.!?]", "", message)[:60] or BLOCK_MSG
    adb.shell(f"am force-stop {p}")
    if "suspended state: true" not in adb.shell(f"pm suspend --user 0 --dialogMessage '{msg}' {p}"):
        raise HTTPException(502, f"{p} 를 막지 못했다.")


def unblock(p: str) -> None:
    adb.shell(f"pm unsuspend --user 0 {p}")


@router.post("/api/tv/adb/block")
def adb_block(body: Block):
    """앱을 막는다. 켜져 있으면 끄고, 열려고 하면 안내 문구가 뜬다. 앱과 데이터는 그대로다."""
    block(pkg(body.package), body.message)
    return {"ok": True}


@router.post("/api/tv/adb/unblock")
def adb_unblock(body: Package):
    unblock(pkg(body.package))
    return {"ok": True}


@router.post("/api/tv/adb/allow-only")
def adb_allow_only(body: Allow):
    """직접 설치한 앱 가운데 적어 준 것만 남기고 나머지를 막는다. 빈 목록이면 모두 푼다."""
    allow = {pkg(p) for p in body.packages}
    blocked, freed = [], []
    for app in adb_apps():
        p = app["package"]
        if not app["user_installed"] or p in KEEP:
            continue
        if allow and p not in allow:
            if not app["blocked"]:
                block(p)
            blocked.append(p)
        elif app["blocked"]:
            unblock(p)
            freed.append(p)
    return {"ok": True, "blocked": blocked, "unblocked": freed}


def load_limits() -> dict:
    import json

    if LIMITS.is_file():
        return json.loads(LIMITS.read_text())
    return {"limits": {}, "blocked_on": {}}


def save_limits(d: dict) -> None:
    import json

    LIMITS.write_text(json.dumps(d, ensure_ascii=False, indent=1))


def enforce_limits() -> dict:
    """한도를 넘긴 앱을 막고, 날이 바뀌면 푼다. 서버가 1분마다 부른다."""
    d = load_limits()
    today = time.strftime("%Y-%m-%d")
    for p, day in list(d["blocked_on"].items()):
        if day != today or p not in d["limits"]:
            unblock(p)
            del d["blocked_on"][p]
    used = {r["package"]: r["seconds"] for r in adb_usage()["apps"]}
    for p, minutes in d["limits"].items():
        if p not in d["blocked_on"] and used.get(p, 0) >= minutes * 60:
            block(p, "오늘 시청 시간이 끝났어요")
            d["blocked_on"][p] = today
    save_limits(d)
    return {"limits": d["limits"], "blocked_today": sorted(d["blocked_on"]),
            "used_minutes": {p: used.get(p, 0) // 60 for p in d["limits"]}}


@router.get("/api/tv/adb/limits")
def adb_limits():
    return enforce_limits()


@router.post("/api/tv/adb/limits")
def adb_set_limit(body: Limit):
    """앱의 하루 한도(분)를 정한다. 넘기면 그날은 막히고 다음 날 풀린다. 서버가 켜져 있고 ADB 가 붙어 있어야 지켜진다."""
    p = pkg(body.package)
    d = load_limits()
    if body.minutes is None:
        d["limits"].pop(p, None)
    else:
        if p in KEEP or body.minutes < 0:
            raise HTTPException(400, "한도를 걸 수 없다.")
        d["limits"][p] = body.minutes
    save_limits(d)
    return enforce_limits()


def limits_loop() -> None:
    while True:
        time.sleep(60)
        if not adb.use:  # 꺼 둔 동안은 한도를 지키지 않는다. mDNS 검색도 하지 않는다
            continue
        try:
            if load_limits()["limits"] or load_limits()["blocked_on"]:
                enforce_limits()
        except Exception:  # TV 가 꺼져 있으면 다음 분에 다시 본다
            pass


import threading  # noqa: E402

threading.Thread(target=limits_loop, daemon=True).start()
