# tests

기기 없이 도는 테스트. 실행: `uv run tests/run.py` (인자는 pytest 로 넘어간다. 예: `uv run tests/run.py -k watch`)

네트워크, 실제 adb, 하위 프로세스는 `conftest.py` 가 막는다(부르면 즉시 실패). 8765·8766 포트의 떠 있는 서버에는 가지 않는다.

- `test_watch.py`: 시청 기록(`test-ui/watch.py`). 구간 이어 붙이기와 끊기, 꺼진 화면, GAP, 재생 시간, 자정 분리, 하루 요약, `snapshot` 의 여섯 경우(TV 꺼짐, LG 내장 앱, 스틱 아닌 입력, 스틱+ADB, 스틱+ADB 없음, `use_adb=False`), `/api/watch/*`.
- `test_tv_adb.py`: `test-ui/tv_adb.py`. `dumpsys usagestats`·`media_session` 파싱, ADB 사용 스위치(`set_use(False)` 뒤 연결 안 함, 파일 유지, `/api/tv/adb`, `/api/tv/adb/use`, 꺼졌을 때 409).
- `test_mcp.py`: MCP 도구(`mcp/tvhub_mcp.py`). `api` 를 가짜로 바꿔 ADB 필요 도구의 오류(안 붙음/서버에서 끔), `tv_play_youtube`·`youtube_play` 의 ADB 유무 분기와 화면 켜기·말하기 호출, `tv_now`·`tv_watch_log`·`tv_debug_use` 의 글, 도구 40개 이상과 설명.

오류 문구는 핵심 낱말만 확인한다(제품 코드의 문장이 바뀌어도 깨지지 않게).
