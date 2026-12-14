"""시청 기록(test-ui/watch.py): 기록 규칙, 하루 요약, ADB 가 있을 때와 없을 때의 snapshot."""
from datetime import datetime, timedelta, timezone

import pytest

import watch

KST = timezone(timedelta(hours=9))
YT = "com.google.android.youtube.tv"
LAUNCHER = "com.google.android.apps.tv.launcherx"


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self):
        return self.t

    def at(self, h, m, s=0, day=14):
        self.t = datetime(2026, 12, day, h, m, s, tzinfo=KST)
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = Clock(datetime(2026, 12, 14, 20, 0, 0, tzinfo=KST))
    monkeypatch.setattr(watch, "now", c)
    return c


@pytest.fixture
def log(monkeypatch, tmp_path, clock):
    monkeypatch.setattr(watch, "DIR", tmp_path / "watch")
    lg = watch.Log()
    monkeypatch.setattr(watch, "log", lg)
    return lg


def sample(clock, h, m, s=0, *, screen="켜짐", source="stick", app=YT, name="유튜브", title=None, state=None, adb=True, day=14):
    t = clock.at(h, m, s, day)
    return {"t": t.isoformat(timespec="seconds"), "screen": screen, "source": source, "app": app, "name": name,
            "title": title, "state": state, "adb": adb, "unknown": []}


def feed(log, clock, h, m, minutes, **kw):
    """서버가 30초마다 보는 것처럼 minutes 분 동안 표본을 넣는다. (h:m 부터 h:m+minutes 까지, 양 끝 포함)"""
    start = datetime(2026, 12, 14, h, m, tzinfo=KST)
    for i in range(minutes * 60 // watch.EVERY + 1):
        t = start + timedelta(seconds=i * watch.EVERY)
        log.add(sample(clock, t.hour, t.minute, t.second, **kw))


# ---------------------------------------------------------------- Log.add

def test_same_thing_extends_one_segment(log, clock):
    for m in (0, 1, 2):
        log.add(sample(clock, 20, m, title="뽀로로"))
    segs = log.today()["segments"]
    assert len(segs) == 1
    assert segs[0]["start"].endswith("20:00:00+09:00") and segs[0]["end"].endswith("20:02:00+09:00")


def test_changed_app_or_title_opens_new_segment(log, clock):
    log.add(sample(clock, 20, 0, title="뽀로로"))
    log.add(sample(clock, 20, 0, 30, title="타요"))  # 제목이 바뀜
    log.add(sample(clock, 20, 1, app="com.netflix.ninja", name="넷플릭스"))  # 앱이 바뀜
    assert [s["title"] for s in log.today()["segments"]] == ["뽀로로", "타요", None]
    assert log.today()["segments"][2]["name"] == "넷플릭스"


def test_screen_off_writes_nothing(log, clock):
    log.add(sample(clock, 20, 0, screen="꺼짐"))
    log.add(sample(clock, 20, 1, screen="모름"))
    assert log.today()["segments"] == []
    assert not (watch.DIR / "2026-12-14.json").exists()


def test_gap_longer_than_GAP_starts_new_segment(log, clock):
    log.add(sample(clock, 20, 0, title="a"))
    log.add(sample(clock, 20, 1, 30, title="a"))  # 정확히 GAP(90초) 뒤는 이어진다
    assert len(log.today()["segments"]) == 1
    log.add(sample(clock, 20, 3, 1, title="a"))  # 마지막 기록에서 GAP 보다 오래 비었다(서버가 꺼져 있었다)
    segs = log.today()["segments"]
    assert len(segs) == 2
    assert segs[1]["start"] == segs[1]["end"] and segs[1]["start"].endswith("20:03:01+09:00")


def test_played_counts_only_while_PLAYING(log, clock):
    log.add(sample(clock, 20, 0, title="a", state="PLAYING"))  # 첫 표본은 구간만 연다
    log.add(sample(clock, 20, 0, 30, title="a", state="PLAYING"))
    log.add(sample(clock, 20, 1, title="a", state="PAUSED"))
    log.add(sample(clock, 20, 1, 30, title="a", state="PLAYING"))
    seg = log.today()["segments"][0]
    assert seg["played"] == 60
    assert watch.seconds(seg) == 90


def test_no_state_means_no_played_time(log, clock):
    for sec in (0, 30):
        log.add(sample(clock, 20, 0, sec, adb=False, title=None, state=None))
    log.add(sample(clock, 20, 1, adb=False, title=None, state=None))
    assert log.today()["segments"][0]["played"] == 0


def test_midnight_splits_day_files(log, clock):
    log.add(sample(clock, 23, 59, 40, title="a"))
    log.add(sample(clock, 0, 0, 10, title="a", day=15))  # 같은 것이 이어졌지만 날이 바뀜
    assert (watch.DIR / "2026-12-14.json").exists() and (watch.DIR / "2026-12-15.json").exists()
    assert len(log.read("2026-12-14")["segments"]) == 1
    day2 = log.read("2026-12-15")["segments"]
    assert len(day2) == 1 and day2[0]["start"].startswith("2026-12-15")


def test_log_survives_restart(log, clock, monkeypatch):
    log.add(sample(clock, 20, 0, title="a"))
    again = watch.Log()  # 서버를 다시 켠 것
    assert len(again.today()["segments"]) == 1


# ---------------------------------------------------------------- summary

def test_summary_excludes_idle_screens_and_totals_titles(log, clock):
    feed(log, clock, 20, 0, 10, title="뽀로로")  # 유튜브 10분
    feed(log, clock, 20, 10, 2, app=LAUNCHER, name="홈 화면", title=None)
    feed(log, clock, 20, 12, 1, app="com.google.android.apps.tv.dreamx", name="화면 보호기", title=None)
    feed(log, clock, 20, 13, 1, app=None, name="스틱 대기", adb=False, title=None)
    s = watch.summary("2026-12-14")
    assert [a["name"] for a in s["apps"]] == ["유튜브"]
    assert s["apps"][0]["seconds"] == 600
    assert s["screen_seconds"] > 600  # 화면이 켜져 있던 전체는 홈 화면도 센다
    assert s["titles"] == [{"title": "뽀로로", "app": "유튜브", "seconds": 600, "first": "20:00"}]
    assert s["recorded"]["first"].startswith("2026-12-14T20:00")


def test_summary_marks_apps_with_adb_off_stretch(log, clock):
    feed(log, clock, 20, 0, 5, title="a", adb=True)  # ADB 켜짐 5분
    feed(log, clock, 20, 5, 3, title=None, adb=False)  # 같은 앱 이름인데 ADB 가 꺼졌다. 앞 구간 끝(20:05)과 이어 붙지 않게 제목이 다르다
    app = watch.summary("2026-12-14")["apps"][0]
    assert app["seconds"] == 300 + 180
    assert app["adb_seconds"] == 300 < app["seconds"]


def test_summary_of_empty_day(log, clock):
    s = watch.summary("2026-01-01")
    assert s["recorded"] is None and s["apps"] == [] and s["screen_seconds"] == 0


def test_summary_past_day_reads_its_file(log, clock):
    feed(log, clock, 20, 0, 1, title="a")
    clock.at(9, 0, day=15)
    assert watch.summary("2026-12-14")["screen_seconds"] == 60
    assert watch.summary("2026-12-15")["screen_seconds"] == 0


# ---------------------------------------------------------------- snapshot

@pytest.fixture
def fake(monkeypatch, clock):
    """snapshot 이 기대는 것을 모두 가짜로. calls 에 부른 것이 쌓인다."""
    calls: list[str] = []
    st = {
        "lg": {"known": True, "on": True, "app": "com.webos.app.hdmi1", "name": "HDMI1", "is_input": True, "is_stick": True},
        "adb_ok": True,
        "by_adb": {"app": YT, "name": "유튜브", "title": "뽀로로", "state": "PLAYING"},
        "by_remote": {"app": None, "name": None, "title": None, "state": None, "asleep": False},
        "reachable": False,
    }
    monkeypatch.setattr(watch, "lg_view", lambda: st["lg"])
    monkeypatch.setattr(watch.powermod, "adb_ok", lambda: calls.append("adb_ok") or st["adb_ok"])
    monkeypatch.setattr(watch.powermod, "lg_reachable", lambda *a, **k: st["reachable"])
    monkeypatch.setattr(watch, "stick_by_adb", lambda: calls.append("by_adb") or dict(st["by_adb"]))
    monkeypatch.setattr(watch, "stick_by_remote", lambda: calls.append("by_remote") or dict(st["by_remote"]))
    st["calls"] = calls
    return st


async def test_snapshot_tv_off(fake):
    fake["lg"] = {"known": True, "on": False, "app": "", "name": None, "is_input": False, "is_stick": False}
    s = await watch.snapshot()
    assert s["screen"] == "꺼짐"
    assert fake["calls"] == []  # 꺼져 있으면 스틱에 묻지 않는다


async def test_snapshot_lg_unreachable_means_off(fake):
    fake["lg"] = {"known": False}
    fake["reachable"] = False
    s = await watch.snapshot()
    assert s["screen"] == "꺼짐" and any("LG" in u for u in s["unknown"])
    fake["reachable"] = True
    fake["lg"] = {"known": False}
    assert (await watch.snapshot())["screen"] == "켜짐"  # 입력은 몰라도 켜져 있다는 것은 안다


async def test_snapshot_lg_builtin_app(fake):
    fake["lg"] = {"known": True, "on": True, "app": "netflix", "name": "Netflix", "is_input": False, "is_stick": False}
    s = await watch.snapshot()
    assert (s["screen"], s["source"], s["app"], s["name"]) == ("켜짐", "lg", "netflix", "Netflix")
    assert s["adb"] is False and "제목" in " ".join(s["unknown"])
    assert fake["calls"] == []


async def test_snapshot_non_stick_input(fake):
    fake["lg"] = {"known": True, "on": True, "app": "com.webos.app.hdmi3", "name": "셋톱", "is_input": True, "is_stick": False}
    s = await watch.snapshot()
    assert s["source"] == "input" and s["name"] == "셋톱" and s["adb"] is False
    assert fake["calls"] == []  # 스틱이 아닌 입력에서는 스틱 상태를 읽지 않는다


async def test_snapshot_stick_with_adb_and_title(fake):
    s = await watch.snapshot()
    assert (s["source"], s["adb"], s["app"], s["name"], s["title"], s["state"]) == ("stick", True, YT, "유튜브", "뽀로로", "PLAYING")
    assert s["unknown"] == []
    assert "by_remote" not in fake["calls"]


async def test_snapshot_stick_with_adb_no_title(fake):
    fake["by_adb"] = {"app": "org.smarttube.stable", "name": "SmartTube", "title": None, "state": "PLAYING"}
    s = await watch.snapshot()
    assert s["adb"] is True and s["title"] is None and s["name"] == "SmartTube"
    assert any("제목" in u for u in s["unknown"])


async def test_snapshot_stick_with_adb_on_home_screen_needs_no_title(fake):
    fake["by_adb"] = {"app": LAUNCHER, "name": "홈 화면", "title": None, "state": None}
    assert (await watch.snapshot())["unknown"] == []


async def test_snapshot_stick_without_adb_does_not_know_the_app(fake):
    fake["adb_ok"] = False
    s = await watch.snapshot()
    assert s["source"] == "stick" and s["adb"] is False and s["app"] is None
    assert s["name"] == "Google TV 스틱"
    joined = " ".join(s["unknown"])
    assert "앱" in joined and "제목" in joined and "무선 디버깅" in joined
    assert "by_adb" not in fake["calls"]


async def test_snapshot_without_adb_keeps_cast_title_and_remote_app(fake):
    fake["adb_ok"] = False
    fake["by_remote"] = {"app": YT, "name": "유튜브", "title": "Cast 로 보낸 것", "state": "PLAYING", "asleep": False}
    s = await watch.snapshot()
    assert (s["name"], s["title"], s["state"], s["adb"]) == ("유튜브", "Cast 로 보낸 것", "PLAYING", False)
    assert s["unknown"] == []
    fake["by_remote"] = {"app": YT, "name": "유튜브", "title": None, "state": None, "asleep": False}
    s = await watch.snapshot()
    assert s["app"] == YT and any("제목" in u for u in s["unknown"])


async def test_snapshot_asleep_stick_is_standby(fake):
    fake["adb_ok"] = False
    fake["by_remote"] = {"app": YT, "name": "유튜브", "title": None, "state": None, "asleep": True}
    s = await watch.snapshot()
    assert s["name"] == "스틱 대기" and s["app"] is None


async def test_snapshot_use_adb_false_ignores_a_connected_adb(fake):
    s = await watch.snapshot(use_adb=False)
    assert s["adb"] is False and s["app"] is None
    assert "by_adb" not in fake["calls"] and "adb_ok" not in fake["calls"]
    assert "by_remote" in fake["calls"]


# ---------------------------------------------------------------- lg_view, stick_by_*

def test_lg_view_detects_stick_input_by_name(monkeypatch):
    desc = {"state": "연결됨", "is_on": True, "current_app_id": "com.webos.app.hdmi2", "current_app": "Chromecast", "input": "com.webos.app.hdmi2", "input_label": "Chromecast"}
    monkeypatch.setattr(watch.lgmod.lg, "describe", lambda: desc)
    v = watch.lg_view()
    assert v["known"] and v["on"] and v["is_input"] and v["is_stick"]
    monkeypatch.setitem(desc, "input_label", "셋톱박스")
    assert watch.lg_view()["is_stick"] is False
    monkeypatch.setitem(desc, "input", None)  # 내장 앱
    v = watch.lg_view()
    assert v["is_input"] is False and v["is_stick"] is False


def test_lg_view_unknown_when_not_connected(monkeypatch):
    monkeypatch.setattr(watch.lgmod.lg, "describe", lambda: {"state": "연결 안 됨"})
    assert watch.lg_view() == {"known": False}


def test_stick_by_adb_names_idle_apps(monkeypatch):
    monkeypatch.setattr(watch.tv_adb, "adb_now", lambda: {"app": LAUNCHER, "name": None, "playing": []})
    s = watch.stick_by_adb()
    assert s["name"] == "홈 화면" and s["title"] is None
    monkeypatch.setattr(watch.tv_adb, "adb_now", lambda: {"app": YT, "name": "유튜브", "playing": [
        {"package": "other", "state": "PLAYING", "title": "x"}, {"package": YT, "state": "PAUSED", "title": "y"}]})
    s = watch.stick_by_adb()
    assert (s["title"], s["state"]) == ("y", "PAUSED")  # 앞에 있는 앱의 세션만 본다


def test_stick_by_remote_hides_remote_service_name(monkeypatch):
    class R:
        current_app = watch.NOT_AN_APP
        is_on = True

    monkeypatch.setattr(watch.tvmod.tv, "remote", R())
    monkeypatch.setattr(watch.tvmod.tv, "state", "연결됨")
    monkeypatch.setattr(watch, "cast_title", lambda: None)
    s = watch.stick_by_remote()
    assert s["app"] is None and s["asleep"] is False
    R.is_on = False
    assert watch.stick_by_remote()["asleep"] is True


# ---------------------------------------------------------------- HTTP

async def test_log_endpoint_rejects_bad_day(client):
    for bad in ("잘못된값", "2026-13-45", "../../etc", "20261214"):
        r = await client.get("/api/watch/log", params={"day": bad})
        assert r.status_code == 400, bad


async def test_log_endpoint_good_day(client, log):
    r = await client.get("/api/watch/log", params={"day": "2026-01-01"})
    assert r.status_code == 200 and r.json()["recorded"] is None
    assert (await client.get("/api/watch/log")).json()["day"] == "2026-12-14"  # 비우면 오늘


async def test_now_endpoint_passes_adb_flag(client, log, fake):
    r = (await client.get("/api/watch/now")).json()
    assert r["adb"] is True and r["title"] == "뽀로로" and r["last_opened"] is None
    r = (await client.get("/api/watch/now", params={"adb": "false"})).json()
    assert r["adb"] is False


async def test_opened_is_recorded_and_returned(client, log, fake):
    assert (await client.post("/api/watch/opened", json={"title": "영상", "url": "https://youtu.be/x"})).json() == {"ok": True}
    r = (await client.get("/api/watch/now")).json()
    assert r["last_opened"]["title"] == "영상"
    assert watch.summary("2026-12-14")["opened"][0]["url"] == "https://youtu.be/x"
