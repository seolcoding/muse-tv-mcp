"""모든 테스트의 공통 준비. 네트워크, adb, 하위 프로세스는 막고, 파일은 임시 폴더로 돌린다."""
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "test-ui"), str(ROOT / "mcp")]
os.environ["TVHUB_LG"] = "1"  # LG 도구까지 등록돼야 도구 수를 센다
os.environ["PORT"] = "59999"  # 진짜 서버(8765)의 설정·기록 파일 이름과 겹치지 않게
os.environ["TVHUB_URL"] = "http://127.0.0.1:1"  # 실수로 진짜 api() 가 불려도 8765 로는 안 간다

# tv_adb 는 import 하면 1분마다 한도를 집행하는 스레드를 띄운다(실제 adb 를 부를 수 있다). 시험에서는 띄우지 않는다.
_start = threading.Thread.start


def _start_unless_limits(self):
    if getattr(self, "_target", None) is not None and self._target.__name__ == "limits_loop":
        return
    _start(self)


threading.Thread.start = _start_unless_limits


class NetworkAttempt(AssertionError):
    pass


@pytest.fixture(autouse=True)
def no_real_world(monkeypatch):
    """소켓 연결, 하위 프로세스(adb, tailscale, uv)를 부르면 바로 실패시킨다."""
    def boom(*a, **k):
        raise NetworkAttempt(f"시험이 바깥으로 나가려 했다: {a[:2]!r}")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(subprocess, "run", boom)


@pytest.fixture
def adbmod(monkeypatch, tmp_path):
    """tv_adb: 설정 파일은 임시 폴더, 진짜 adb 는 못 부르게, 상태는 매번 새로."""
    import tv_adb

    monkeypatch.setattr(tv_adb, "USE_FILE", tmp_path / "adb_use.json")
    monkeypatch.setattr(tv_adb, "LIMITS", tmp_path / "tv_limits.json")

    def no_raw(*a, **k):
        raise NetworkAttempt(f"adb 를 부르려 했다: {a!r}")

    monkeypatch.setattr(tv_adb.Adb, "raw", no_raw)
    monkeypatch.setattr(tv_adb, "find_port", lambda *a, **k: (_ for _ in ()).throw(NetworkAttempt("mDNS")))
    monkeypatch.setattr(tv_adb.adb, "use", True)
    monkeypatch.setattr(tv_adb.adb, "serial", None)
    monkeypatch.setattr(tv_adb.adb, "error", None)
    return tv_adb


@pytest.fixture
async def client():
    """서버 앱(server.app)을 네트워크 없이 부르는 클라이언트. lifespan 은 돌리지 않는다(기기에 붙지 않게)."""
    import httpx
    import server

    transport = httpx.ASGITransport(app=server.app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
