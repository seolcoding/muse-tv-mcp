# Muse TV MCP 서버

집 안 기기(Nest Audio 스피커, Google TV 스틱)를 AI 에이전트가 말로 조작하도록, `test-ui` 의 HTTP API 를 MCP 도구로 감싼 stdio 서버다. 파일 하나(`tvhub_mcp.py`)이고 의존성은 파일 머리의 인라인 선언(`mcp>=2`, `httpx`)이 풀어 준다.

## 실행

MCP 서버는 클라이언트(AI 앱)가 띄운다. 이것 하나만 등록하면 된다. 기기 쪽 HTTP 서버(`test-ui/server.py`, 이 맥에서만 열리는 http://127.0.0.1:8765)는 꺼져 있으면 MCP 서버가 첫 도구 호출 때 스스로 띄우고, 이미 떠 있으면 그것을 쓴다. 스스로 띄운 서버는 MCP 서버가 끝난 뒤에도 남고, 기록은 임시 폴더의 `tvhub-server-<포트>.log` 에 쌓인다.

손으로 시험하려면:

```
uv run mcp/tvhub_mcp.py
```

- `TVHUB_URL`: HTTP 서버 주소(기본 `http://127.0.0.1:8765`). 이 맥의 주소일 때만 스스로 띄운다.
- `TVHUB_LG=1`: LG TV 도구도 내놓는다.

## HTTP 로 띄워 테일넷의 다른 기기에서 쓰기

기본은 stdio 다. 다른 기기의 AI 앱(예: 테일넷에 들어온 뮤즈)에서 쓰려면 Streamable HTTP 로 띄운다.

```
uv run mcp/tvhub_mcp.py http
```

- 주소는 `http://127.0.0.1:8766/mcp` 다. 이 맥에만 열리고 바깥에 직접 열지 않는다. 포트는 `TVHUB_MCP_PORT` 로 바꾼다. 인자 대신 `TVHUB_MCP=http` 로도 고른다.
- 테일넷에는 Tailscale 이 이 포트를 HTTPS 로 내준다. 이 맥에서 한 번 실행한다(tailscale 1.94 문법, 테일넷에 MagicDNS 와 HTTPS 인증서가 켜져 있어야 한다).

```
tailscale serve --bg --https=443 http://127.0.0.1:8766
```

- 이 MCP 서버는 모르는 Host 헤더를 421 로 거부한다(DNS rebinding 보호). 테일넷 이름으로 들어오는 요청을 받으려면 그 이름을 `TVHUB_MCP_HOSTS` 에 적고 띄운다. 여러 개면 쉼표로 나눈다.

```
TVHUB_MCP_HOSTS="<기기>.<테일넷>.ts.net" uv run mcp/tvhub_mcp.py http
```

- AI 앱에 넣을 주소: `https://<기기>.<테일넷>.ts.net/mcp` (443 이 아닌 포트로 열었으면 `https://<기기>.<테일넷>.ts.net:<포트>/mcp`). `<기기>.<테일넷>.ts.net` 은 `tailscale status` 나 `tailscale serve status` 에 나온다.
- 끄기: `tailscale serve reset`.
- 이 주소는 인증이 없다. 테일넷 안의 다른 기기도 이 주소로 스피커와 TV 를 조작할 수 있다. 막으려면 Tailscale ACL 에서 이 맥의 해당 포트를 뮤즈 기기에만 허용한다.

## 처음 설정

에이전트에게 「설정해 줘」라고 하거나 프롬프트 `first_setup`(처음 설정)을 고르면, 아래 도구로 한 단계씩 안내한다. 서버 instructions 에도 `setup_status` 부터 부르라고 적혀 있다.

| 도구 | 하는 일 | 부르는 HTTP API |
| --- | --- | --- |
| `setup_status` | 찾은 스피커·스틱, 리모컨 페어링, 디버그 모드 상태와 「다음에 할 일」 한 가지 | `GET /api/devices`, `GET /api/tv`, `GET /api/tv/adb` |
| `setup_rescan` | 기기를 다시 찾고 스틱 리모컨에 다시 붙기 | `POST /api/rescan`, `POST /api/tv/connect` |
| `setup_remote_pair` | 스틱 리모컨 페어링. 인자 없이 부르면 TV 에 코드가 뜨고, `code` 를 주면 끝낸다 | `POST /api/tv/pair/start`, `/pair/finish` |
| `setup_debug_mode` | 선택 단계. 인자 없이 부르면 TV 에서 누를 메뉴를 안내하고, `port`·`code` 를 주면 페어링한다 | `GET /api/tv/adb`, `POST /api/tv/adb/pair` |

순서는 기기 찾기 → 리모컨 페어링 → (선택) 디버그 모드다. 기기 주소는 네트워크에서 찾은 것을 쓴다.

## Claude Code 에 등록

```
claude mcp add --scope user muse-tv-mcp -- uv run <저장소>/mcp/tvhub_mcp.py
```

주소를 바꿀 때는 `-e TVHUB_URL=http://127.0.0.1:8765` 를 이름 앞에 붙인다(`claude mcp add -e TVHUB_URL=... tvhub -- uv run ...`). `--scope` 는 local(기본, 이 폴더에서만), user(모든 곳), project(`.mcp.json`) 중 고른다.

## 다른 MCP 클라이언트 설정(JSON)

```json
{
  "mcpServers": {
    "muse-tv-mcp": {
      "command": "uv",
      "args": ["run", "<저장소>/mcp/tvhub_mcp.py"],
      "env": { "TVHUB_URL": "http://127.0.0.1:8765" }
    }
  }
}
```

앱이 PATH 를 못 찾으면 `command` 를 `uv` 의 절대 경로로 쓴다.

## 도구

기기는 id 가 아니라 이름(「주방 스피커」, 「거실」)이나 종류(「스피커」, 「TV」)로 고른다. 못 찾으면 있는 기기 이름을 알려 준다.

| 도구 | 하는 일 | 부르는 HTTP API |
| --- | --- | --- |
| `list_devices` | 기기와 지금 상태(볼륨, 앱, 재생 중 제목, TV 전원) | `GET /api/devices`, `GET /api/tv` |
| `set_volume` | 볼륨을 0~100 으로 맞추거나(`relative` 면 더하고 뺌) | `POST /api/{dev}/volume` |
| `mute` | 음소거/해제 | `POST /api/{dev}/mute` |
| `play` | 주소(mp4, HLS `.m3u8`, DASH `.mpd`, 라디오), 유튜브 링크, 영상이 든 웹 페이지 주소, 라디오 방송국·즐겨찾기 이름 재생. `device` 가 TV 면 TV 에서 나온다. `enqueue` 면 대기열 끝에 붙임 | `POST /api/{dev}/play_url`, `/play_name` |
| `radio_search` | 라디오 방송국을 이름으로 찾기(방송국 표 + radio-browser.info) | `GET /api/radio/search` |
| `favorites` | 즐겨찾기 목록, 추가, 빼기 | `GET`/`POST /api/favorites`, `POST /api/favorites/remove` |
| `media_control` | 재생, 일시정지, 정지, 종료, 탐색, 앞으로, 뒤로, 다음, 이전 | `POST /api/{dev}/media`, `/quit`, `/seek` |
| `say` | 스피커로 문장 읽기(듣던 것이 있으면 읽은 뒤 복귀). `at`(HH:MM)이나 `in_minutes` 를 주면 예약 | `POST /api/{dev}/say` |
| `schedule` | 정한 시각에 재생·끄기·말하기·볼륨 예약, `daily` 면 매일 | `POST /api/{dev}/schedule` |
| `schedules` | 예약 목록, 취소 | `GET /api/schedules`, `POST /api/schedules/{id}/cancel` |
| `speaker_info` | 알람, 타이머, 블루투스, 야간 모드, 이퀄라이저, 그룹 읽기 | `GET /api/{dev}/overview` |

### Google TV 스틱 도구: 디버그 모드 없이 되는 것과 필요한 것

스틱 도구는 가는 길이 둘이다. 리모컨 프로토콜과 Cast(`/api/tv/...`, `/api/{dev}/...`)는 한 번 페어링해 두면 언제나 된다. ADB(`/api/tv/adb/...`)는 스틱의 설정 → 시스템 → 개발자 옵션 → 무선 디버깅이 켜져 있고 붙어 있어야 한다. TV 전원을 뽑았다 꽂으면 무선 디버깅이 꺼질 수 있다. 지금 붙어 있는지는 `list_devices` 의 「스틱 디버그 모드(ADB)」 줄에 나온다.

디버그 모드를 못 쓰는 때는 둘이다. **안 붙음**(스틱의 무선 디버깅이 꺼져 있거나 이 컴퓨터가 아직 페어링되지 않았다)과 **서버에서 쓰지 않음**(무선 디버깅이 켜져 있어도 서버가 쓰지 않게 해 두었다. 아래 「서버에서 꺼 두기」). 오류 글과 안내가 둘을 구분한다: 안 붙음이면 무선 디버깅을 켜라고, 쓰지 않음이면 `tv_debug_use(True)` 로 다시 쓰게 하라고 한다. 지금 어느 상태인지는 `list_devices`·`setup_status` 의 디버그 모드 줄에 나온다(연결됨 / 안 붙음 / 서버에서 쓰지 않음).

**디버그 모드 없이 동작**

| 도구 | 하는 일 | 부르는 API |
| --- | --- | --- |
| `tv_power` | 켜기/끄기. 켤 때는 스틱 전원 토글(꺼진 것을 알 때만)과 Wake-on-LAN | `POST /api/tv/wake`, `POST /api/tv/power` |
| `tv_press` | 리모컨 키를 순서대로(`"아래*3"` 처럼 반복 가능) | `POST /api/tv/key` |
| `tv_type` | 입력창에 글자 넣기 | `POST /api/tv/text` |
| `tv_open_app` | 유튜브, 넷플릭스, 넷플릭스 작품 번호, 딥링크(유튜브 영상 주소 등) 열기 | `POST /api/tv/app` |
| `tv_debug_use` | 서버가 디버그 모드를 쓸지 정하기·보기 | `GET`·`POST /api/tv/adb/use` |
| `play`, `set_volume`, `mute`, `media_control` | `device` 에 TV 를 주면 Cast 로 영상 보내기, Cast 볼륨, 재생 제어 | `/api/{dev}/...` |
| `youtube_play`(거실) | 찾아서 튼다. 디버그 모드가 없으면 기본 유튜브 앱으로(광고) 열고 까닭을 알려 준다 | `POST /api/tv/app` |
| `tv_now`, `tv_watch_log`, `tv_screen` | 디버그 모드가 없을 때의 답은 아래 표의 「꺼져 있을 때」 칸 | `GET /api/watch/now`, `/api/watch/log`, `/api/tv/screen` |

**디버그 모드 필요 또는 있으면 더 나은 것.** 「꺼져 있을 때」 칸은 안 붙음과 서버에서 쓰지 않음 모두 해당한다. 다른 점은 오류 글의 안내 한 줄뿐이다(켜는 법 / `tv_debug_use(True)`).

| 도구 | 하는 일 | 부르는 API | 꺼져 있을 때 |
| --- | --- | --- | --- |
| `tv_open_app` | 유튜브·넷플릭스가 아닌 앱을 이름이나 패키지로 열기 | `POST /api/tv/adb/launch` | 오류(까닭과 안내) |
| `tv_play_youtube` | 유튜브 영상을 SmartTube 로 광고 없이 재생 | `POST /api/tv/adb/open` | 기본 유튜브 앱으로 대신 열고(광고 나옴) 까닭을 알려 준다 |
| `youtube_play` | (거실) 위와 같은 길로 튼다 | `POST /api/tv/adb/open` | 같음 |
| `tv_now` | 스틱의 앱, 재생 상태, 앱이 알려 주는 제목 | `GET /api/watch/now` | TV 켜짐·입력·Cast 제목까지만. 스틱의 앱은 모른다고 까닭과 함께 말한다 |
| `tv_watch_log` | 앱별 시간, 실제 재생 시간, 본 제목 | `GET /api/watch/log` | 못 쓰던 동안은 앱을 구분하지 못한다고 표시한다 |
| `tv_screen` | 스틱·TV 본체 전원, HDMI-CEC 설정 | `GET /api/tv/screen` | 전원은 리모컨 값으로, CEC 는 읽지 못했다고 까닭과 함께 말한다 |
| `tv_apps` | 설치된 앱과 막힘 여부 | `GET /api/tv/adb/apps` | 오류 |
| `tv_usage` | 스틱이 센 앱별 사용 시간(구간은 스틱이 정한다. 자정 기준이 아니다) | `GET /api/tv/adb/usage` | 오류 |
| `tv_close_app` | 앱 강제 종료 | `POST /api/tv/adb/stop` | 오류 |
| `tv_block_app` | 자녀 제어: 앱 하나 막기·풀기 | `POST /api/tv/adb/block`, `/unblock` | 오류. 이미 막은 것은 막힌 채로 있고, 풀려면 다시 필요하다 |
| `tv_allow_only` | 자녀 제어: 허용 앱만 남기기, 빈 목록이면 모두 풀기 | `POST /api/tv/adb/allow-only` | 오류 |
| `tv_time_limit` | 자녀 제어: 앱별 하루 한도 | `GET`·`POST /api/tv/adb/limits` | 오류, 그리고 한도가 지켜지지 않는다고 알려 준다. 검사가 멈추므로 넘겨도 안 막히고, 막혀 있던 앱도 다음 날 안 풀린다. 다시 붙으면 이어진다 |
| `tv_install_apk` | 맥의 APK 파일 설치 | `POST /api/tv/adb/install` | 오류 |

### 서버에서 꺼 두기

스틱의 무선 디버깅은 켜 둔 채로 TV Hub 가 쓰지만 않게 할 수 있다. 디버그 모드 없이 어떻게 동작하는지 보거나, 가족이 쓰는 동안 앱 제어가 끼어들지 않게 할 때 쓴다. MCP 도구 `tv_debug_use(False)` 나 `POST /api/tv/adb/use {"use": false}` 로 끄고, `tv_debug_use(True)` 로 되돌린다. 인자 없이 부르면 지금 설정만 알려 준다. 설정은 서버(포트)마다 따로 `test-ui/adb_use-<포트>.json` 에 남아 서버를 다시 켜도 유지된다. 끄면 서버는 adb 를 부르지 않으므로 「디버그 모드 필요」 도구는 `서버에서 디버그 모드를 쓰지 않게 해 두었다` 오류를 내고, 유튜브는 기본 앱으로 열리며, 시청 기록은 앱을 구분하지 못하고, 하루 한도 검사는 건너뛴다. 이미 막아 둔 앱은 막힌 채로 남는다. 스틱의 무선 디버깅 자체를 끄는 것은 아니다.

### 시청 기록: 무엇을 얼마나 봤는지

서버가 떠 있는 동안 30초마다 거실 화면을 보고 적는다(`test-ui/watch.py`, 기록은 `test-ui/watch-<포트>/YYYY-MM-DD.json`). 하루는 자정에 나뉜다. 서버가 꺼져 있던 시간은 빠지고, 누가 봤는지는 모른다. 화면 갈무리는 저장하지 않는다.

| 아는 것 | 디버그 모드 켜짐 | 디버그 모드 꺼짐 |
| --- | --- | --- |
| TV 본체 켜짐, 입력(스틱·게임기·셋톱), LG 내장 앱 | LG TV 가 알려 준다 | 같음 |
| 스틱에서 앞에 있는 앱 | 정확히 | 모른다 |
| 재생 제목 | 기본 유튜브 앱은 나온다. SmartTube·넷플릭스는 안 나온다 | Cast 로 보낸 것만 |
| 실제 재생 시간 | 재생 상태로 센다 | 모른다(화면이 켜져 있던 시간만) |
| 화면 갈무리로 직접 보기 | `lg_screenshot` (HDMI 로 들어온 유튜브 영상이 찍힌다) | 같음 |

2026-12-14 실제 기기에서 확인한 것:
- 디버그 모드 켜짐: 기본 유튜브 앱은 제목과 채널이 나왔다. SmartTube 는 재생 상태만 나오고 제목이 비었다. 기록에 SmartTube 구간과 재생 시간이 쌓였다.
- 디버그 모드 꺼짐(`GET /api/watch/now?adb=0` 으로 ADB 를 쓰지 않게 하고 봄): 「켜짐, 스틱 입력, 앱 모름」이 나왔다. 리모컨 통로의 `current_app` 은 SmartTube 재생 중에도 `com.google.android.tv.remote.service` 나 빈 값이어서 쓰지 못한다.
- `lg_screenshot` 에 스틱의 유튜브 영상이 찍혔다. 스틱 쪽 갈무리(`/api/tv/adb/screen`)는 영상 자리가 검고 화면 위 글자만 찍힌다.
- `tv_usage` 의 집계 구간은 「12월 13일 오후 8:23 ~ 14일 오후 12:23」이었다. 자정 기준이 아니다. 하루 한도(`tv_time_limit`)는 아직 이 값으로 판정한다.
- 서버가 튼 영상(`youtube_play`, `tv_play_youtube`)은 제목이나 주소를 기록에 따로 적는다(`POST /api/watch/opened`). 앱이 제목을 안 알려 줄 때의 단서다.

확인하지 않은 것: 스틱의 무선 디버깅을 실제로 끈 상태, 자정을 넘기는 기록, 넷플릭스 등 보호된 영상의 `lg_screenshot`, 게임기·셋톱 입력과 LG 내장 앱의 기록.

### LG TV 도구 (기본으로는 내놓지 않는다)

환경 변수 `TVHUB_LG=1` 을 주고 실행했을 때만 `lg_*` 도구가 등록된다. 기본 도구는 스피커와 Google TV 스틱 것뿐이다.

LG TV 도구(`lg_`로 시작)는 `GET /api/lg` 로 연결 상태를 보고, 아니면 상태를 알려 주는 오류를 돌려준다.

| 도구 | 하는 일 | 부르는 HTTP API |
| --- | --- | --- |
| `lg_status` | 켜짐, 지금 앱·입력, 볼륨, 소리 출력, 입력 목록 | `GET /api/lg` |
| `lg_power` | 끄기, 켜기(Wake-on-LAN, 안 켜질 수 있음) | `POST /api/lg/power` |
| `lg_volume` | 볼륨 값, 한 칸 올림·내림, 음소거 | `POST /api/lg/volume`, `/volume_step`, `/mute` |
| `lg_input` | 입력을 이름 일부로 전환(「스위치」, 「HDMI2」) | `GET /api/lg/inputs`, `POST /api/lg/input` |
| `lg_apps` | 설치된 앱 목록 | `GET /api/lg/apps` |
| `lg_open_app` | 앱을 제목 일부나 한국어 별칭으로 열기 | `POST /api/lg/app` |
| `lg_press` | 리모컨 키를 순서대로(`"아래*3"`, 숫자 키 포함) | `POST /api/lg/buttons` |
| `lg_type` | 입력창에 글자(선택으로 엔터까지) | `POST /api/lg/text` |
| `lg_message` | 화면에 알림 글 | `POST /api/lg/toast` |
| `lg_screenshot` | 지금 화면을 이미지로. 키를 누르기 전후 확인용 | `GET /api/lg/screenshot` |
| `lg_youtube` | 유튜브 영상 주소나 id 를 바로 재생 | `POST /api/lg/youtube` |
| `lg_media` | 재생, 일시정지, 정지, 되감기, 빨리감기 | `POST /api/lg/media` |
| `lg_sound_output` | 소리 출력(TV 스피커, 광출력, ARC, 블루투스 등) | `POST /api/lg/sound_output` |
| `lg_screen` | 화면만 끄고 켜기(소리 유지) | `POST /api/lg/screen` |

Google TV 도구는 먼저 `GET /api/tv` 로 리모컨이 「연결됨」인지 본다. 아니면 상태를 알려 주는 오류를 돌려준다.

## 아직 없는 것

- LG 도구 중 화면·소리를 바꾸는 것(`lg_input`, `lg_open_app`, `lg_press`, `lg_type`, `lg_youtube`, `lg_sound_output`, `lg_screen`, `lg_power`)은 만들 때 실제 TV 로 보내 보지 않았다. 읽기(`lg_status`, `lg_apps`, `lg_screenshot`)와 볼륨 한 칸만 확인했다.
- 앱 별칭 표는 2026-12-13 앱 정리 뒤 스틱에 남은 앱과 맞췄다. 이 스틱은 리모컨 통로의 `market://launch?id=` 와 패키지 이름만으로는 앱이 열리지 않아, 앱 열기는 ADB 를 쓴다.
- 유튜브·넷플릭스가 아닌 앱을 디버그 모드 없이 여는 주소는 확인하지 않았다.
- 웹 페이지 주소 재생은 페이지에서 스트림을 찾는 것까지만 확인했다(archive.org, ted.com). 실제 기기로 보내 보지는 않았다. 로그인이 필요한 사이트(vimeo 등)와 Referer·쿠키가 있어야 열리는 스트림은 안 된다.
- HTTP 방식은 이 맥 안에서만 붙어 봤다(도구 목록, `setup_status`, 모르는 Host 는 421, `TVHUB_MCP_HOSTS` 에 적은 Host 는 통과). `tailscale serve` 를 거친 실제 접속은 해 보지 않았다.
- 처음부터 페어링하는 흐름(`setup_remote_pair`, `setup_debug_mode` 에 코드 넣기)은 기존 페어링을 깨지 않으려고 시험하지 않았다. 이미 페어링된 상태의 응답만 확인했다.
