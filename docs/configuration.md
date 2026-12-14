# Muse TV MCP 설정

## 웹 대시보드와 주소

| 주소 | 무엇 | 비고 |
| --- | --- | --- |
| `http://127.0.0.1:8765` | 스피커 화면 | 이 맥에서만 열린다 |
| `http://127.0.0.1:8765/tv` | Google TV 스틱 화면 | |
| `http://127.0.0.1:8765/lg` | LG TV 화면 | |
| `http://127.0.0.1:8765/pad` | 안드로이드 패드 화면(ADB 무선 디버깅) | 코드는 `test-ui/pad.py` |
| `http://127.0.0.1:8765/mcp` | MCP 도구를 사람이 직접 골라 실행하는 화면 | 화면 파일 `test-ui/mcp.html`. 아래 「주의」 참고 |
| `http://127.0.0.1:8766/mcp` | MCP 서버 자체(Streamable HTTP). 브라우저가 아니라 MCP 클라이언트가 붙는다 | 이 맥에만 열린다 |
| `https://<기기>.<테일넷>.ts.net/mcp` | 테일넷에서 붙는 MCP 주소 | `uv run tvhub.py tailscale` 뒤에 열린다 |
| `https://<기기>.<테일넷>.ts.net:8444` | 테일넷에서 여는 대시보드 | 같은 명령으로 내준다 |

주의: `:8765/mcp` 는 사람이 보는 화면이고 `:8766/mcp` 는 MCP 프로토콜 주소다. 이름이 같아 헷갈리기 쉽다. 서버의 현재 주소는 `GET http://127.0.0.1:8765/api/hub/info` 가 알려 준다.

포트와 환경 변수(모두 코드에서 확인):

| 환경 변수 | 기본값 | 쓰임 |
| --- | --- | --- |
| `PORT` | `8765` | 기기 서버(대시보드와 `/api`) 포트. `test-ui/cast.py` |
| `TVHUB_MCP_PORT` | `8766` | MCP 서버 포트 |
| `TVHUB_DASH_HTTPS` | `8444` | 테일넷에 대시보드를 내줄 HTTPS 포트. 8443 은 Home Assistant 다리(`mcp/ha_bridge.py`) 몫으로 비워 둔다 |
| `TVHUB_MCP_HOSTS` | 비움 | MCP 가 받을 Host 이름(쉼표로 여럿). 비우면 tailscale 에 물어 이 맥 이름을 쓴다 |
| `TVHUB_LG` | `tvhub.py` 는 `1` | LG 도구를 내놓을지. 빼려면 `TVHUB_LG=0` |
| `TVHUB_URL` | `http://127.0.0.1:8765` | `mcp/tvhub_mcp.py` 를 따로 띄울 때 기기 서버 주소 |
| `TVHUB_STICK_INPUT` | 비움 | 스틱이 꽂힌 LG 입력 id. 비우면 입력 이름으로 찾는다 |
| `TV_HOST`, `LG_HOST`, `PAD_HOST` | 자동 탐색 또는 직접 지정 | 기기 주소를 직접 지정 |
| `ADB` | PATH 의 `adb`, 없으면 `/opt/homebrew/bin/adb` | `adb` 실행 파일(`pad.py` 만 읽는다. `tv_adb.py` 는 PATH 와 기본 경로만 본다) |
| `HA_URL`, `HA_TOKEN`, `HA_TOKEN_FILE`, `HOMEHUB_MCP_PORT`, `HOMEHUB_MCP_HOSTS` | | 선택 부분 `mcp/ha_bridge.py`(Home Assistant 다리, 기본 포트 8767). `tvhub.py` 에는 들어 있지 않다 |

## MCP 로 연결

MCP 도구의 이름, 인자, 부르는 HTTP API 는 [mcp/README.md](../mcp/README.md) 가 정본이다. 여기에 복사하지 않는다.

- stdio(같은 맥의 AI 앱): 명령은 `uv run <저장소>/mcp/tvhub_mcp.py`. 이 서버는 기기 서버가 꺼져 있으면 첫 도구 호출 때 스스로 띄운다. 등록 명령과 JSON 설정은 `mcp/README.md` 에 있다.
- Streamable HTTP(`uv run tvhub.py` 가 띄우는 것): `http://127.0.0.1:8766/mcp`. 다른 기기에서는 테일넷 주소를 쓴다. [docs/tailscale.md](tailscale.md).
- 뮤즈(Meta AI 앱)에 붙이기: [docs/muse-setup.md](muse-setup.md).
- 처음 설정은 에이전트에게 「설정해 줘」라고 하거나 프롬프트 `first_setup` 을 고른다. `setup_status` → `setup_rescan` → `setup_remote_pair` → (선택) `setup_debug_mode` 순서다.
- LG 도구를 포함한 도구 수는 `/api/hub/info` 의 `tools` 에 나온다.

## 디버그 모드(ADB)가 있을 때와 없을 때

디버그 모드는 Google TV 스틱의 무선 디버깅(ADB)이다. 선택이다. 없어도 스피커, 리모컨 키, 전원, 유튜브·넷플릭스 열기, Cast 재생은 된다.

| | 켜짐 | 꺼짐 |
| --- | --- | --- |
| 유튜브 영상 | SmartTube 로 광고 없이 | 기본 유튜브 앱(광고 나옴) |
| 그 밖의 앱 열기·종료·설치 | 된다 | 안 된다 |
| 앱 목록, 앱별 사용 시간 | 된다 | 안 된다 |
| 자녀 제어(앱 막기, 허용 앱만, 하루 한도) | 된다 | 멈춘다. 이미 막은 것은 막힌 채로 남는다 |
| 시청 기록의 앱·재생 시간·제목 | 앱별로 | 화면이 켜져 있던 시간만 |

자세한 표는 `mcp/README.md` 의 「Google TV 스틱 도구」와 「시청 기록」 절이다.

무선 디버깅이 켜져 있어도 서버가 ADB 를 쓰지 않게 하는 스위치가 세 군데 있다. 서버를 다시 켜도 유지된다(`test-ui/adb_use-<포트>.json`).

- HTTP: `POST /api/tv/adb/use` 에 `{"use": false}`. 지금 값은 `GET /api/tv/adb`.
- MCP 도구: `tv_debug_use`. 인자 없이 부르면 지금 설정만 알려 준다.
- `/mcp` 화면의 토글.

이 스위치는 스틱의 무선 디버깅 자체를 끄지 않는다. 그것은 TV 의 개발자 옵션에서 한다.

## 폴더 구성

| 경로 | 내용 |
| --- | --- |
| `tvhub.py` | 통합 실행: 기기 서버 + MCP 서버. `uv run tvhub.py tailscale` 은 테일넷에 내주는 명령 |
| `test-ui/` | 기기 서버(`server.py`)와 화면(`index.html`, `tv.html`, `lg.html`, `pad.html`), 기기별 코드(`cast.py`, `tv.py`, `tv_adb.py`, `lg.py`, `pad.py`, `power.py`, `watch.py`) |
| `test-ui/_secrets/` | 페어링 인증서와 키. git 에 올리지 않는다 |
| `mcp/` | MCP 서버(`tvhub_mcp.py`), Home Assistant 다리(`ha_bridge.py`), 사용법 카드(`cards/`), `mcp/README.md` |
| `docs/` | `agent-setup.md`(설치 보조 안내), `speaker-capabilities.md`(스피커 실측), `tailscale.md`, `muse-setup.md` |
| `tests/` | 테스트 |
| `llms.txt` | 에이전트용 설치 절차 |

## 테스트

```
uv run tests/run.py
```

## 아직 없는 것

`mcp/README.md` 의 「아직 없는 것」 절을 본다. 실제 기기에 보내 보지 못한 도구와 확인하지 못한 경로가 거기 적혀 있다.

## 보안 주의

- 대시보드와 MCP 주소에는 인증이 없다. 주소에 닿는 사람은 스피커와 TV 를 조작할 수 있다.
- 기기 서버는 `0.0.0.0` 에 열리지만, `test-ui/server.py` 의 `local_only` 가 요청한 쪽 주소가 `127.0.0.1` 이나 `::1` 이 아니면 403 으로 거절한다. 예외는 `/media/` 하나다. 기기가 가져갈 음성 파일이라 같은 Wi-Fi 에 열려 있다.
- MCP 서버(8766)는 `127.0.0.1` 에만 열린다. 모르는 Host 헤더는 421 로 거절한다.
- 테일넷에 내주면 `tailscale serve` 가 이 맥 안에서 요청을 넘기므로, 서버 눈에는 요청한 쪽이 `127.0.0.1` 로 보일 것이다(코드로 추정한 것이고 실제로 확인하지 않았다). 그러면 `local_only` 는 테일넷 쪽을 막아 주지 못한다. 막는 곳은 Tailscale ACL 이다. 방법은 [docs/tailscale.md](tailscale.md).
- **테일넷에 내주면 인증 없이 모든 도구가 열린다.** 대시보드(8444)를 내주면 `POST /api/hub/call` 로 어떤 MCP 도구든 부를 수 있다(앱 막기·풀기, APK 설치 포함). MCP 주소(443)도 같다. 그래서 `uv run tvhub.py tailscale` 은 사용자가 정한 뒤에만 실행하고, Tailscale ACL 로 허용할 기기를 좁힌다.
- 인터넷에 공개(funnel)하지 않는다.
- `test-ui/_secrets/` 의 내용을 채팅이나 기록에 남기지 않는다.
