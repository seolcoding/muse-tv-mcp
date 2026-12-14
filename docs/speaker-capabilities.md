# Nest Audio 스피커의 지원 기능

2026-12-13 실측. 기기: Nest Audio, 펌웨어 cast 3.78.540761(stable).

## 1. Cast (포트 8009, 인증 없음)

| 기능 | 상태 | 어디서 쓰나 |
| --- | --- | --- |
| 볼륨, 음소거 | 실제 확인 | `/api/{dev}/volume`, `/mute` · MCP `set_volume`, `mute` |
| 주소 재생(mp3 등 파일) | 실제 확인. 길이가 있고 탐색 가능 | `/api/{dev}/play_url` · MCP `play` |
| 라디오(끝없는 mp3/aac 스트림) | 실제 확인. `LIVE`, 길이 없음, 탐색 불가 | 같음 |
| HLS 라디오(m3u8) | 실제 확인(국악방송, CBS 음악FM, TBS FM, EBS FM). 스피커가 길이를 -1 로 알려 준다 | 같음 |
| 유튜브 링크(소리만) | 이전 작업에서 확인 | 같음 |
| 재생, 일시정지, 정지, 탐색 | 실제 확인 | `/media`, `/seek` · MCP `media_control` |
| 대기열(뒤에 붙이기, 다음, 이전) | 붙이기와 다음은 실제 확인, 이전은 보내 보지 않음 | `play_url` 의 `enqueue`, `/media` 의 `next`·`prev` |
| 말하기(구글 번역 음성(남성) → mp3 → 스피커, 1.2배) | 실제 확인 | `/api/{dev}/say` · MCP `say` |
| 정한 시각에 말하기 | 실제 확인(몇 초 뒤 예약, 취소) | `say` 의 `at`·`delay`, `/api/schedules` · MCP `say`, `say_schedule` |
| 멀티존·그룹 | 읽기만 확인. 지금 그룹 없음(멤버는 자기 하나, mDNS 에 group 없음) | 없음 |

알아 둘 것:
- 대기 상태에서는 Cast 네임스페이스 목록이 비어 있다. 앱(Default Media Receiver)을 띄워야 보인다.
- 스피커는 대기열 목록을 돌려주지 않는다. 서버가 자기가 넣은 것만 기억한다(`cast.queued`). 다른 앱이 넣은 대기열은 모른다.
- 그룹은 Cast 로 새로 만들 수 없다(pychromecast 소스 기준). 구글 홈 앱에서 만든 그룹은 별도 Cast 기기로 나타나므로 그때는 지금 코드로 그대로 재생된다(해 보지는 않음).
- 평문 `http://` 인터넷 스트림은 「불러오는 중」에서 멈췄다(Radio Paradise 는 `https://` 로 바꾸니 재생됨). BBC World Service 는 `https://` 로도 멈췄다. 같은 집 안의 `http://` (말하기 wav)는 된다.
- 스트림 종류 판별(`cast.sniff`): 응답 헤더에 `Content-Length` 가 없거나, `icy-*` 헤더가 있거나, HLS 목록이면 실시간. 헤더를 못 읽으면 확장자로 짐작한다. 4xx 를 돌려주는 주소는 재생을 보내지 않고 거절한다.

## 1-1. 라디오를 이름으로 틀기

「KBS 클래식FM 틀어」처럼 이름으로 부르면 서버가 주소를 찾아 튼다(`/api/{dev}/play_name`, MCP `play` 의 url 자리에 이름). 찾는 순서:

1. 사용자가 더한 즐겨찾기(`test-ui/favorites.json`)
2. 방송국 표 `test-ui/stations.json` (이름과 별칭). 주소가 고정인 곳은 그 주소, KBS·MBC·SBS·CPBC 처럼 토큰이 붙어 매번 바뀌는 곳은 재생 직전에 방송사 API 에서 받는다(`cast.station_url`).
3. 공개 방송국 목록 radio-browser.info (`cast.radio_search`, 한국 먼저, 없으면 전 세계, `https://` 주소만). 후보만 보려면 `/api/radio/search?q=`, MCP `radio_search`.

2026-12-13 스피커에서 12초씩 틀어 본 결과(재생 상태이고 위치가 흐름. 소리를 귀로 듣지는 않았다):

- 재생됨: KBS 1라디오, 2라디오(해피FM), 3라디오, 클래식FM, 쿨FM, 한민족방송 / MBC 표준FM, 올댓뮤직 / SBS 러브FM, 파워FM / CBS 음악FM, 표준FM / EBS FM / TBS FM, eFM / 국악방송 / YTN 라디오 / 아리랑 라디오 / 국방FM / OBS 라디오 / 극동방송 서울 / CPBC 평화방송
- 불안정: MBC FM4U 는 두 번 모두 재생 상태인데 위치가 6.7초에서 멈춰 있었다. MBC 표준FM 은 첫 번째는 같은 모습이었고 두 번째는 정상이었다. 원인은 모른다.
- 안 됨(표에서 뺌): 원음방송(`https://wbsradio.kr/wbs-seoul`, mp3, 「불러오는 중」에서 멈춤), TBN 교통방송(평문 http 뿐), SBS 고릴라M·BBS 불교방송(주소를 못 찾음)

방송사 API (헤더 없이 열린다):
- KBS: `https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/<21~26>` 의 `channel_item` 중 `media_type` 이 `radio` 인 것의 `service_url`
- MBC: `https://sminiplay.imbc.com/aacplay.ashx?agent=webapp&channel=<sfm|mfm|chm>` 응답 본문
- SBS: `https://apis.sbs.co.kr/play-api/1.0/livestream/<lovepc/lovefm|powerpc/powerfm>?protocol=hls&ssl=Y` 응답 본문
- CPBC: `https://apis.cpbc.co.kr/play-api/2.0/onair/channel/radio?jwt-token=&ssl=Y` 의 `onair.source.mediasource.mediaurl`



## 2. 로컬 설정 API 읽기 (포트 8443 `https://<ip>:8443/setup/...`, 토큰 없이)

시도한 읽기(GET)는 전부 토큰 없이 200 이었다. 401/403 은 하나도 없었다.

| 경로 | 내용 | 지금 값 |
| --- | --- | --- |
| `eureka_info` (+ `params=` version, audio, name, build_info, detail, device_info, net, wifi, setup, settings, opt_in, multizone, proxy, night_mode_params, user_eq, aogh, sign) | 기기, 펌웨어, 망, 설정 | Asia/Seoul, 로케일 en-US |
| `eureka_info?params=night_mode_params` | 야간 모드 | 꺼짐, 방해 금지 꺼짐, 창은 매일 22시부터 8시간 |
| `eureka_info?params=user_eq` | 이퀄라이저 | 저음 0 dB(150Hz), 고음 0 dB(4500Hz) |
| `eureka_info?params=multizone` | 스피커 그룹 | 없음 |
| `assistant/alarms` | 알람, 타이머 | 둘 다 없음 |
| `bluetooth/status`, `bluetooth/get_bonded`, `bluetooth/scan_results` | 블루투스 | 페어링 모드 꺼짐, 연결·짝지은 기기 없음 |
| `configured_networks`, `scan_results` | 저장된 Wi-Fi, 주변 AP | 저장 1개(비밀번호는 응답에 없음) |
| `supported_timezones`, `supported_locales`, `offer` | 목록, 설정용 토큰 | |
| `icon.png` | 404 | |
| `http://<ip>:8008/setup/eureka_info` | 8443 과 같은 본문(19ms) | |

params 중 opencast, room_equalizer, ultrasound, mesh 는 `{}` (이 기기에 없음). 알람·타이머 볼륨은 GET 으로는 나오지 않는다(POST 로 읽는 경로다).

화면의 「알람 · 타이머 · 블루투스 · 야간 모드」와 MCP `speaker_info` 가 이것을 간추린다(`/api/{dev}/overview`). 알람·타이머가 등록돼 있을 때의 모양은 문서 기준으로 짰고 실제 값으로는 보지 못했다.

## 2-1. 본문 없는 POST 로 읽기 (2026-12-13 실측, 토큰 없이 200)

| 경로 | 응답 |
| --- | --- |
| `assistant/alarms/volume` | `{"volume": 0.62}` |
| `assistant/notifications` | `{"notifications_enabled": true}` |
| `assistant/a11y_mode` | `{"endpoint_enabled": false, "hotword_enabled": false}` |

POST 가 토큰 없이 받아들여졌으므로 값을 넣는 쓰기도 토큰 없이 될 가능성이 크다. 값을 넣은 POST 는 아직 보내지 않았다.

## 1-2. 예약과 말한 뒤 복귀 (2026-12-13 실제 확인)

- 예약(`/api/{dev}/schedule`, MCP `schedule`·`schedules`): 정한 시각이나 몇 분 뒤에 재생(방송국 이름·주소), 끄기(취침 타이머), 말하기, 볼륨. `daily` 면 매일. `test-ui/schedules-<포트>.json` 에 남아 서버를 다시 켜도 유지된다. 꺼져 있는 동안 지나간 한 번짜리 예약은 「놓침」, 매일 것은 다음 날로 넘어간다. 실제 확인: 몇 초 뒤 재생, 끄기, 말하기. 확인 안 함: 볼륨 예약, 매일 반복이 다음 날 다시 실행되는 것, 서버를 다시 켠 뒤의 복원.
- 말한 뒤 복귀: 듣던 것이 있으면 다 읽은 뒤 다시 튼다. 라디오와 파일(듣던 자리) 모두 실제 확인. 대기열은 이어지지 않는다.

## 3. 로컬 설정 API 쓰기 (POST) — 문서 조사, 값을 넣은 요청은 하나도 보내지 않았다

출처: GHLocalApi 의 OpenAPI 원본, glocaltokens, ha-google-home (아래 「출처」). 문서는 모든 요청에 `cast-local-authorization-token` 헤더가 필요하다고 적는다. 이 기기는 읽기가 토큰 없이 열려 있었으므로 쓰기도 열려 있을 수 있으나 확인한 출처가 없다.

| 경로 | 본문 | 하는 일 | 되돌림 |
| --- | --- | --- | --- |
| `assistant/alarms/volume` | 빈 본문이면 읽기, `{"volume":0~1}` 이면 쓰기 | 알람·타이머 전용 볼륨 | 다시 쓰면 됨 |
| `assistant/notifications` | 빈 본문이면 읽기, `{"notifications_enabled":bool}` | 방해 금지. 값의 방향(true 가 켬인지)은 문서에 없음 | 다시 쓰면 됨 |
| `assistant/set_night_mode_params` | `{"enabled","do_not_disturb","led_brightness","volume","windows":[{"start_hour","length_hours","days"}]}` | 야간 모드 | 읽어 둔 값으로 복구 |
| `user_eq/set_equalizer` | `{"low_shelf":{"gain_db":n},"high_shelf":{"gain_db":n}}` | 저음, 고음(앱은 -6~+6) | 0 으로 되돌림 |
| `bluetooth/discovery` | `{"enable_discovery":bool}` | 페어링 모드(폰이 이 스피커에 붙게) | false 로 끔 |
| `bluetooth/scan`, `bluetooth/connect`, `bluetooth/bond` | `{"enable","clear_results","timeout"}` / `{"mac_address","connect","profile"}` / `{"mac_address","bond":false}` | 외부 블루투스 스피커 찾기·연결, 짝 잊기 | 연결하면 출력이 그쪽으로 바뀜. 잊으면 다시 짝지어야 함 |
| `assistant/a11y_mode` | `{"hotword_enabled","endpoint_enabled"}` | 호출어 시작음·종료음 | 다시 쓰면 됨 |
| `assistant/alarms/delete` | `{"ids":["alarm/…","timer/…"]}` | 알람·타이머 삭제 | 못 되돌림(다시 만들 길이 없음) |
| `set_eureka_info` | `{"name","settings":{…},"opt_in":{…}}` | 이름, 시간 형식 등 | 다시 쓰면 됨 |
| `reboot` | `{"params":"now"}` | 재부팅 | 일시적 |
| `reboot` 의 `fdr`, `forget_wifi`, `connect_wifi` | | 공장 초기화, Wi-Fi 지우기·바꾸기 | **보내지 않는다** |

- 알람·타이머를 로컬 API 로 **만들 수는 없다**(읽기와 삭제뿐). 만들기는 말이나 구글 홈 앱으로 한다.
- 토큰을 얻으려면 구글 계정 로그인으로 master token 을 받아 홈그래프에서 기기별 토큰을 꺼내야 한다(glocaltokens). 토큰 수명은 약 1일. 계정에 따라 비밀번호 방식이 막혀 브라우저 로그인 방식이 필요하다.
- 쓰기를 시험한다면 순서는: 빈 본문 읽기(`alarms/volume`, `notifications`, `a11y_mode`) → 읽은 값 그대로 다시 쓰기 → 이퀄라이저·야간 모드. 200 이 와도 저장되지 않는 경우가 있어 다시 읽어 확인한다.

## 출처

- https://raw.githubusercontent.com/rithvikvibhu/GHLocalApi/master/GoogleHome.openapi3.json , 이슈 41, 88, 95, 98, 130
- https://github.com/leikoilja/glocaltokens , https://github.com/leikoilja/ha-google-home (이슈 1046)
- https://github.com/home-assistant-libs/pychromecast (`controllers/media.py`, `controllers/multizone.py`)
