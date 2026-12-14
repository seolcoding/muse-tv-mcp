"""Cast(8009) 쪽: 기기 찾기, 상태, 볼륨, 재생, 말하기, 로컬 설정 API(8443) 읽기.

스피커와 Google TV 스틱이 같은 길을 쓴다. 기기는 /api/devices 의 id 로 고른다.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import socket
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pychromecast
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

PORT = int(os.environ.get("PORT", "8765"))
MEDIA = Path(tempfile.gettempdir()) / "tvhub-speaker-ui"
MEDIA.mkdir(exist_ok=True)

INFO_PATHS = {  # 8443 에서 읽기만 하는 것
    "기기": "eureka_info?params=name,build_info,device_info,net,version",
    "알람·타이머": "assistant/alarms",
    "블루투스": "bluetooth/status",
    "페어링된 기기": "bluetooth/get_bonded",
    "야간 모드": "eureka_info?params=night_mode_params",
    "스피커 그룹": "eureka_info?params=multizone",
}

import webplay  # noqa: E402  주소 형식 판별, 웹 페이지에서 스트림 찾기
router = APIRouter()
casts: dict[str, pychromecast.Chromecast] = {}
browser = None
lock = threading.Lock()


def discover() -> None:
    global browser
    with lock:
        if browser:
            browser.stop_discovery()
        found, browser = pychromecast.get_chromecasts(timeout=6)
        casts.clear()
        for c in found:
            c.wait(timeout=8)
            casts[str(c.uuid)] = c
    load_jobs()


def cast(dev: str) -> pychromecast.Chromecast:
    if dev not in casts:
        raise HTTPException(404, "기기를 찾지 못했다. 「다시 찾기」를 누른다.")
    return casts[dev]


def my_ip(toward: str) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((toward, 9))
        return s.getsockname()[0]
    finally:
        s.close()


def describe(dev: str, c: pychromecast.Chromecast) -> dict:
    st, ms = c.status, c.media_controller.status
    duration = ms.duration if ms.duration and ms.duration > 0 else None  # HLS 실시간은 길이를 -1 로 알려 준다
    return {
        "id": dev,
        "name": c.cast_info.friendly_name,
        "model": c.cast_info.model_name,
        "type": c.cast_info.cast_type,
        "ip": c.cast_info.host,
        "connected": c.socket_client.is_connected,
        "volume": round(st.volume_level, 2) if st else None,
        "muted": st.volume_muted if st else None,
        "standby": st.is_stand_by if st else None,
        "app": st.display_name if st else None,
        "app_id": st.app_id if st else None,
        "player": ms.player_state,
        "title": ms.title,
        "artist": ms.artist,
        "content_id": ms.content_id,
        "position": ms.adjusted_current_time,
        "duration": duration,
        "thumbnail": next((i.url for i in (ms.images or []) if i.url), None),
        "stream_type": ms.stream_type,
        "can_seek": bool(ms.supports_seek) and bool(duration),
        "queue": upcoming(dev, ms.content_id),
        "pending": pending.get(dev),  # 기다리지 않고 보낸 유튜브 재생이 준비 중이거나 실패했을 때
    }


@router.get("/api/devices")
def devices():
    return [describe(d, c) for d, c in casts.items()]


@router.post("/api/rescan")
def rescan():
    discover()
    return devices()


class Volume(BaseModel):
    level: float


class Mute(BaseModel):
    muted: bool


class PlayUrl(BaseModel):
    url: str
    title: str | None = None
    content_type: str | None = None
    enqueue: bool = False  # True 면 지금 것을 끊지 않고 대기열 끝에 붙인다
    wait: bool = True  # False 면 유튜브 소리 주소를 찾는 동안 기다리지 않고 바로 돌아온다. 결과는 기기 상태의 pending 에 남는다


class Media(BaseModel):
    action: str


class Seek(BaseModel):
    position: float
    paused: bool = False  # 일시정지 중에 탐색하면 정지 상태를 유지한다


class Say(BaseModel):
    text: str
    voice: str | None = None
    at: str | None = None  # "HH:MM". 이미 지난 시각이면 내일
    delay: float | None = None  # 지금부터 몇 초 뒤
    resume: bool = True  # 듣던 것이 있으면 말한 뒤 다시 튼다
    rate: float = 1.2  # 읽는 속도(1 이 보통). 기기의 재생 속도로 맞춘다


class Schedule(BaseModel):
    action: str  # say(말하기), play(방송국·즐겨찾기 이름이나 주소 재생), stop(끄기), volume(볼륨)
    at: str | None = None  # "HH:MM"
    delay: float | None = None  # 초
    daily: bool = False  # 매일 그 시각에 되풀이
    text: str | None = None
    voice: str | None = None
    name: str | None = None
    level: float | None = None  # 0~1


class Favorite(BaseModel):
    name: str
    url: str | None = None
    note: str | None = None  # 기억해 둘 말(누가 좋아하는지, 언제 듣는지). 이름처럼 검색된다


class PlayName(BaseModel):
    name: str
    enqueue: bool = False


@router.post("/api/{dev}/volume")
def set_volume(dev: str, body: Volume):
    cast(dev).set_volume(max(0.0, min(1.0, body.level)), timeout=5)
    return {"ok": True}


@router.post("/api/{dev}/mute")
def set_mute(dev: str, body: Mute):
    cast(dev).set_volume_muted(body.muted, timeout=5)
    return {"ok": True}


AUDIO_FILE = re.compile(r"\.(mp3|m4a|aac|wav|flac|ogg|opus|mp4|webm)$", re.I)
HLS = ("application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl", "audio/x-mpegurl")
pending: dict[str, dict] = {}  # 기기별로, 기다리지 않고 보낸 재생의 진행 상태
queued: dict[str, list[dict]] = {}  # 기기별로 이 서버가 대기열에 넣은 것. 기기는 목록을 돌려주지 않아서 여기서 기억한다


def sniff(url: str) -> tuple[str | None, bool | None]:
    """주소의 응답 헤더만 읽어 (종류, 실시간 여부)를 알아낸다. 못 읽으면 (None, None).

    길이(Content-Length)가 있으면 파일, 없으면 끝없이 흐르는 라디오로 본다. HLS 목록은 실시간으로 본다.
    """
    try:
        with httpx.Client(timeout=5, follow_redirects=True) as client:
            with client.stream("GET", url, headers={"user-agent": "tvhub/0.1"}) as r:
                if r.status_code >= 400:
                    raise HTTPException(502, f"주소가 {r.status_code} 를 돌려준다. 재생할 수 없다.")
                ctype = r.headers.get("content-type", "").split(";")[0].strip().lower() or None
                # 라디오 서버 중에는 길이를 아주 큰 값으로 꾸며 보내는 곳이 있다. icy-* 헤더가 있으면 라디오다
                live = ("content-length" not in r.headers or ctype in HLS
                        or any(k.lower().startswith("icy-") for k in r.headers))
    except httpx.HTTPError:
        return None, None
    if ctype in ("application/octet-stream", "binary/octet-stream") or (ctype or "").startswith("text/"):
        ctype = None
    return ctype, live


def play(c: pychromecast.Chromecast, url: str, title: str | None, content_type: str | None,
         thumb: str | None = None, artist: str | None = None, *, live: bool | None = None,
         enqueue: bool = False, start: float | None = None) -> dict:
    path = url.split("?")[0]
    seen, seen_live = (None, None) if live is not None and content_type else sniff(url)
    ctype = content_type or webplay.by_ext(path) or seen or mimetypes.guess_type(path)[0] or "audio/mpeg"
    if live is None:  # 헤더를 못 읽었으면 확장자로 짐작한다: 파일 확장자면 파일, 아니면 라디오
        live = seen_live if seen_live is not None else not AUDIO_FILE.search(path)
    # 음악 트랙(3)으로 보내면 TV 가 소리 전용 화면으로 틀어 영상이 안 나온다. 영상은 일반(0)으로 보낸다
    video = c.cast_type != "audio" and (ctype.startswith("video/") or "mpegurl" in ctype.lower() or "dash" in ctype.lower())
    meta = {"metadataType": 0 if video else 3, "title": title or url.rsplit("/", 1)[-1]}
    if artist:
        meta["artist"] = artist
    dev = str(c.uuid)
    mc = c.media_controller
    # 대기열에 붙이려면 재생 중인 것이 있어야 한다. 없으면 그냥 재생한다
    enqueue = enqueue and mc.status.player_state in ("PLAYING", "PAUSED", "BUFFERING")
    mc.play_media(url, ctype, title=meta["title"], thumb=thumb, stream_type="LIVE" if live else "BUFFERED",
                  metadata=meta, enqueue=enqueue, current_time=start)
    if not enqueue:
        mc.block_until_active(timeout=10)
        queued[dev] = []
    queued.setdefault(dev, []).append({"url": url, "title": meta["title"]})
    return {"ok": True, "url": url, "content_type": ctype, "live": live, "enqueued": enqueue}


def upcoming(dev: str, content_id: str | None) -> list[str]:
    """지금 재생 중인 것 뒤에 남은 대기열의 제목."""
    items = queued.get(dev, [])
    at = next((i for i, it in enumerate(items) if it["url"] == content_id), None)
    return [it["title"] for it in items[at + 1:]] if at is not None else []


YT = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/|embed/)|youtu\.be/)([\w-]{11})")


def stream_url(info: dict) -> tuple[str, str | None]:
    """스피커가 실제로 받을 수 있는 소리 주소를 고른다.

    유튜브가 주는 주소 중에는 다른 서버로 넘기는(302) 것이 있고, 스피커는 그것을 따라가지 못해 제목만 뜨고 멈춘다.
    그래서 여기서 먼저 받아 보고, 넘겨진 끝 주소를 준다. 안 받아지는 형식은 다음 후보로 넘어간다.
    """
    own = [f for f in info.get("formats", []) if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")
           and str(f.get("protocol", "")).startswith("http") and f.get("url")]
    own.sort(key=lambda f: (f.get("ext") != "m4a", -(f.get("abr") or 0)))
    picked = next((f for f in own if f["url"] == info.get("url")), None)
    with httpx.Client(timeout=8, follow_redirects=True) as client:
        for f in ([picked] if picked else []) + [f for f in own if f is not picked]:
            try:
                r = client.get(f["url"], headers={"Range": "bytes=0-1"})
            except httpx.HTTPError:
                continue
            if r.status_code in (200, 206):
                return str(r.url), f.get("ext")
    raise HTTPException(502, "유튜브 소리 주소를 받아 보니 재생할 수 있는 형식이 없다.")


def play_youtube(c: pychromecast.Chromecast, video_id: str, enqueue: bool = False) -> dict:
    """유튜브 주소는 파일이 아니라 웹 페이지라서 그대로는 재생되지 않는다.

    화면이 있는 기기는 기기의 YouTube 앱에 영상 ID 를 넘긴다.
    스피커에는 YouTube 앱이 없어서, 소리 스트림의 실제 주소를 찾아 그 주소를 재생한다.
    """
    if c.cast_info.cast_type != "audio":
        from pychromecast.controllers.youtube import YouTubeController

        yt = YouTubeController()
        c.register_handler(yt)
        yt.play_video(video_id)
        return {"ok": True, "via": "YouTube 앱", "video_id": video_id}

    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    try:
        # 경고(n challenge)는 deno 가 있어도 풀이 스크립트를 GitHub 에서 받아 와야 사라진다. 외부 코드를 받는 일이라 켜지 않았다.
        with YoutubeDL({"format": "bestaudio[ext=m4a]/bestaudio", "quiet": True, "no_warnings": True,
                        "noplaylist": True}) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    except DownloadError as e:
        raise HTTPException(502, f"유튜브에서 소리 주소를 얻지 못했다: {e}")
    url, ext = stream_url(info)
    ctype = {"m4a": "audio/mp4", "webm": "audio/webm", "mp4": "audio/mp4"}.get(ext, "audio/mp4")
    out = play(c, url, info.get("title"), ctype, thumb=info.get("thumbnail"),
               artist=info.get("uploader") or info.get("channel"), live=bool(info.get("is_live")), enqueue=enqueue)
    return {"ok": True, "via": "소리 스트림", "title": info.get("title"), "content_type": out["content_type"],
            "enqueued": out["enqueued"],
            "thumbnail": info.get("thumbnail"), "artist": info.get("uploader")}


@router.post("/api/{dev}/play_url")
def play_url(dev: str, body: PlayUrl):
    if not body.url.startswith(("http://", "https://")):
        raise HTTPException(400, "http:// 나 https:// 주소여야 한다.")
    m = YT.search(body.url)
    if m:
        c = cast(dev)
        if body.wait or c.cast_info.cast_type != "audio":
            return play_youtube(c, m.group(1), body.enqueue)
        pending[dev] = {"state": "준비 중", "url": body.url, "error": None}

        def later() -> None:
            try:
                play_youtube(c, m.group(1), body.enqueue)
                pending.pop(dev, None)
            except Exception as e:
                pending[dev] = {"state": "실패", "url": body.url, "error": getattr(e, "detail", None) or repr(e)}

        threading.Thread(target=later, daemon=True).start()
        return {"ok": True, "via": "소리 스트림", "pending": True}
    c = cast(dev)
    if not body.content_type and webplay.is_page(body.url):  # 영상 파일이 아니라 웹 페이지면 안의 스트림을 찾아 보낸다
        s = webplay.extract(body.url, audio_only=c.cast_info.cast_type == "audio")
        out = play(c, s["url"], body.title or s["title"], s["content_type"], thumb=s["thumbnail"], live=s["live"],
                   enqueue=body.enqueue)
        return {**out, "url": body.url, "via": "웹 페이지에서 찾은 스트림", "title": body.title or s["title"],
                "needs_headers": s["needs_headers"]}
    return play(c, body.url, body.title, body.content_type, enqueue=body.enqueue)


@router.post("/api/{dev}/media")
def media_action(dev: str, body: Media):
    mc = cast(dev).media_controller
    actions = {"play": mc.play, "pause": mc.pause, "stop": mc.stop, "next": mc.queue_next, "prev": mc.queue_prev}
    if body.action not in actions:
        raise HTTPException(400, "play, pause, stop, next, prev 중 하나")
    if body.action == "next" and not upcoming(dev, mc.status.content_id):
        raise HTTPException(409, "대기열에 다음 곡이 없다.")
    actions[body.action]()
    if body.action == "stop":
        queued[dev] = []
    return {"ok": True}


@router.post("/api/{dev}/seek")
def seek(dev: str, body: Seek):
    mc = cast(dev).media_controller
    mc.seek(max(0.0, body.position))  # pychromecast 의 seek 은 재생 상태로 돌려 놓는다
    if body.paused:
        mc.pause()
    return {"ok": True}


@router.post("/api/{dev}/quit")
def quit_app(dev: str):
    cast(dev).quit_app()
    queued[dev] = []
    return {"ok": True}


def speak(c: pychromecast.Chromecast, text: str, voice: str | None, resume: bool = True, rate: float = 1.2) -> dict:
    """문장을 읽는다. 듣던 것이 있으면 다 읽은 뒤 그것을 다시 튼다(대기열은 이어지지 않는다)."""
    ms = c.media_controller.status
    prev = None
    if resume and ms.player_state in ("PLAYING", "BUFFERING") and ms.content_id and "/media/" not in ms.content_id:
        file = bool(ms.duration and ms.duration > 0)
        prev = {"url": ms.content_id, "title": ms.title, "ctype": ms.content_type, "live": not file,
                "start": ms.adjusted_current_time if file else None, "artist": ms.artist,
                "thumb": next((i.url for i in (ms.images or []) if i.url), None)}
    name = tts(text, voice)
    url = f"http://{my_ip(c.cast_info.host)}:{PORT}/media/{name}"
    out = play(c, url, text[:40], "audio/mpeg" if name.endswith(".mp3") else "audio/wav", live=False)
    if abs(rate - 1) > 0.01:
        try:
            c.media_controller.set_playback_rate(max(0.5, min(rate, 2.0)), timeout=3)
        except Exception:
            pass  # 속도를 못 바꿔도 보통 속도로 읽는다
    if prev:
        threading.Thread(target=resume_after, args=(c, url, prev), daemon=True).start()
    return {**out, "resumes": prev["title"] if prev else None}


def resume_after(c: pychromecast.Chromecast, spoken: str, prev: dict) -> None:
    time.sleep(1)
    for _ in range(240):  # 길어야 2분
        ms = c.media_controller.status
        if ms.content_id != spoken:  # 그 사이 다른 것을 틀었다
            return
        if ms.player_state == "IDLE":
            try:
                play(c, prev["url"], prev["title"], prev["ctype"], prev["thumb"], prev["artist"],
                     live=prev["live"], start=prev["start"])
            except Exception:
                pass
            return
        time.sleep(0.5)


GOOGLE_VOICE = "google"  # 구글 번역의 읽어 주기 음성(남성). 말하기는 항상 이것으로 한다. 문장이 구글로 나간다


def google_tts(text: str, out: Path) -> None:
    """구글 번역의 읽어 주기 주소에서 mp3 를 받아 한 파일로 잇는다. 한 번에 200자까지라 문장 단위로 나눠 받는다."""
    parts, cur = [], ""
    for piece in re.findall(r"[^.!?。\n]+[.!?。]?\s*|\n+", text):
        while len(piece) > 180:
            parts.append(piece[:180])
            piece = piece[180:]
        if len(cur) + len(piece) > 180:
            parts.append(cur)
            cur = ""
        cur += piece
    parts = [p.strip() for p in parts + [cur] if p.strip()]
    data = b""
    with httpx.Client(timeout=15, headers={"user-agent": "Mozilla/5.0"}) as client:
        for i, p in enumerate(parts):
            r = client.get("https://translate.google.com/translate_tts",
                           params={"ie": "UTF-8", "client": "tw-ob", "tl": "ko", "q": p, "total": len(parts), "idx": i})
            if r.status_code != 200 or not r.content:
                raise HTTPException(502, f"구글 음성을 받지 못했다({r.status_code}).")
            data += r.content
    out.write_bytes(data)


def tts(text: str, voice: str | None = None) -> str:
    """문장을 소리 파일로 만들고 파일 이름을 돌려준다. 항상 구글 음성이다(voice 는 받기만 하고 쓰지 않는다). 구글이 응답하지 않으면 오류."""
    out = MEDIA / (hashlib.sha1(f"google|{text}".encode()).hexdigest()[:16] + ".mp3")
    if not out.exists():
        try:
            google_tts(text, out)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"구글 음성을 받지 못했다: {e!r}")
    return out.name


def play_any(c: pychromecast.Chromecast, target: str, enqueue: bool = False) -> dict:
    """주소면 그대로, 아니면 방송국·즐겨찾기 이름으로 찾아 튼다."""
    target = target.strip()
    if target.startswith(("http://", "https://")):
        name, url = None, target
    else:
        it = find_name(target)
        name, url = it["name"], station_url(it) if "kind" in it else it["url"]
    m = YT.search(url)
    out = play_youtube(c, m.group(1), enqueue) if m else play(c, url, name, None, enqueue=enqueue)
    return {**out, "title": name or out.get("title"), "url": url.split("?")[0]}  # 토큰이 붙은 주소는 돌려주지 않는다


# 예약: 정한 시각에 말하기, 재생, 끄기, 볼륨. 파일에 적어 두어 서버를 다시 켜도 남는다(포트마다 따로)
JOB_FILE = Path(__file__).parent / f"schedules-{PORT}.json"
JOB_KEYS = ("id", "dev", "device", "action", "text", "voice", "name", "level", "when", "daily", "state", "error")
jobs: dict[str, dict] = {}
jobs_loaded = False


def job_view(job: dict) -> dict:
    return {k: job.get(k) for k in JOB_KEYS}


def save_jobs() -> None:
    keep = [job_view(j) for j in jobs.values() if j["state"] == "대기"]
    JOB_FILE.write_text(json.dumps(keep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def arm(job: dict) -> None:
    wait = (datetime.fromisoformat(job["when"]) - datetime.now()).total_seconds()
    job["timer"] = threading.Timer(max(0.0, wait), fire, [job["id"]])
    job["timer"].daemon = True
    job["timer"].start()


def load_jobs() -> None:
    """서버가 뜰 때 한 번. 꺼져 있는 동안 지나간 예약은 뒤늦게 하지 않는다: 매일 것은 다음 날로 넘기고, 한 번 것은 「놓침」."""
    global jobs_loaded
    if jobs_loaded or not JOB_FILE.is_file():
        jobs_loaded = True
        return
    jobs_loaded = True
    now = datetime.now()
    for job in json.loads(JOB_FILE.read_text(encoding="utf-8")):
        when = datetime.fromisoformat(job["when"])
        if when <= now:
            if not job.get("daily"):
                job["state"] = "놓침"
                jobs[job["id"]] = job
                continue
            while when <= now:
                when += timedelta(days=1)
            job["when"] = when.isoformat(timespec="seconds")
        jobs[job["id"]] = job
        arm(job)
    save_jobs()


def fire(job_id: str) -> None:
    job = jobs.get(job_id)
    if not job or job["state"] != "대기":
        return
    try:
        c, a = cast(job["dev"]), job["action"]
        if a == "say":
            speak(c, job["text"], job["voice"])
        elif a == "play":
            play_any(c, job["name"])
        elif a == "stop":
            c.quit_app()
            queued[job["dev"]] = []
        elif a == "volume":
            c.set_volume(job["level"], timeout=5)
        job["state"], job["error"] = "했음", None
    except Exception as e:  # 타이머 스레드라 돌려줄 곳이 없다. 목록에 남긴다
        job["state"], job["error"] = "실패", str(getattr(e, "detail", None) or repr(e))
    if job.get("daily"):  # 매일 것은 결과와 상관없이 내일 다시
        job["last"] = job["state"]
        job["when"] = (datetime.fromisoformat(job["when"]) + timedelta(days=1)).isoformat(timespec="seconds")
        job["state"] = "대기"
        arm(job)
    save_jobs()


def schedule(dev: str, body: Schedule) -> dict:
    c = cast(dev)
    a = body.action
    if a == "say":
        if not (body.text or "").strip():
            raise HTTPException(400, "읽을 문장(text)이 없다.")
        tts(body.text.strip(), body.voice)  # 음성 파일은 미리 만들어 둔다. 문제가 있으면 예약할 때 드러난다
    elif a == "play":
        if not (body.name or "").strip():
            raise HTTPException(400, "틀 방송국·즐겨찾기 이름이나 주소(name)가 없다.")
        if not body.name.strip().startswith(("http://", "https://")):
            find_name(body.name)  # 이름이 맞는지 예약할 때 확인한다
    elif a == "volume":
        if body.level is None or not 0 <= body.level <= 1:
            raise HTTPException(400, "level 은 0~1 이어야 한다.")
    elif a != "stop":
        raise HTTPException(400, "action 은 say, play, stop, volume 중 하나")
    now = datetime.now()
    if body.at is not None:
        m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", body.at)
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            raise HTTPException(400, "at 은 HH:MM (24시간) 이어야 한다.")
        when = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        if when <= now:
            when += timedelta(days=1)
    elif body.delay is not None:
        if not 0 < body.delay <= 7 * 86400:
            raise HTTPException(400, "delay 는 0초보다 크고 7일 이하여야 한다.")
        when = now + timedelta(seconds=body.delay)
    else:
        raise HTTPException(400, "at(HH:MM)이나 delay(초)가 필요하다.")
    job = {"id": uuid.uuid4().hex[:8], "dev": dev, "device": c.cast_info.friendly_name, "action": a,
           "text": (body.text or "").strip() or None, "voice": body.voice, "name": (body.name or "").strip() or None,
           "level": body.level, "when": when.isoformat(timespec="seconds"), "daily": body.daily,
           "state": "대기", "error": None}
    jobs[job["id"]] = job
    arm(job)
    save_jobs()
    return {"ok": True, "scheduled": job_view(job)}


@router.post("/api/{dev}/schedule")
def add_schedule(dev: str, body: Schedule):
    return schedule(dev, body)


@router.post("/api/{dev}/say")
def say(dev: str, body: Say):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "읽을 문장이 없다.")
    if body.at is None and body.delay is None:
        return speak(cast(dev), text, body.voice, body.resume, body.rate)
    return schedule(dev, Schedule(action="say", at=body.at, delay=body.delay, text=text, voice=body.voice))


@router.get("/api/schedules")
def schedules():
    return sorted((job_view(j) for j in jobs.values()), key=lambda j: j["when"])


@router.post("/api/schedules/{job_id}/cancel")
def cancel_schedule(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "그런 예약이 없다.")
    if job["state"] == "대기":
        job["timer"].cancel()
        job["state"] = "취소"
        save_jobs()
    return job_view(job)


# 즐겨찾기: 기본 목록에 사용자가 더한 것(favorites.json)을 합친다. 같은 이름은 사용자 것이 이긴다
FAV_FILE = Path(__file__).parent / "favorites.json"
FAV_DEFAULT = [
    {"name": "SomaFM Groove Salad", "url": "https://ice1.somafm.com/groovesalad-128-mp3"},
    {"name": "SomaFM Drone Zone", "url": "https://ice2.somafm.com/dronezone-128-mp3"},
    {"name": "Radio Paradise", "url": "https://stream.radioparadise.com/mp3-128"},
]

# 방송국 표(stations.json): 이름과 별칭으로 찾는다. 주소가 고정인 곳은 url, 매번 바뀌는 곳은 재생 직전에 방송사 API 에서 받는다
STATION_FILE = Path(__file__).parent / "stations.json"
UA = {"user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/126.0 Safari/537.36"}


def stations() -> list[dict]:
    return json.loads(STATION_FILE.read_text(encoding="utf-8")) if STATION_FILE.is_file() else []


def key(s: str) -> str:
    return re.sub(r"[\s\-_.·]+", "", s).lower()


def station_url(st: dict) -> str:
    """방송국의 지금 스트림 주소. 고정이면 그대로, 아니면 방송사 API 에서 받아 온다."""
    kind = st.get("kind", "static")
    if kind == "static":
        return st["url"]
    try:
        with httpx.Client(timeout=8, follow_redirects=True, headers={**UA, **(st.get("headers") or {})}) as client:
            if kind == "kbs":
                r = client.get(f"https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/{st['code']}")
                r.raise_for_status()
                items = r.json().get("channel_item") or []
                # 「bora」는 보이는 라디오(영상)라 소리만 나오는 radio 항목을 고른다
                url = next((i["service_url"] for i in items if i.get("service_url") and i.get("media_type") == "radio"), "")
            elif kind == "mbc":
                r = client.get("https://sminiplay.imbc.com/aacplay.ashx", params={"agent": "webapp", "channel": st["code"]})
                r.raise_for_status()
                url = r.text.strip()
            elif kind == "sbs":
                r = client.get(f"https://apis.sbs.co.kr/play-api/1.0/livestream/{st['code']}",
                               params={"protocol": "hls", "ssl": "Y"})
                r.raise_for_status()
                url = r.text.strip()
            elif kind == "cpbc":
                r = client.get("https://apis.cpbc.co.kr/play-api/2.0/onair/channel/radio", params={"jwt-token": "", "ssl": "Y"})
                r.raise_for_status()
                url = (((r.json().get("onair") or {}).get("source") or {}).get("mediasource") or {}).get("mediaurl") or ""
            else:
                raise HTTPException(500, f"「{st['name']}」의 주소를 받는 방법({kind})을 모른다.")
    except httpx.HTTPError as e:
        raise HTTPException(502, f"「{st['name']}」의 주소를 방송사에서 받지 못했다: {e!r}")
    if not url.startswith("http"):
        raise HTTPException(502, f"「{st['name']}」의 주소를 방송사가 주지 않았다.")
    return url


RADIO_HOSTS = ("de1.api.radio-browser.info", "fi1.api.radio-browser.info", "all.api.radio-browser.info")


def radio_search(q: str, limit: int = 8) -> list[dict]:
    """공개 방송국 목록(radio-browser.info)에서 이름으로 찾는다. 한국 방송국을 먼저, 없으면 전 세계에서.

    이 스피커는 평문 http:// 인터넷 스트림을 재생하지 못해서 https:// 주소만 돌려준다.
    """
    def ask(client: httpx.Client, extra: dict) -> list[dict]:
        r = client.get("/json/stations/search", params={"name": q, "hidebroken": "true", "order": "clickcount",
                                                        "reverse": "true", "limit": 40, **extra})
        r.raise_for_status()
        out = []
        for st in r.json():
            url = st.get("url_resolved") or st.get("url") or ""
            if url.startswith("https://") and not any(o["url"] == url for o in out):
                out.append({"name": st["name"].strip(), "url": url, "country": st.get("countrycode"),
                            "codec": st.get("codec"), "tags": st.get("tags"), "aliases": []})
        return out

    for host in RADIO_HOSTS:
        try:
            with httpx.Client(base_url=f"https://{host}", timeout=8, headers={"user-agent": "tvhub/0.1"}) as client:
                return (ask(client, {"countrycode": "KR"}) or ask(client, {}))[:limit]
        except httpx.HTTPError:
            continue
    raise HTTPException(502, "방송국 목록(radio-browser.info)에 닿지 못했다.")


@router.get("/api/radio/search")
def radio_search_api(q: str):
    k = key(q)
    mine = [{"name": st["name"], "aliases": st.get("aliases") or [], "source": "방송국 표"} for st in stations()
            if k and any(k in key(n) for n in [st["name"]] + (st.get("aliases") or []))]
    return mine + [{**st, "source": "radio-browser"} for st in radio_search(q)]


def find_name(q: str) -> dict:
    """방송국 표와 즐겨찾기에서 이름으로 하나를 찾는다. 완전 일치, 별칭 일치, 부분 일치 순."""
    k = key(q)
    pool = [{**f, "aliases": []} for f in fav_saved()] + stations() + [{**f, "aliases": []} for f in FAV_DEFAULT]
    names = lambda it: [key(it["name"])] + [key(a) for a in it.get("aliases") or []] + ([key(it["note"])] if it.get("note") else [])
    hit = [it for it in pool if k and k in names(it)] or [it for it in pool if k and any(k in n for n in names(it))]
    uniq = list({it["name"]: it for it in hit}.values())
    if len(uniq) == 1:
        return uniq[0]
    if not uniq:  # 내 표에 없으면 공개 방송국 목록에서 찾는다. 이름이 꼭 맞는 것, 없으면 가장 많이 듣는 것
        found = radio_search(q)
        if found:
            return next((st for st in found if key(st["name"]) == k), found[0])
        raise HTTPException(404, f"「{q}」라는 방송국이나 즐겨찾기가 없다. 있는 것: {', '.join(it['name'] for it in pool)}")
    raise HTTPException(409, f"「{q}」에 맞는 것이 여럿이다: {', '.join(it['name'] for it in uniq)}")


@router.get("/api/youtube/search")
def youtube_search(q: str, limit: int = 5):
    """유튜브에서 검색어로 영상을 찾는다. 로그인 없이 하는 공개 검색이라 개인 추천은 반영되지 않는다."""
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    try:
        with YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True, "extractor_args": {"youtube": {"lang": ["ko"]}}, "noplaylist": True}) as ydl:
            found = ydl.extract_info(f"ytsearch{max(1, min(limit, 10))}:{q}", download=False)
    except DownloadError as e:
        raise HTTPException(502, f"유튜브 검색에 실패했다: {e}")
    return [{"title": e.get("title"), "url": f"https://www.youtube.com/watch?v={e['id']}", "channel": e.get("channel") or e.get("uploader"),
             "seconds": e.get("duration"), "views": e.get("view_count"), "live": e.get("live_status") == "is_live"}
            for e in found.get("entries") or [] if e.get("id")]


@router.get("/api/youtube/channel")
def youtube_channel(q: str, limit: int = 5):
    """채널 이름으로 채널을 찾아 최신 영상을 새것부터 돌려준다. 채널은 검색 결과에서 이름이 가장 가까운 것으로 고른다."""
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    n = max(1, min(limit, 10))
    try:
        with YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True, "extractor_args": {"youtube": {"lang": ["ko"]}}, "noplaylist": True}) as ydl:
            hits = []
            for _ in range(2):  # 검색이 가끔 빈 결과를 준다. 한 번 더 해 본다
                hits = [e for e in (ydl.extract_info(f"ytsearch8:{q}", download=False).get("entries") or []) if e.get("channel_url")]
                if hits:
                    break
            if not hits:
                raise HTTPException(404, f"「{q}」 채널을 찾지 못했다.")
            k = key(q)
            best = next((e for e in hits if key(e.get("channel") or "") == k), None) \
                or next((e for e in hits if k in key(e.get("channel") or "")), None) or hits[0]
        with YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True, "extractor_args": {"youtube": {"lang": ["ko"]}}, "playlistend": n}) as ydl:
            ch = ydl.extract_info(best["channel_url"].rstrip("/") + "/videos", download=False)
    except DownloadError as e:
        raise HTTPException(502, f"유튜브에서 채널을 읽지 못했다: {e}")
    return {"channel": ch.get("channel") or best.get("channel"), "channel_url": best["channel_url"],
            "videos": [{"title": e.get("title"), "url": f"https://www.youtube.com/watch?v={e['id']}", "seconds": e.get("duration"),
                        "views": e.get("view_count")} for e in (ch.get("entries") or [])[:n] if e.get("id")]}


# 토크백: 무엇을 했는지 스피커가 한마디로 알려 준다. 끄고 켜는 것은 settings.json 에 남는다
SETTINGS_FILE = Path(__file__).parent / "settings.json"


def settings() -> dict:
    return {"talkback": True, **(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")) if SETTINGS_FILE.is_file() else {})}


class Talkback(BaseModel):
    text: str | None = None
    on: bool | None = None  # 주면 토크백을 켜거나 끈다


@router.post("/api/talkback")
def talkback(body: Talkback):
    """스피커로 짧게 알린다. 기다리지 않고 바로 돌아온다. 듣던 것이 있으면 말한 뒤 다시 튼다."""
    if body.on is not None:
        SETTINGS_FILE.write_text(json.dumps({**settings(), "talkback": body.on}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    on = settings()["talkback"]
    spk = next((c for c in casts.values() if c.cast_info.cast_type == "audio"), None)
    text = (body.text or "").strip()
    if not on or not text or spk is None:
        return {"ok": True, "talkback": on, "spoken": False}

    def run() -> None:
        try:
            speak(spk, text, None)
        except Exception:
            pass  # 알림이 실패해도 하던 일은 그대로 간다

    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "talkback": on, "spoken": True}


@router.post("/api/{dev}/play_name")
def play_name(dev: str, body: PlayName):
    return play_any(cast(dev), body.name, body.enqueue)


def fav_saved() -> list[dict]:
    return json.loads(FAV_FILE.read_text(encoding="utf-8")) if FAV_FILE.is_file() else []


@router.get("/api/favorites")
def favorites():
    saved = fav_saved()
    mine = {f["name"] for f in saved}
    radio = [{"name": st["name"], "url": st.get("url"), "builtin": True, "station": True, "aliases": st.get("aliases") or []}
             for st in stations() if st["name"] not in mine]
    return ([{**f, "builtin": False} for f in saved] + radio
            + [{**f, "builtin": True} for f in FAV_DEFAULT if f["name"] not in mine])


@router.post("/api/favorites")
def add_favorite(body: Favorite):
    name, url = body.name.strip(), (body.url or "").strip()
    if not name or not url.startswith(("http://", "https://")):
        raise HTTPException(400, "이름과 http:// 나 https:// 주소가 필요하다.")
    saved = [f for f in fav_saved() if f["name"] != name] + [{"name": name, "url": url, **({"note": body.note.strip()} if body.note else {})}]
    FAV_FILE.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return favorites()


@router.post("/api/favorites/remove")
def remove_favorite(body: Favorite):
    saved = fav_saved()
    if not any(f["name"] == body.name for f in saved):
        raise HTTPException(404, "사용자가 더한 즐겨찾기에 그런 이름이 없다. 기본 목록은 빼지 못한다.")
    FAV_FILE.write_text(json.dumps([f for f in saved if f["name"] != body.name], ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    return favorites()


@router.get("/api/voices")
def voices():
    return [GOOGLE_VOICE]


@router.get("/api/{dev}/info")
def info(dev: str):
    """로컬 설정 API(8443)를 토큰 없이 읽는다. 쓰기는 하지 않는다."""
    ip = cast(dev).cast_info.host
    result = {}
    with httpx.Client(verify=False, timeout=5) as client:  # 기기 인증서가 자체 서명이다
        for label, path in INFO_PATHS.items():
            t = time.perf_counter()
            try:
                r = client.get(f"https://{ip}:8443/setup/{path}")
                data = r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:300]
                result[label] = {"status": r.status_code, "ms": round((time.perf_counter() - t) * 1000), "data": data}
            except Exception as e:  # 기기마다 없는 경로가 있다
                result[label] = {"status": None, "error": str(e)}
    return result


def when(ms) -> str | None:
    return datetime.fromtimestamp(ms / 1000).isoformat(timespec="seconds") if ms else None


@router.get("/api/{dev}/overview")
def overview(dev: str):
    """로컬 설정 API(8443)에서 읽은 것을 사람이 볼 모양으로 간추린다: 알람, 타이머, 블루투스, 야간 모드, 이퀄라이저, 그룹."""
    ip = cast(dev).cast_info.host
    with httpx.Client(verify=False, timeout=5, base_url=f"https://{ip}:8443/setup/") as client:
        def get(path: str):
            try:
                r = client.get(path)
                return r.json() if r.status_code == 200 else None
            except Exception:
                return None

        e = get("eureka_info?params=name,build_info,device_info,net,wifi,night_mode_params,user_eq,multizone,settings") or {}
        up = get("eureka_info") or {}  # 켜진 시간은 params 없이 읽을 때만 나온다
        al = get("assistant/alarms") or {}
        bt = get("bluetooth/status") or {}
        bonded = get("bluetooth/get_bonded") or []

        def read(path: str) -> dict:  # 본문 없는 POST 는 값을 읽기만 한다(본문에 값을 넣으면 쓰기가 되므로 넣지 않는다)
            try:
                r = client.post(path, headers={"content-type": "application/json"})
                return r.json() if r.status_code == 200 else {}
            except Exception:
                return {}

        alarm_volume = read("assistant/alarms/volume").get("volume")
        notifications = read("assistant/notifications").get("notifications_enabled")
    nm, eq, mz = e.get("night_mode_params") or {}, e.get("user_eq") or {}, e.get("multizone") or {}
    return {
        "name": e.get("name"),
        "firmware": (e.get("build_info") or {}).get("cast_build_revision"),
        "uptime_hours": round(up["uptime"] / 3600, 1) if up.get("uptime") else None,
        "wifi": (e.get("wifi") or {}).get("ssid"),
        "alarm_volume": round(alarm_volume, 2) if alarm_volume is not None else None,
        "notifications_enabled": notifications,
        "alarms": [{"id": a.get("id"), "when": when(a.get("fire_time")), "label": a.get("label"),
                    "status": a.get("status"), "repeat_days": (a.get("recurrence") or {}).get("days")}
                   for a in al.get("alarm") or []],
        "timers": [{"id": t.get("id"), "when": when(t.get("fire_time")), "label": t.get("label"),
                    "status": t.get("status"),
                    "minutes": round(t["original_duration"] / 60000, 1) if t.get("original_duration") else None}
                   for t in al.get("timer") or []],
        "bluetooth": {"pairing_mode": bt.get("discovery_enabled"),
                      "connected": [d.get("name") or d.get("mac_address") for d in bt.get("connected_devices") or []],
                      "paired": [d.get("name") or d.get("mac_address") for d in bonded or []]},
        "night_mode": {"enabled": nm.get("enabled"), "do_not_disturb": nm.get("do_not_disturb"),
                       "volume": nm.get("volume"), "led_brightness": nm.get("led_brightness"),
                       "windows": nm.get("windows")},
        "equalizer": {"bass_db": (eq.get("low_shelf") or {}).get("gain_db"),
                      "treble_db": (eq.get("high_shelf") or {}).get("gain_db")},
        "groups": [g.get("name") for g in (mz.get("groups") or []) + (mz.get("dynamic_groups") or [])],
    }
