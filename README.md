# 뮤즈로 TV 켜고, 유튜브 틀기

**Muse TV MCP**는 메타 뮤즈에서 거실 TV를 제어할 수 있도록 집에 있는 컴퓨터와 Chromecast, LG webOS TV를 연결하는 MCP 서버입니다.

> “거실 TV에 유튜브 틀어 줘.”

[![뮤즈에 유튜브를 요청한 뒤 거실 TV가 켜지고 탁자 위 리모컨은 그대로인 세 장면](promo/site/share.jpg)](https://seolcoding.github.io/muse-tv-mcp/)

**[▶ 60초 데모 보기](https://seolcoding.github.io/muse-tv-mcp/)**　·　[10초 미리보기 MP4](https://github.com/seolcoding/muse-tv-mcp/releases/download/v1.0.0/muse-tv-mcp-intro.mp4)　·　[뮤즈 연결 방법](docs/muse-setup.md)　·　[MCP 도구 목록](mcp/README.md)

## 뮤즈에 이렇게 요청해 보세요

| 요청 | 동작 |
| --- | --- |
| “거실 TV에 폭간트 최신 영상 틀어 줘.” | 유튜브에서 최신 영상을 찾아 Chromecast with Google TV로 재생합니다. HDMI-CEC를 지원하고 설정한 TV는 전원도 켤 수 있습니다. |
| “지금 거실 TV에서 뭐 보고 있어?” | 앱이 제공하는 영상 제목과 재생 상태를 확인합니다. |
| “LG TV 화면을 캡처해서 보여 줘.” | TV 화면 한 장을 대화로 가져옵니다. 콘텐츠 보호 설정에 따라 화면이 보이지 않을 수 있습니다. |
| “오늘 유튜브 얼마나 봤어?” | 서버가 켜져 있던 동안의 재생 기록을 집계합니다. 앱별 기록과 한도 관리에는 스틱의 무선 디버깅이 필요합니다. |
| “스피커로 클래식 라디오 틀어 줘.” | Nest Audio에서 라디오를 재생합니다. 가족에게 안내한 뒤 듣던 방송으로 돌아올 수도 있습니다. |

**확인한 범위**　메타 뮤즈에서 MCP 연결과 기기 상태 조회를 확인했습니다. 유튜브 재생, LG TV 캡처, 스피커 제어는 기기별로 따로 시험했습니다. 영상은 사용 예시를 연출한 것으로, 전원이 켜지는 시간은 편집으로 줄였습니다. 설코딩의 개인 프로젝트입니다.

## 시작하기

같은 공유기에 연결된 Mac과 지원 기기, [uv](https://docs.astral.sh/uv/)가 필요합니다. 모든 기기를 준비할 필요는 없습니다.

```sh
git clone https://github.com/seolcoding/muse-tv-mcp.git
cd muse-tv-mcp
uv run tvhub.py
```

1. [기기 대시보드](http://127.0.0.1:8765/)에서 스피커를 확인합니다. [Google TV](http://127.0.0.1:8765/tv) 또는 [LG TV](http://127.0.0.1:8765/lg)를 열고 화면 안내에 따라 연결합니다.
2. 같은 컴퓨터의 MCP 클라이언트에서 Streamable HTTP 주소 `http://127.0.0.1:8766/mcp`를 등록합니다. 휴대폰에서는 [뮤즈 연결 안내](docs/muse-setup.md)에 따라 사설망으로 연결합니다.
3. 먼저 “연결된 기기 목록을 보여 줘”로 접속을 확인하고, 원하는 영상과 재생할 TV를 지정합니다.

> [!IMPORTANT]
> 이 서버와 대시보드에는 별도 로그인이 없습니다. 기기 제어 포트를 인터넷에 공개하지 마세요. 사설망에서도 허용할 기기를 제한하세요. [접속 범위 설정](docs/tailscale.md)에서 확인할 수 있습니다. 공개 데모는 정적 페이지이며 집에 연결되지 않습니다.

## 개발과 검증

- [설치 안내](docs/agent-setup.md) · [포트와 환경 변수](docs/configuration.md) · [스피커 지원 범위](docs/speaker-capabilities.md)
- [MCP 서버](mcp/tvhub_mcp.py) · [기기 서버](test-ui/server.py) · [선택 사항인 Home Assistant 연동](mcp/ha_bridge.py)
- `uv run tests/run.py`로 [기기 없는 테스트](tests/README.md)를 실행합니다.
- [소개 페이지 소스](promo/)와 [영상·사이트 다운로드](https://github.com/seolcoding/muse-tv-mcp/releases/tag/v1.0.0)는 같은 저장소에서 관리합니다.

## 영상과 출처

[Meta Muse의 공개 앱 이미지](https://apps.apple.com/kr/app/meta-muse/id6760173601)와 [폭간트의 이수도 편](https://www.youtube.com/watch?v=acJ3ZbrSXB4) 썸네일을 참고·사용했습니다. 바다와 식사 장면은 새로 구성했고, 음성은 Gemini, 연주곡은 Google Lyria로 제작했습니다. 상표와 원본 이미지는 각각의 권리자에게 속합니다.
