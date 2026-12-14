"""mcp/tvhub_mcp.py: HTTP 를 부르는 api() 를 가짜로 바꿔, 도구가 ADB 상태에 따라 무엇을 하는지 본다.

가짜 api 는 등록해 둔 길만 받는다. 모르는 길을 부르면 실패하므로, 도구가 실제 기기나 서버로 가는 일은 없다.
오류 문구는 다른 사람이 고치고 있어서 핵심 낱말만 확인한다.
"""
import pytest
from mcp.server.mcpserver.exceptions import ToolError

import tvhub_mcp as m

ADB_UP = {"connected": True, "use": True, "serial": "x:1", "error": None}
ADB_DOWN = {"connected": False, "use": True, "serial": None, "error": "무선 디버깅이 꺼져 있다."}
ADB_NOT_USED = {"connected": False, "use": False, "serial": None, "error": "서버 설정에서 ADB 를 쓰지 않게 해 두었다."}
YT_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
TV = {"id": "tv1", "name": "거실 TV", "type": "cast", "model": "Chromecast", "volume": 0.3, "muted": False}
SPEAKER = {"id": "sp1", "name": "주방 스피커", "type": "audio", "model": "Nest Audio", "volume": 0.3, "muted": False}


class FakeApi:
    """api(method, path, body) 대신. routes: {(METHOD, 경로): 응답 또는 호출 가능한 것}. 쿼리(?...)는 떼고 맞춘다."""

    def __init__(self):
        self.routes: dict = {}
        self.calls: list[tuple[str, str, dict | None]] = []

    def set(self, method, path, response):
        self.routes[(method, path)] = response
        return self

    async def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        key = (method, path.split("?")[0])
        if key not in self.routes:
            raise AssertionError(f"등록하지 않은 길을 불렀다: {method} {path}")
        r = self.routes[key]
        if isinstance(r, Exception):
            raise r
        return r(body) if callable(r) else r

    def paths(self):
        return [p.split("?")[0] for _, p, _ in self.calls]

    def called(self, method, path):
        return any(mm == method and p.split("?")[0] == path for mm, p, _ in self.calls)


@pytest.fixture
def fake(monkeypatch):
    f = FakeApi()
    f.set("POST", "/api/talkback", {"talkback": True, "spoken": True})
    f.set("POST", "/api/watch/opened", {"ok": True})
    monkeypatch.setattr(m, "api", f)

    async def no_start():
        raise AssertionError("서버를 띄우려 했다")

    monkeypatch.setattr(m, "start_server", no_start)
    return f


# ---------------------------------------------------------------- 도구가 등록돼 있다

async def test_at_least_40_tools_with_descriptions():
    tools = await m.mcp.list_tools()
    assert len(tools) >= 40
    assert [t.name for t in tools if not (t.description or "").strip()] == []
    names = {t.name for t in tools}
    assert {"tv_now", "tv_watch_log", "tv_debug_use", "tv_play_youtube", "youtube_play", "tv_usage", "tv_apps", "tv_block_app"} <= names
    assert any(n.startswith("lg_") for n in names)  # TVHUB_LG=1


async def test_stick_tools_say_whether_they_need_debug_mode():
    tools = {t.name: t.description for t in await m.mcp.list_tools()}
    for n in ("tv_usage", "tv_apps", "tv_block_app"):
        assert "[디버그 모드 필요" in tools[n].splitlines()[0], n
    for n in ("tv_power", "tv_now", "tv_watch_log", "tv_debug_use"):
        assert "[디버그 모드 없이" in tools[n].splitlines()[0], n


# ---------------------------------------------------------------- ADB 가 필요한 도구

@pytest.mark.parametrize("call", [
    lambda: m.tv_usage(),
    lambda: m.tv_apps(),
    lambda: m.tv_block_app("com.netflix.ninja"),
])
async def test_adb_tools_explain_how_to_enable_when_not_connected(fake, call):
    fake.set("GET", "/api/tv/adb", ADB_DOWN)
    with pytest.raises(ToolError) as e:
        await call()
    text = str(e.value)
    assert "무선 디버깅" in text and "개발자 옵션" in text
    assert all("/api/tv/adb/" not in p for p in fake.paths())  # ADB 길은 부르지 않았다


@pytest.mark.parametrize("call", [
    lambda: m.tv_usage(),
    lambda: m.tv_apps(),
    lambda: m.tv_block_app("com.netflix.ninja"),
])
async def test_adb_tools_say_so_when_server_does_not_use_adb(fake, call):
    fake.set("GET", "/api/tv/adb", ADB_NOT_USED)
    with pytest.raises(ToolError) as e:
        await call()
    text = str(e.value)
    assert "tv_debug_use" in text  # 다시 켜는 법
    assert "개발자 옵션" not in text  # 무선 디버깅을 켜라는 엉뚱한 안내가 아니다
    assert all("/api/tv/adb/" not in p for p in fake.paths())


async def test_server_off_error_is_passed_through(fake):
    fake.set("GET", "/api/tv/adb", ToolError(m.OFF_MSG + " (주소: x)"))
    with pytest.raises(ToolError) as e:
        await m.tv_usage()
    assert "꺼져" in str(e.value) and "server.py" in str(e.value)


async def test_tv_usage_when_connected(fake):
    fake.set("GET", "/api/tv/adb", ADB_UP)
    fake.set("GET", "/api/tv/adb/usage", {"range": "2026-12-13 19:00 - 2026-12-14 12:30", "apps": [
        {"package": "com.google.android.youtube.tv", "name": "유튜브", "seconds": 4230, "last_used": "2026-12-14 11:00:00", "launches": 7},
        {"package": "com.google.android.apps.tv.launcherx", "name": None, "seconds": 900, "last_used": "2026-12-14 11:30:00", "launches": 1}]})
    t = await m.tv_usage()
    assert "2026-12-14 12:30" in t and "유튜브" in t and "70분" in t
    assert "launcherx" not in t  # 홈 화면은 사용 시간에서 뺀다


async def test_tv_block_app_when_connected(fake):
    fake.set("GET", "/api/tv/adb", ADB_UP)
    fake.set("POST", "/api/tv/adb/block", {"ok": True})
    fake.set("POST", "/api/tv/adb/unblock", {"ok": True})
    assert "막았다" in await m.tv_block_app("com.netflix.ninja")
    assert "풀었다" in await m.tv_block_app("com.netflix.ninja", blocked=False)
    assert fake.called("POST", "/api/tv/adb/block") and fake.called("POST", "/api/tv/adb/unblock")


# ---------------------------------------------------------------- 대체 경로가 있는 도구

@pytest.fixture
def stick(fake):
    fake.set("POST", "/api/tv/wake", {"ok": True, "sent": []})
    fake.set("GET", "/api/tv", {"state": "연결됨", "error": None})
    fake.set("POST", "/api/tv/app", {"ok": True})
    fake.set("POST", "/api/tv/adb/open", {"ok": True})
    return fake


async def test_play_youtube_with_adb_opens_smarttube_by_adb(stick):
    stick.set("GET", "/api/tv/adb", ADB_UP)
    t = await m.tv_play_youtube(YT_URL)
    assert stick.called("POST", "/api/tv/adb/open") and not stick.called("POST", "/api/tv/app")
    body = next(b for mm, p, b in stick.calls if p == "/api/tv/adb/open")
    assert body["url"] == YT_URL and body["package"] == "org.smarttube.stable"
    assert "SmartTube" in t
    # 화면 켜기와 말하기도 가짜 api 를 거쳤다
    assert stick.called("POST", "/api/tv/wake") and stick.called("POST", "/api/talkback")
    assert stick.called("POST", "/api/watch/opened")


@pytest.mark.parametrize("st", [ADB_DOWN, ADB_NOT_USED])
async def test_play_youtube_without_adb_falls_back_to_remote_app(stick, st):
    stick.set("GET", "/api/tv/adb", st)
    t = await m.tv_play_youtube(YT_URL)
    assert stick.called("POST", "/api/tv/app") and not stick.called("POST", "/api/tv/adb/open")
    body = next(b for mm, p, b in stick.calls if p == "/api/tv/app")
    assert body == {"link": YT_URL}
    assert "광고" in t  # 광고가 나온다는 사실을 알린다
    assert stick.called("POST", "/api/tv/wake")


async def test_play_youtube_rejects_non_youtube_url_before_touching_anything(stick):
    with pytest.raises(ToolError):
        await m.tv_play_youtube("https://example.com/video")
    assert stick.calls == []


async def test_play_youtube_still_plays_when_wake_fails(stick):
    stick.set("GET", "/api/tv/adb", ADB_UP)
    stick.set("POST", "/api/tv/wake", ToolError("TV Hub 서버 오류 404"))
    stick.set("POST", "/api/talkback", ToolError("스피커 없음"))  # 말하기가 실패해도 하던 일은 계속한다
    assert "SmartTube" in await m.tv_play_youtube(YT_URL)
    assert stick.called("POST", "/api/tv/adb/open")


@pytest.fixture
def yt(stick):
    stick.set("GET", "/api/devices", [TV, SPEAKER])
    stick.set("GET", "/api/youtube/search", [{"title": "뽀로로", "channel": "뽀로로TV", "url": YT_URL, "seconds": 120}])
    stick.set("POST", "/api/sp1/play_url", {"ok": True})
    return stick


async def test_youtube_play_on_tv_with_adb(yt):
    yt.set("GET", "/api/tv/adb", ADB_UP)
    t = await m.youtube_play("뽀로로", device="거실")
    assert yt.called("POST", "/api/tv/adb/open") and not yt.called("POST", "/api/tv/app")
    assert yt.called("POST", "/api/tv/wake") and yt.called("POST", "/api/talkback")
    assert "뽀로로" in t and YT_URL in t


async def test_youtube_play_on_tv_without_adb(yt):
    yt.set("GET", "/api/tv/adb", ADB_NOT_USED)
    await m.youtube_play("뽀로로", device="거실")
    assert yt.called("POST", "/api/tv/app") and not yt.called("POST", "/api/tv/adb/open")


async def test_youtube_play_on_speaker_does_not_touch_tv(yt):
    await m.youtube_play("뽀로로", device="스피커")
    assert yt.called("POST", "/api/sp1/play_url")
    assert not yt.called("POST", "/api/tv/wake")
    assert not any(p.startswith("/api/tv") for p in yt.paths())


async def test_youtube_play_nothing_found(yt):
    yt.set("GET", "/api/youtube/search", [])
    with pytest.raises(ToolError):
        await m.youtube_play("없는영상", device="거실")


# ---------------------------------------------------------------- tv_debug_use

async def test_tv_debug_use_reports_and_switches(fake):
    fake.set("GET", "/api/tv/adb", ADB_NOT_USED)
    assert "쓰지 않는다" in await m.tv_debug_use()
    fake.set("POST", "/api/tv/adb/use", lambda body: {**ADB_UP, "use": body["use"]} if body["use"] else ADB_NOT_USED)
    assert "쓰지 않는다" in await m.tv_debug_use(False)
    on = await m.tv_debug_use(True)
    assert "쓴다" in on and "붙어 있다" in on
    assert [b for mm, p, b in fake.calls if p == "/api/tv/adb/use"] == [{"use": False}, {"use": True}]


async def test_tv_debug_use_enabled_but_not_connected_gives_reason(fake):
    fake.set("GET", "/api/tv/adb", ADB_DOWN)
    t = await m.tv_debug_use()
    assert "붙어 있지 않다" in t and "무선 디버깅" in t


# ---------------------------------------------------------------- tv_now

def now_payload(**kw):
    base = {"t": "2026-12-14T20:00:00+09:00", "screen": "켜짐", "source": "stick", "app": "com.google.android.youtube.tv",
            "name": "유튜브", "title": "뽀로로", "state": "PLAYING", "adb": True, "unknown": [], "last_opened": None}
    return {**base, **kw}


async def test_tv_now_with_adb(fake):
    fake.set("GET", "/api/watch/now", now_payload())
    t = await m.tv_now()
    assert "유튜브" in t and "PLAYING" in t and "뽀로로" in t
    assert "모르는 것" not in t and "꺼져 있다" not in t


@pytest.mark.parametrize("st, word", [(ADB_DOWN, "무선 디버깅"), (ADB_NOT_USED, "쓰지 않")])
async def test_tv_now_without_adb_lists_unknowns_and_suggests_screenshot(fake, st, word):
    fake.set("GET", "/api/tv/adb", st)  # 옛 판은 이것을 안 부르고 새 판은 까닭을 알리려고 부른다. 어느 쪽이든 된다
    fake.set("GET", "/api/watch/now", now_payload(app=None, name="Google TV 스틱", title=None, state=None, adb=False,
                                                  unknown=["앱(무선 디버깅이 꺼져 있다)", "제목"],
                                                  last_opened={"t": "2026-12-14T19:50:00+09:00", "title": "타요"}))
    t = await m.tv_now()
    assert "Google TV 스틱" in t and "모르는 것" in t and "무선 디버깅" in t
    assert "lg_screenshot" in t  # 제목을 모를 때 화면으로 읽는 길
    assert "타요" in t  # 서버가 마지막으로 튼 것은 단서로 알려 준다
    assert "디버그 모드" in t.splitlines()[-1] or word in t.splitlines()[-1]


async def test_tv_now_screen_off_and_other_input(fake):
    fake.set("GET", "/api/tv/adb", ADB_DOWN)
    fake.set("GET", "/api/watch/now", now_payload(screen="꺼짐", source=None, app=None, name=None, title=None, adb=False))
    assert "꺼짐" in await m.tv_now()
    fake.set("GET", "/api/watch/now", now_payload(source="input", app="com.webos.app.hdmi3", name="셋톱", title=None, state=None, adb=False))
    t = await m.tv_now()
    assert "셋톱" in t and "다른 입력" in t
    assert "디버그 모드" not in t and "무선 디버깅" not in t  # 스틱이 아니면 디버그 모드와 상관없다


# ---------------------------------------------------------------- tv_watch_log

LOG = {"day": "2026-12-14", "recorded": {"first": "2026-12-14T18:00:00+09:00", "last": "2026-12-14T21:00:00+09:00"},
       "screen_seconds": 10800,
       "apps": [{"name": "유튜브", "source": "stick", "seconds": 5400, "played": 3600, "adb_seconds": 2700},
                {"name": "넷플릭스", "source": "stick", "seconds": 1800, "played": 0, "adb_seconds": 1800},
                {"name": "셋톱", "source": "input", "seconds": 600, "played": 0, "adb_seconds": 0}],
       "titles": [{"title": "뽀로로", "app": "유튜브", "seconds": 900, "first": "18:10"}],
       "opened": [{"t": "2026-12-14T18:09:00+09:00", "title": "뽀로로"}], "segments": []}


async def test_tv_watch_log_text(fake):
    fake.set("GET", "/api/watch/log", LOG)
    t = await m.tv_watch_log()
    assert "2026-12-14" in t and "3시간" in t
    assert "유튜브: 1시간 30분" in t and "재생 1시간" in t
    assert "뽀로로" in t and "서버가 튼 것" in t
    yt_line = next(x for x in t.splitlines() if "유튜브:" in x)
    assert "디버그 모드" in yt_line  # 일부 구간만 ADB 가 있었다
    assert "디버그 모드" not in next(x for x in t.splitlines() if "넷플릭스:" in x)  # 전부 ADB 로 센 것
    assert "디버그 모드" not in next(x for x in t.splitlines() if "셋톱" in x)  # 스틱이 아니면 해당 없음


async def test_tv_watch_log_passes_day_and_handles_empty(fake):
    fake.set("GET", "/api/watch/log", {"day": "2026-12-01", "recorded": None, "screen_seconds": 0, "apps": [], "titles": [], "opened": [], "segments": []})
    assert "기록이 없다" in await m.tv_watch_log("2026-12-01")
    assert fake.calls[-1][1] == "/api/watch/log?day=2026-12-01"
    await m.tv_watch_log()
    assert fake.calls[-1][1] == "/api/watch/log"


async def test_tv_watch_log_bad_day_error_comes_from_server(fake):
    fake.set("GET", "/api/watch/log", ToolError("TV Hub 서버 오류 400: day 는 YYYY-MM-DD 로 쓴다."))
    with pytest.raises(ToolError) as e:
        await m.tv_watch_log("어제")
    assert "400" in str(e.value)
