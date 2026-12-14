"""test-ui/tv_adb.py: dumpsys 파싱과 ADB 사용 스위치. 진짜 adb 는 부르지 않는다(conftest 가 막는다)."""
import json
import subprocess

import pytest
from fastapi import HTTPException

from conftest import NetworkAttempt


def test_clock():
    import tv_adb

    assert tv_adb.clock("01:02:03") == 3723
    assert tv_adb.clock("02:03") == 123
    assert tv_adb.clock("00:00") == 0
    assert tv_adb.clock("45") == 45


USAGE = '''Something before
In-memory daily stats
  Date=2026-12-14 timeRange="2026-12-13 19:00 - 2026-12-14 12:30"
    Package stats:
      package=com.netflix.ninja totalTimeUsed="00:05:00" lastTimeUsed="2026-12-14 09:10:11" totalTimeVisible="00:05:00" appLaunchCount=2
      package=com.google.android.youtube.tv totalTimeUsed="01:10:30" lastTimeUsed="2026-12-14 11:00:00" totalTimeVisible="x" appLaunchCount=7
      package=com.android.vending totalTimeUsed="00:00" lastTimeUsed="2026-12-14 01:00:00" appLaunchCount=1
      package=unknown.pkg.x totalTimeUsed="02:03" lastTimeUsed="2026-12-14 02:02:02" appLaunchCount=0
In-memory weekly stats
  Date=2026-12-08 timeRange="2026-12-08 00:00 - 2026-12-14 12:30"
      package=com.coupang.mobile.play totalTimeUsed="05:00:00" lastTimeUsed="2026-12-10 00:00:00" appLaunchCount=9
'''


def test_adb_usage_parses_daily_block_sorted(adbmod, monkeypatch):
    monkeypatch.setattr(adbmod.adb, "shell", lambda cmd, timeout=15: USAGE)
    u = adbmod.adb_usage()
    assert "2026-12-14 12:30" in u["range"]
    got = [(r["package"], r["seconds"], r["launches"]) for r in u["apps"]]
    assert got == [("com.google.android.youtube.tv", 4230, 7), ("com.netflix.ninja", 300, 2), ("unknown.pkg.x", 123, 0)]
    assert u["apps"][0]["name"] == "유튜브" and u["apps"][2]["name"] is None
    assert all(r["package"] != "com.coupang.mobile.play" for r in u["apps"])  # 주간 구간은 안 센다
    assert all(r["package"] != "com.android.vending" for r in u["apps"])  # 0초는 뺀다


def test_adb_usage_empty_output(adbmod, monkeypatch):
    monkeypatch.setattr(adbmod.adb, "shell", lambda cmd, timeout=15: "")
    assert adbmod.adb_usage() == {"range": None, "apps": []}


MEDIA = """MEDIA SESSIONS
  Sessions Stack
    package=com.google.android.youtube.tv
    state=PlaybackState {state=PLAYING, position=1234, buffered position=0}
    metadata: size=4, description=뽀로로 노래 모음, 뽀로로, null
    package=org.smarttube.stable
    state=PlaybackState {state=PLAYING, position=99}
    package=com.netflix.ninja
    state=PlaybackState {state=STOPPED, position=0}
    package=com.spotify.tv.android
    state=PlaybackState {state=NONE}
    metadata: size=2, description=null, null
"""


def fake_shell(media="", top=""):
    def shell(cmd, timeout=15):
        if "media_session" in cmd:
            return media
        if "topResumedActivity" in cmd:
            return top
        raise NetworkAttempt(cmd)

    return shell


def test_adb_now_session_with_title(adbmod, monkeypatch):
    top = "  topResumedActivity=ActivityRecord{1a2b u0 com.google.android.youtube.tv/com.google.android.apps.youtube.tv.activity.ShellActivity t45}"
    monkeypatch.setattr(adbmod.adb, "shell", fake_shell(MEDIA, top))
    n = adbmod.adb_now()
    assert n["app"] == "com.google.android.youtube.tv" and n["name"] == "유튜브"
    yt = next(s for s in n["playing"] if s["package"] == "com.google.android.youtube.tv")
    assert yt["state"] == "PLAYING" and yt["title"] == "뽀로로 노래 모음 · 뽀로로"


def test_adb_now_session_without_title_like_smarttube(adbmod, monkeypatch):
    top = "  topResumedActivity=ActivityRecord{1a2b u0 org.smarttube.stable/com.liskovsoft.smartyoutubetv2.tv.ui.main.SplashActivity t3}"
    monkeypatch.setattr(adbmod.adb, "shell", fake_shell(MEDIA, top))
    n = adbmod.adb_now()
    assert n["app"] == "org.smarttube.stable" and n["name"] == "SmartTube"
    st = next(s for s in n["playing"] if s["package"] == "org.smarttube.stable")
    assert st["state"] == "PLAYING" and st["title"] is None
    pk = {s["package"] for s in n["playing"]}
    assert "com.netflix.ninja" not in pk  # 멈춘 세션은 「재생 중」이 아니다
    assert "com.spotify.tv.android" not in pk  # 제목이 전부 null 이면 제목 없음


def test_adb_now_nothing_in_front(adbmod, monkeypatch):
    monkeypatch.setattr(adbmod.adb, "shell", fake_shell("", ""))
    assert adbmod.adb_now() == {"app": None, "name": None, "playing": []}


# ---------------------------------------------------------------- 사용 스위치

def test_load_use_defaults_to_true_and_reads_file(adbmod):
    assert adbmod.load_use() is True  # 파일이 없으면 쓴다
    adbmod.USE_FILE.write_text(json.dumps({"use": False}))
    assert adbmod.load_use() is False
    adbmod.USE_FILE.write_text("깨진 파일")
    assert adbmod.load_use() is True


def test_set_use_false_persists_and_connect_never_touches_adb(adbmod):
    # raw 와 find_port 는 conftest 가 부르면 실패하게 해 두었다
    adbmod.adb.set_use(False)
    assert json.loads(adbmod.USE_FILE.read_text()) == {"use": False}
    assert adbmod.adb.connect("192.0.2.11") is False
    assert adbmod.adb.error  # 이유가 있다
    assert adbmod.adb.alive() is False


def test_use_false_makes_ready_and_shell_fail_with_409(adbmod):
    adbmod.adb.set_use(False)
    with pytest.raises(HTTPException) as e:
        adbmod.adb.ready()
    assert e.value.status_code == 409
    with pytest.raises(HTTPException):
        adbmod.adb.shell("echo")


def test_use_false_survives_restart(adbmod):
    adbmod.adb.set_use(False)
    assert adbmod.Adb().use is False  # 서버를 다시 켰다
    adbmod.adb.set_use(True)
    assert adbmod.Adb().use is True


def test_connect_without_debugging_reports_how_to_enable(adbmod, monkeypatch):
    monkeypatch.setattr(adbmod, "find_port", lambda host, wait=2.0: None)
    assert adbmod.adb.connect("192.0.2.11") is False
    assert "무선 디버깅" in adbmod.adb.error
    assert adbmod.adb.connect(None) is False and adbmod.adb.error  # 주소를 모를 때


def test_connect_reuses_live_connection(adbmod, monkeypatch):
    adbmod.adb.serial = "192.0.2.11:40617"
    calls = []

    def raw(self, *a, **k):
        calls.append(a)
        return subprocess.CompletedProcess(a, 0, b"device\n", b"")

    monkeypatch.setattr(adbmod.Adb, "raw", raw)
    assert adbmod.adb.connect("192.0.2.11") is True
    assert calls == [("-s", "192.0.2.11:40617", "get-state")]  # 새로 찾지 않고 살아 있는지만 본다


def test_connect_finds_port_and_connects(adbmod, monkeypatch):
    monkeypatch.setattr(adbmod, "find_port", lambda host, wait=2.0: 41000)
    seen = []

    def raw(self, *a, **k):
        seen.append(a)
        if a[0] == "connect":
            return subprocess.CompletedProcess(a, 0, b"connected to x", b"")
        return subprocess.CompletedProcess(a, 0, b"device\n", b"")

    monkeypatch.setattr(adbmod.Adb, "raw", raw)
    assert adbmod.adb.connect("192.0.2.11") is True
    assert adbmod.adb.serial == "192.0.2.11:41000"
    assert seen[0] == ("connect", "192.0.2.11:41000")


@pytest.fixture
def stick_host(monkeypatch):
    """HTTP 시험에서 스틱 주소 찾기가 기기를 건드리지 않게."""
    import tv

    monkeypatch.setattr(tv.tv, "host", "192.0.2.11")


async def test_status_endpoint_reports_use(client, adbmod, stick_host, monkeypatch):
    monkeypatch.setattr(adbmod, "find_port", lambda host, wait=2.0: None)
    r = (await client.get("/api/tv/adb")).json()
    assert r["use"] is True and r["connected"] is False and "무선 디버깅" in r["error"]


async def test_use_endpoint_switches_off_and_status_follows(client, adbmod, stick_host):
    r = (await client.post("/api/tv/adb/use", json={"use": False})).json()
    assert r["use"] is False and r["connected"] is False and r["error"]
    assert (await client.get("/api/tv/adb")).json()["use"] is False
    assert json.loads(adbmod.USE_FILE.read_text())["use"] is False


async def test_adb_features_answer_409_when_use_is_off(client, adbmod, stick_host):
    await client.post("/api/tv/adb/use", json={"use": False})
    for path, body in (("/api/tv/adb/launch", {"package": "com.netflix.ninja"}),
                       ("/api/tv/adb/stop", {"package": "com.netflix.ninja"}),
                       ("/api/tv/adb/open", {"url": "https://youtu.be/abcdefghijk"})):
        r = await client.post(path, json=body)
        assert r.status_code == 409, path
    for path in ("/api/tv/adb/apps", "/api/tv/adb/now", "/api/tv/adb/usage"):
        assert (await client.get(path)).status_code == 409, path


async def test_input_validation_does_not_need_adb(client, adbmod, stick_host):
    assert (await client.post("/api/tv/adb/launch", json={"package": "not a package"})).status_code == 400
    assert (await client.post("/api/tv/adb/open", json={"url": "https://x.y/a;ls"})).status_code == 400
    assert (await client.post("/api/tv/adb/block", json={"package": "com.android.vending"})).status_code == 400  # 막으면 TV 를 못 쓴다
