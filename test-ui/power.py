"""거실 화면 전원: Google TV 스틱과 그 뒤의 LG TV 본체를 함께 본다.

스틱이 깨어 있어도 TV 본체가 꺼져 있으면 화면이 안 나온다. LG TV 는 꺼진 지 오래되면 네트워크에서 내려가
Wake-on-LAN 이 안 먹는다(2026-12-13 실측). 그때도 스틱이 HDMI-CEC 로 보내는 「원터치 플레이」는 TV 를 켠다
(같은 날 실측: 신호 뒤 8초에 TV 가 네트워크에 나타남). 그래서 켤 때는 CEC 를 먼저 쓰고 Wake-on-LAN 을 같이 보낸다.
"""
from __future__ import annotations

import re
import socket
import time

from fastapi import APIRouter
from pydantic import BaseModel

import lg as lgmod
import tv as tvmod
from tv_adb import adb

router = APIRouter()
CEC_POWER = {0: "켜짐", 1: "대기", 2: "켜지는 중", 3: "꺼지는 중"}


def lg_reachable(timeout: float = 0.4) -> bool:
    """LG TV 의 webOS 포트(3000)가 열려 있으면 본체가 켜져 있다."""
    if not lgmod.lg.host:
        return False
    try:
        with socket.create_connection((lgmod.lg.host, 3000), timeout=timeout):
            return True
    except OSError:
        return False


def adb_ok() -> bool:
    try:
        return adb.connect(tvmod.tv.host or tvmod.tv.find_host())
    except Exception:
        return False


def state() -> dict:
    """스틱이 깨어 있는지, CEC 설정, 스틱이 아는 TV 전원, LG 본체가 네트워크에 있는지."""
    out: dict = {"stick_awake": None, "cec": None, "tv_on": lg_reachable(), "adb": adb_ok()}
    r = tvmod.tv.remote
    if r is not None and r.is_on is not None:
        out["stick_awake"] = bool(r.is_on)
    text = ""
    if out["adb"]:
        try:
            text = adb.shell("dumpsys power | grep -m1 mWakefulness=; dumpsys hdmi_control", timeout=8)
        except Exception:  # 확인한 뒤 읽는 사이에 끊겼다. 없는 것으로 보고 리모컨 쪽 답을 쓴다
            out["adb"] = False
    if out["adb"]:
        if m := re.search(r"mWakefulness=(\w+)", text):
            out["stick_awake"] = m.group(1) == "Awake"

        def setting(name: str) -> str | None:
            m = re.search(rf"{name} \(\w+\): (\S+)", text)
            return m.group(1) if m else None

        tv_line = re.search(r"logical_address: 0x00 .*?power_status: (-?\d+)", text)
        out["cec"] = {
            "enabled": setting("hdmi_cec_enabled") == "1",
            "wake_tv_on_play": setting("tv_wake_on_one_touch_play") == "1",  # 스틱이 켜질 때 TV 도 켠다
            "power_control_mode": setting("power_control_mode"),  # none 이면 스틱을 꺼도 TV 는 안 꺼진다
            "tv_power": CEC_POWER.get(int(tv_line.group(1)), "모름") if tv_line else "모름",  # 스틱이 마지막으로 들은 값
        }
    out["ready"] = bool(out["stick_awake"]) and out["tv_on"]
    return out


@router.get("/api/tv/screen")
def screen_state():
    return state()


class Wake(BaseModel):
    wait: float = 0  # TV 본체가 켜질 때까지 기다릴 초. 0 이면 신호만 보내고 바로 돌아온다


@router.post("/api/tv/wake")
def wake(body: Wake):
    """스틱과 TV 본체가 둘 다 켜져 있게 한다. 이미 켜져 있으면 아무것도 보내지 않는다."""
    before = state()
    if before["ready"]:
        return {"ok": True, "sent": [], "before": before, "after": before}
    sent = []
    if before["adb"]:
        adb.shell("input keyevent KEYCODE_WAKEUP")  # 토글이 아니라 켜기만 한다
        sent.append("스틱 깨우기")
        if not before["tv_on"]:
            adb.raw("-s", adb.serial, "shell", "cmd hdmi_control onetouchplay", timeout=8)  # TV 응답을 기다리다 시간 초과로 끝나도 신호는 나간다
            sent.append("HDMI-CEC TV 켜기")
    elif before["stick_awake"] is False:
        tvmod.tv_send(tvmod.tv.ready().send_key_command, "POWER")  # 꺼진 것을 알 때만 보낸다(토글)
        sent.append("스틱 전원")
    if not before["tv_on"] and lgmod.lg.mac:
        lgmod.wake_on_lan(lgmod.lg.mac, lgmod.lg.host)
        sent.append("Wake-on-LAN")
    end = time.time() + body.wait
    while time.time() < end and not lg_reachable():
        time.sleep(0.5)
    return {"ok": True, "sent": sent, "before": before, "after": state() if body.wait else None}
