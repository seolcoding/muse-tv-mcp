"""거실 화면 시청 기록: 무엇이 얼마나 켜져 있었는지 서버가 직접 적는다.

서버가 떠 있는 동안 30초마다 화면을 한 번 본다. 같은 것이 이어지면 구간을 늘리고, 바뀌면 새 구간을 연다.
기록은 날짜별 파일(test-ui/watch-<포트>/YYYY-MM-DD.json)에 남는다. 하루는 자정에 나뉜다.
서버가 꺼져 있던 시간은 기록이 없다. 화면 갈무리는 저장하지 않는다.

무엇을 아는지는 스틱의 무선 디버깅(ADB)에 따라 다르다.

| 아는 것 | ADB 켜짐 | ADB 꺼짐 |
| --- | --- | --- |
| TV 본체가 켜져 있나, 어느 입력인가, LG 내장 앱 | LG TV 가 알려 준다 | 같음 |
| 스틱에서 앞에 있는 앱 | 정확히 | 모른다(리모컨 통로는 이 스틱에서 리모컨 서비스 이름만 돌려준다) |
| 재생 중인 제목 | 앱이 알려 줄 때(유튜브는 나오고 SmartTube·넷플릭스는 안 나온다) | Cast 로 보낸 것만 |
| 실제 재생 시간 | 재생 상태로 센다 | 모른다(화면이 켜져 있던 시간만) |
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import cast
import lg as lgmod
import power as powermod
import tv as tvmod
import tv_adb

router = APIRouter()
DIR = Path(__file__).parent / f"watch-{cast.PORT}"
EVERY = 30  # 화면을 보는 간격(초)
GAP = EVERY * 3  # 이보다 오래 비면 같은 것이어도 새 구간으로 본다(서버가 꺼져 있었다)
STICK_INPUT = os.environ.get("TVHUB_STICK_INPUT", "")  # 스틱이 꽂힌 LG 입력 id. 비우면 입력 이름으로 찾는다
STICK_WORDS = ("google", "chromecast", "스틱")
IDLE_APPS = {"com.google.android.apps.tv.launcherx": "홈 화면", "com.google.android.apps.tv.dreamx": "화면 보호기",
             "com.google.android.tv.remote.service": None}
NOT_AN_APP = "com.google.android.tv.remote.service"  # 리모컨 통로가 앱 대신 돌려주는 값


def now() -> datetime:
    return datetime.now().astimezone()


def lg_view() -> dict:
    """LG TV 가 아는 것: 켜짐, 지금 입력이나 내장 앱. 이벤트 루프에서 부른다(끊겨 있으면 다시 붙기를 건다)."""
    d = lgmod.lg.describe()
    if d.get("state") != "연결됨":
        return {"known": False}
    cur = d.get("current_app_id") or ""
    label = d.get("input_label")
    is_input = d.get("input") is not None
    is_stick = is_input and (cur == STICK_INPUT if STICK_INPUT else any(w in (label or "").lower() for w in STICK_WORDS))
    return {"known": True, "on": bool(d.get("is_on")), "app": cur, "name": d.get("current_app"),
            "is_input": is_input, "is_stick": is_stick}


def cast_title() -> dict | None:
    """화면 달린 Cast 기기에 지금 보낸 것이 있으면 그 제목."""
    for dev, c in cast.casts.items():
        d = cast.describe(dev, c)
        if d["type"] != "audio" and d.get("title"):
            return {"app": d.get("app"), "title": d["title"], "state": d.get("player")}
    return None


def stick_by_adb() -> dict:
    n = tv_adb.adb_now()
    app = n["app"]
    mine = next((s for s in n["playing"] if s["package"] == app), None)
    return {"app": app, "name": n["name"] or IDLE_APPS.get(app or "") or app,
            "title": mine and mine["title"], "state": mine and mine["state"]}


def stick_by_remote() -> dict:
    r = tvmod.tv.remote
    connected = tvmod.tv.state == "연결됨" and r is not None
    app = (r.current_app or None) if connected and r else None
    if app == NOT_AN_APP:
        app = None
    out = {"app": app, "name": tv_adb.APP_NAMES.get(app or "") or IDLE_APPS.get(app or "") or app,
           "title": None, "state": None, "asleep": bool(connected and r and r.is_on is False)}
    if c := cast_title():
        out.update(title=c["title"], state=c["state"], name=out["name"] or c["app"])
    return out


async def snapshot(use_adb: bool = True) -> dict:
    """지금 거실 화면에 무엇이 있는지. use_adb 가 False 면 ADB 가 붙어 있어도 쓰지 않는다(꺼졌을 때의 답을 미리 본다)."""
    out: dict = {"t": now().isoformat(timespec="seconds"), "screen": "모름", "source": None, "app": None,
                 "name": None, "title": None, "state": None, "adb": False, "unknown": []}
    lg = lg_view()
    if lg["known"]:
        out["screen"] = "켜짐" if lg["on"] else "꺼짐"
    else:
        out["screen"] = "켜짐" if await asyncio.to_thread(powermod.lg_reachable) else "꺼짐"
        out["unknown"].append("TV 입력(LG TV 에 붙지 못했다)")
    if out["screen"] == "꺼짐":
        return out
    if lg["known"] and not lg["is_stick"]:
        out.update(source="input" if lg["is_input"] else "lg", app=lg["app"], name=lg["name"])
        out["unknown"].append("제목(스틱이 아닌 입력이나 LG 내장 앱은 화면 갈무리로만 알 수 있다)")
        return out
    out["source"] = "stick"
    out["adb"] = use_adb and await asyncio.to_thread(powermod.adb_ok)
    if out["adb"]:
        try:
            out.update(await asyncio.to_thread(stick_by_adb))
        except Exception:  # 확인한 뒤 읽는 사이에 끊겼다. 리모컨 쪽 답으로 대신한다
            out["adb"] = False
    if out["adb"]:
        if not out["title"] and out["app"] not in IDLE_APPS:
            out["unknown"].append("제목(이 앱은 제목을 알려 주지 않는다)")
    else:
        why = ("ADB 를 쓰지 않고 본 것이다" if not use_adb else "서버에서 디버그 모드를 쓰지 않게 해 두었다" if not tv_adb.adb.use
               else "무선 디버깅이 꺼져 있다")
        s = stick_by_remote()
        asleep = s.pop("asleep")
        out.update(s)
        if asleep:
            out.update(name="스틱 대기", app=None)
        if not out["app"] and not out["title"]:
            out["name"] = out["name"] or "Google TV 스틱"
            out["unknown"] += [f"앱({why})", "제목"]
        elif not out["title"]:
            out["unknown"].append(f"제목({why})")
    return out


# ---------------------------------------------------------------- 기록

class Log:
    """하루치 기록. segments 는 이어진 구간, opened 는 서버가 튼 것."""

    def __init__(self) -> None:
        self.day = ""
        self.data: dict = {"segments": [], "opened": []}

    def path(self, day: str) -> Path:
        return DIR / f"{day}.json"

    def read(self, day: str) -> dict:
        try:
            return json.loads(self.path(day).read_text())
        except (OSError, ValueError):
            return {"segments": [], "opened": []}

    def today(self) -> dict:
        day = now().date().isoformat()
        if day != self.day:
            self.day, self.data = day, self.read(day)
        return self.data

    def save(self) -> None:
        DIR.mkdir(exist_ok=True)
        tmp = self.path(self.day).with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1))
        tmp.replace(self.path(self.day))

    def add(self, s: dict) -> None:
        """본 것 하나를 기록에 더한다. 화면이 꺼져 있으면 아무것도 적지 않는다."""
        if s["screen"] != "켜짐":
            return
        data, t = self.today(), datetime.fromisoformat(s["t"])
        key = [s["source"], s["app"], s["title"]]
        last = data["segments"][-1] if data["segments"] else None
        if last and last["key"] == key and (t - datetime.fromisoformat(last["end"])).total_seconds() <= GAP:
            step = (t - datetime.fromisoformat(last["end"])).total_seconds()
            last["end"] = s["t"]
            if s["state"] == "PLAYING":
                last["played"] += int(step)
        else:
            data["segments"].append({"start": s["t"], "end": s["t"], "key": key, "source": s["source"], "app": s["app"],
                                     "name": s["name"], "title": s["title"], "adb": s["adb"], "played": 0})
        self.save()

    def opened(self, item: dict) -> None:
        self.today()["opened"].append({"t": now().isoformat(timespec="seconds"), **item})
        self.save()


log = Log()


async def loop() -> None:
    while True:
        try:
            log.add(await snapshot())
        except Exception as e:  # 기기 하나가 말썽이어도 기록은 이어 간다
            print(f"watch: {e!r}")
        await asyncio.sleep(EVERY)


def seconds(seg: dict) -> int:
    return int((datetime.fromisoformat(seg["end"]) - datetime.fromisoformat(seg["start"])).total_seconds())


def summary(day: str) -> dict:
    data = log.today() if day == now().date().isoformat() else log.read(day)
    segs = data["segments"]
    apps: dict[str, dict] = {}
    titles: dict[tuple, dict] = {}
    for g in segs:
        if g["app"] in IDLE_APPS or g["name"] == "스틱 대기":
            continue
        name = g["name"] or g["app"] or "모름"
        a = apps.setdefault(name, {"name": name, "source": g["source"], "seconds": 0, "played": 0, "adb_seconds": 0})
        a["seconds"] += seconds(g)
        a["played"] += g["played"]
        a["adb_seconds"] += seconds(g) if g["adb"] else 0
        if g["title"]:
            t = titles.setdefault((name, g["title"]), {"title": g["title"], "app": name, "seconds": 0, "first": g["start"][11:16]})
            t["seconds"] += seconds(g)
    return {
        "day": day,
        "recorded": {"first": segs[0]["start"], "last": segs[-1]["end"]} if segs else None,
        "screen_seconds": sum(seconds(g) for g in segs),
        "apps": sorted(apps.values(), key=lambda a: -a["seconds"]),
        "titles": sorted(titles.values(), key=lambda t: t["first"]),
        "opened": data["opened"],
        "segments": [{k: g[k] for k in ("start", "end", "source", "name", "title", "adb", "played")} for g in segs],
    }


@router.get("/api/watch/now")
async def watch_now(adb: bool = True):
    s = await snapshot(use_adb=adb)
    opened = log.today()["opened"]
    return {**s, "last_opened": opened[-1] if opened else None}


@router.get("/api/watch/log")
def watch_log(day: str = ""):
    day = day or now().date().isoformat()
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "day 는 YYYY-MM-DD 로 쓴다.")
    return summary(day)


class Opened(BaseModel):
    title: str | None = None
    url: str | None = None
    channel: str | None = None
    app: str | None = None


@router.post("/api/watch/opened")
def watch_opened(body: Opened):
    """서버가 TV 에 튼 것을 적어 둔다. 앱이 제목을 알려 주지 않을 때의 단서가 된다."""
    log.opened(body.model_dump(exclude_none=True))
    return {"ok": True}
