# 테일넷으로 MCP 와 대시보드 내주기

다른 기기(폰, 다른 컴퓨터의 AI 앱)에서 이 맥의 TV Hub 에 붙으려면 Tailscale 로 내준다. 인터넷에는 공개하지 않고 테일넷 안에만 연다.

## 전제

- 이 맥과 붙을 기기가 같은 테일넷에 있다.
- 테일넷에 MagicDNS 와 HTTPS 인증서가 켜져 있다(Tailscale 관리 화면의 DNS 설정). 이 두 가지가 없으면 `https://<기기>.<테일넷>.ts.net` 주소가 만들어지지 않는다.
- `uv run tvhub.py` 가 이 맥에서 떠 있다. 서버가 없으면 열어 봐야 응답이 없다.
- `tailscale` 명령이 있다(PATH 또는 `/opt/homebrew/bin/tailscale`). 이 문서의 `serve` 문법은 tailscale 1.94 기준이다(`mcp/README.md`).

## 명령 한 줄

```
uv run tvhub.py tailscale
```

코드(`tvhub.py` 의 `tailscale_serve`)가 하는 일은 두 번의 `tailscale serve` 다. 하나라도 실패하면 오류를 출력하고 끝난다.

```
tailscale serve --bg --https=443  http://127.0.0.1:8766    # MCP
tailscale serve --bg --https=8444 http://127.0.0.1:8765    # 대시보드
```

끝나면 아래 주소와 끄는 명령을 출력한다.

- MCP: `https://<기기>.<테일넷>.ts.net/mcp`
- 대시보드: `https://<기기>.<테일넷>.ts.net:8444`

대시보드 포트 8444 는 환경 변수 `TVHUB_DASH_HTTPS` 로 바꾼다. MCP 포트 8766 은 `TVHUB_MCP_PORT`, 기기 서버 포트 8765 는 `PORT` 다. 바꿨다면 `tailscale` 명령도 같은 값으로 실행한다.

MCP 만 내주려면 위 첫 줄만 손으로 실행한다. `mcp/tvhub_mcp.py http` 로 MCP 만 따로 띄운 경우도 같다.

## Host 헤더 허용

MCP 서버는 DNS rebinding 보호를 켜 두고 모르는 Host 헤더를 421 로 거절한다. 받는 것은 `127.0.0.1`, `localhost`, `[::1]` 과 허용 목록에 적힌 이름이다.

- `TVHUB_MCP_HOSTS` 에 이 맥의 테일넷 이름을 적는다. 여럿이면 쉼표로 나눈다.

  ```
  TVHUB_MCP_HOSTS=<기기>.<테일넷>.ts.net uv run tvhub.py
  ```

- 비우면 `tvhub.py` 가 `tailscale status --json` 에 물어 이 맥의 이름(`Self.DNSName`)을 쓴다. 보통은 비워 둬도 된다. tailscale 이 응답하지 않으면 이름을 얻지 못해 421 이 난다. 그때 직접 적는다.
- 이름을 바꾸거나 환경 변수를 고치면 서버를 다시 띄운다.

## 확인

```
tailscale status
tailscale serve status
```

- `tailscale status` 에서 이 맥 이름(`<기기>.<테일넷>.ts.net`)을 본다.
- `tailscale serve status` 에 `/` 가 `http://127.0.0.1:8766` 으로, 대시보드 포트가 `http://127.0.0.1:8765` 로 넘어가는 줄이 있어야 한다. 「tailnet only」라고 나오면 테일넷 안에만 열린 것이다.
- 서버 쪽 주소 확인: `curl -s http://127.0.0.1:8765/api/hub/info`. 테일넷 주소가 `tailnet` 항목에 나온다.
- 열린 서버에 붙는 기기에서: 브라우저로 대시보드 주소를 연다. MCP 는 앱에 넣어 보고 도구 목록이 보이는지 본다.

tailscale 클라이언트와 데몬의 버전이 다르면 `tailscale` 명령이 버전 경고를 출력한다. 명령 자체는 동작하는 것을 확인했다.

## 끄기

```
tailscale serve reset
```

이 맥에서 `tailscale serve` 로 내준 것을 모두 지운다. TV Hub 가 아닌 다른 것을 내주고 있다면 그것도 지워지므로, 먼저 `tailscale serve status` 를 본다.

## 인증이 없다

- **대시보드(8444)를 테일넷에 내주면 `POST /api/hub/call` 로 인증 없이 모든 MCP 도구(앱 막기·풀기, APK 설치 포함)를 부를 수 있다. MCP 주소(443)도 같다.** 그래서 `uv run tvhub.py tailscale` 은 사용자가 정한 뒤에만 실행하고, 아래 ACL 로 허용할 기기를 좁힌다.
- 8443 은 Home Assistant 다리(`mcp/ha_bridge.py`) 몫으로 비워 둔다. 대시보드는 8444 다.
- MCP 주소와 대시보드 주소에는 로그인이나 토큰이 없다. 테일넷 안에서 이 주소에 닿는 기기는 스피커와 TV 를 조작할 수 있다.
- 기기 서버의 `local_only`(`test-ui/server.py`)는 요청한 쪽이 `127.0.0.1` 이나 `::1` 이 아니면 거절한다. `tailscale serve` 는 이 맥 안에서 요청을 넘기므로 서버에는 요청한 쪽이 `127.0.0.1` 로 보일 것이다(추정. 실제 확인은 하지 않았다). 그러면 테일넷 쪽 요청은 `local_only` 로 막히지 않는다. 막는 곳은 Tailscale ACL 이다.
- 인터넷에 공개하는 `tailscale funnel` 은 쓰지 않는다.

### ACL 로 특정 기기에만 허용하는 예시

예시이며 문법과 필드는 Tailscale 공식 문서로 확인한다. 이 문서의 예시는 이 저장소에서 시험한 것이 아니다.

테일넷 정책 파일(관리 화면의 Access controls)에서, 뮤즈를 쓰는 기기에만 이 맥의 443 과 8444 를 허용하고 다른 기기에는 허용 규칙을 두지 않는다. 기본 「모두 허용」 규칙이 있으면 먼저 없애야 의미가 있다.

```
{
  "tagOwners": {
    "tag:tvhub":  ["autogroup:admin"],
    "tag:muse":   ["autogroup:admin"]
  },
  "acls": [
    {
      "action": "accept",
      "src":    ["tag:muse"],
      "dst":    ["tag:tvhub:443,8444"]
    }
  ]
}
```

- `tag:tvhub` 는 이 맥에, `tag:muse` 는 붙을 기기에 붙이는 태그다. 태그를 다는 방법은 공식 문서를 본다.
- 사람의 기기에는 태그 대신 사용자나 기기 이름을 `src` 에 적는 방식도 있다.
- 정책을 바꾸면 다른 기기 사이의 접속도 막힐 수 있다. 바꾼 뒤 `tailscale status` 와 실제 접속을 확인한다.
