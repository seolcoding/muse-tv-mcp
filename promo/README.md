# Muse TV MCP · 60초 데모

**[뮤즈로 TV 켜고, 유튜브 틀기](https://seolcoding.github.io/muse-tv-mcp/)** · [영상과 웹 패키지](https://github.com/seolcoding/muse-tv-mcp/releases/tag/v1.0.0) · [서버 설치](../README.md)

메타 뮤즈에서 영상 재생을 요청하고, LG TV의 화면과 시청 시간을 확인하는 과정을 보여 줍니다. 실제 기기 조작 없이 볼 수 있는 정적 사이트입니다.

## 웹사이트 실행

Node.js 22 이상, FFprobe가 필요합니다. 저장소 맨 위에서 아래 명령을 실행합니다.

```sh
cd promo
npm run media
npm run check
npm start
```

릴리스에서 웹용 영상만 받아 SHA-256을 확인합니다. [로컬 미리보기](http://127.0.0.1:34824/)를 열면 됩니다. 영상이 없어도 `npm test`로 자막과 플레이어 동작을 검사할 수 있습니다.

- [한국어 자막](site/ko.vtt), [바로 가기](site/chapters.json), [본문](site/index.html)을 수정할 수 있습니다. 문구를 바꾸면 `uv run scripts/font.py`로 글꼴을 다시 만듭니다.
- `npm run bundle`은 `배포/production/`과 배포용 ZIP을 만듭니다. 다른 주소에 게시하려면 `SITE_URL`에 전체 HTTPS 경로를 지정합니다.
- 웹사이트에는 정적 페이지와 영상만 올라갑니다. 이 저장소의 MCP 서버를 따로 실행하거나 네트워크에 연결할 필요가 없습니다.

홍보 영상은 HTML과 Three.js로 렌더링했습니다. [Meta Muse](https://apps.apple.com/kr/app/meta-muse/id6760173601), [폭간트 이수도 편](https://www.youtube.com/watch?v=acJ3ZbrSXB4), [YouTube 로고](https://commons.wikimedia.org/wiki/File:YouTube_2024.svg), [Pretendard](site/Pretendard-LICENSE.txt)를 사용했습니다. 대화와 방송 장면은 AI로 연출했습니다. [서버에서 지원하는 기능](../mcp/README.md)과 [뮤즈에서 확인한 범위](../docs/muse-setup.md)를 참고하세요.
