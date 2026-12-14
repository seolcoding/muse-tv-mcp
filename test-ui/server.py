# /// script
# requires-python = ">=3.12"
# dependencies = ["fastapi", "uvicorn", "pychromecast", "httpx", "androidtvremote2", "yt-dlp[default]", "aiowebostv"]
# ///
"""기기 시험 화면. 실행: uv run server.py  →  http://127.0.0.1:8765 (스피커), /tv (Google TV)

조작 API 는 이 맥에서만 열리고, 기기가 가져갈 음성 파일(/media)만 같은 Wi-Fi 에 열린다.
포트는 환경 변수 PORT 로 바꾼다.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

import cast
import lg as lgmod
import pad as padmod
import power as powermod
import tv as tvmod
import watch as watchmod

HERE = Path(__file__).parent


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        await tvmod.tv.connect()
    except Exception as e:  # TV 문제로 스피커 화면까지 안 뜨면 안 된다
        tvmod.tv.state, tvmod.tv.error = "연결 안 됨", repr(e)
    try:
        lgmod.lg.start()  # 백그라운드로 붙는다. 허용 창이 떠도 서버는 바로 뜬다
    except Exception as e:
        lgmod.lg.error = repr(e)
    recorder = asyncio.create_task(watchmod.loop())  # 시청 기록. 서버가 떠 있는 동안 30초마다
    yield
    recorder.cancel()
    await lgmod.lg.close()
    if tvmod.tv.remote:
        tvmod.tv.remote.disconnect()


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def local_only(request: Request, call_next):
    client = request.client.host if request.client else ""
    if client not in ("127.0.0.1", "::1") and not request.url.path.startswith("/media/"):
        return JSONResponse({"detail": "이 맥에서만 열린다."}, status_code=403)
    return await call_next(request)


@app.get("/")
def index():
    return FileResponse(HERE / "index.html")


@app.get("/tv")
def tv_page():
    return FileResponse(HERE / "tv.html")


@app.get("/lg")
def lg_page():
    return FileResponse(HERE / "lg.html")


@app.get("/pad")
def pad_page():
    return FileResponse(HERE / "pad.html")


@app.get("/media/{name}")
def media(name: str):
    path = cast.MEDIA / Path(name).name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


app.include_router(watchmod.router)  # /api/watch/...: 시청 기록
app.include_router(powermod.router)  # /api/tv/screen, /api/tv/wake: 스틱과 TV 본체 전원을 함께
app.include_router(tvmod.router)  # /api/tv/... 가 /api/{dev}/... 보다 먼저 잡혀야 한다
app.include_router(lgmod.router)  # /api/lg/... 도 /api/{dev}/... 보다 먼저
app.include_router(padmod.router)  # /api/pad/... 도 /api/{dev}/... 보다 먼저
app.include_router(cast.router)

if __name__ == "__main__":
    cast.discover()
    print(f"찾은 기기: {[c.cast_info.friendly_name for c in cast.casts.values()]}")
    print(f"열기: http://127.0.0.1:{cast.PORT}")
    uvicorn.run(app, host="0.0.0.0", port=cast.PORT, log_level="warning")
