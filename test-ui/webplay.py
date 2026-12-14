"""주소에서 재생할 스트림 찾기: 형식을 확장자로 정하고, 웹 페이지면 yt-dlp 로 안의 영상 스트림을 뽑는다."""
from __future__ import annotations

import httpx
from fastapi import HTTPException

EXT_TYPES = {  # 서버가 종류를 엉뚱하게 알려 줘도 확장자가 이러면 이 형식이다
    ".m3u8": "application/x-mpegURL", ".mpd": "application/dash+xml", ".mp4": "video/mp4", ".m4v": "video/mp4",
    ".webm": "video/webm", ".mov": "video/quicktime",
}


def by_ext(path: str) -> str | None:
    """주소(물음표 앞까지)의 확장자로 본 형식. 모르면 None."""
    p = path.split("?")[0].lower()
    return next((t for ext, t in EXT_TYPES.items() if p.endswith(ext)), None)


def is_page(url: str) -> bool:
    """영상 파일이 아니라 웹 페이지인가. 응답 헤더만 읽는다."""
    if by_ext(url):
        return False
    try:
        with httpx.Client(timeout=5, follow_redirects=True) as client:
            with client.stream("GET", url, headers={"user-agent": "Mozilla/5.0 tvhub/0.1"}) as r:
                return r.headers.get("content-type", "").lower().startswith(("text/html", "application/xhtml"))
    except httpx.HTTPError:
        return False


def extract(url: str, audio_only: bool = False) -> dict:
    """웹 페이지 주소에서 기기가 바로 받을 수 있는 스트림 하나를 찾는다.

    Cast 기기는 주소만 받아 스스로 내려받는다. Referer 나 쿠키가 있어야 열리는 스트림은 기기에서 안 열릴 수 있어
    needs_headers 로 알려 준다.
    """
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    fmt = ("bestaudio[ext=m4a]/bestaudio/best" if audio_only
           else "best[ext=mp4][vcodec!=none][acodec!=none]/best[protocol*=m3u8]/best")
    try:
        with YoutubeDL({"format": fmt, "quiet": True, "no_warnings": True, "noplaylist": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as e:
        raise HTTPException(502, f"이 페이지에서 영상을 찾지 못했다: {str(e)[:200]}")
    if info.get("entries"):  # 페이지에 영상이 여럿이면 첫 번째
        info = next((e for e in info["entries"] if e), None) or {}
    stream = info.get("url") or info.get("manifest_url")
    if not stream:
        raise HTTPException(502, "이 페이지에서 한 줄로 받을 수 있는 영상 주소를 찾지 못했다.")
    proto = info.get("protocol") or ""
    ctype = ("application/x-mpegURL" if "m3u8" in proto else "application/dash+xml" if "dash" in proto
             else by_ext(stream) or {"mp4": "video/mp4", "webm": "video/webm", "m4a": "audio/mp4", "mp3": "audio/mpeg"}
             .get(info.get("ext") or "", "video/mp4"))
    headers = {k.lower() for k in (info.get("http_headers") or {})}
    return {"url": stream, "title": info.get("title"), "content_type": ctype, "live": bool(info.get("is_live")),
            "thumbnail": info.get("thumbnail"), "needs_headers": bool(headers & {"referer", "cookie", "origin"})}
