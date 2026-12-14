# 메타 뮤즈에서 TV 제어하기

확인된 것:

- 뮤즈를 쓰는 기기가 이 맥과 같은 테일넷에 있어야 한다.
- 주소는 `https://<기기>.<테일넷>.ts.net/mcp`, 전송 방식은 Streamable HTTP, 인증은 없다.
- 뮤즈가 이 주소로 붙어 도구 목록과 기기 상태를 읽은 적이 있다.

확인되지 않은 것: 뮤즈 앱의 메뉴 이름과 화면 순서. 아래 「메뉴 경로」는 비워 둔다. 이름을 지어 쓰지 않는다.

## 준비(이 맥)

1. `uv run tvhub.py` 를 띄운다.
2. 테일넷에 내준다. 인증이 없어 테일넷 안의 기기가 모든 도구를 부를 수 있게 되므로, 사용자가 정한 뒤에만 한다.

   ```
   uv run tvhub.py tailscale
   ```

   전제와 Host 허용, ACL 은 [tailscale.md](tailscale.md).
3. 출력된 MCP 주소와 `tailscale serve status` 의 이름이 맞는지 본다.

## 앱의 MCP 서버(커넥터) 추가 화면에 넣을 값

| 항목 | 값 |
| --- | --- |
| 이름 | `Muse TV MCP` |
| 주소 | `https://<기기>.<테일넷>.ts.net/mcp` |
| 방식 | Streamable HTTP |
| 인증 | 없음 |

메뉴 경로: 확인 필요.

## 붙은 뒤 확인

- 도구 목록이 40개 넘게 보인다. 이 서버는 LG 도구까지 합쳐 48개를 내놓는다(코드의 도구 정의를 센 값. 정확한 수는 이 맥에서 `curl -s http://127.0.0.1:8765/api/hub/info` 의 `tools`).
- 「집 안 기기 보여 줘」라고 하면 `list_devices` 가 불려 스피커와 TV 의 상태가 돌아온다. 목록만 보이고 상태가 안 오면 연결이 끝난 것이 아니다.

## 처음 해 볼 말

화면이나 소리가 바뀌는 것은 가족이 TV 를 보거나 주변이 조용할 때를 피한다.

- 「집 안 기기 보여 줘」 (읽기만 한다)
- 「설정 어디까지 됐어?」 (`setup_status`)
- 「스피커 볼륨 지금 몇이야?」 후 「한 칸만 올렸다 내려 줘」
- 「지금 TV 에 뭐 나와?」 (`tv_now`)

## 안 될 때 점검 순서

1. 뮤즈를 쓰는 기기가 테일넷에 접속돼 있는지. Tailscale 앱에서 연결 상태를 본다. 이 맥에서 `tailscale status` 로 그 기기가 보이는지도 본다.
2. 이 맥에서 `tailscale serve status` 에 `/` 가 `http://127.0.0.1:8766` 으로 넘어가는 줄이 있는지. 없으면 `uv run tvhub.py tailscale`.
3. HTTP 421 이면 Host 가 허용 목록에 없다. `TVHUB_MCP_HOSTS=<기기>.<테일넷>.ts.net` 을 주고 서버를 다시 띄운다.
4. 서버가 떠 있는지. 이 맥에서 `curl -s http://127.0.0.1:8765/api/hub/info`. 시작 직후에는 25초쯤 접속이 실패한다.
5. Tailscale ACL 이 뮤즈 기기에서 이 맥의 443 을 막고 있지 않은지.
6. 기기 상태가 비어 있으면 `setup_status` 와 `setup_rescan`([../llms.txt](../llms.txt)).
