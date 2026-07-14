# 인스타 자동 DM 봇 (무료 · Meta 공식 API)

댓글 키워드 → DM 발송 + 공개 답글, DM 키워드 자동응답, 버튼 1~3개 첨부, 팔로우 유도 문구, **관리자 페이지**(게시물 클릭 선택 + 멘트 편집), **퍼널 대시보드**(DM 발송 → 링크 클릭 → 팔로워 증가)까지 포함된 봇입니다.

Manychat 같은 유료 툴의 핵심 기능을 무료로 대체합니다. Meta 공식 API만 사용하므로 계정 제재 위험이 없습니다.

## 미리 알아둘 것 (API 규칙)

- **콜드 DM 불가**: 먼저 DM 보낸 사람(24시간 이내) 또는 댓글 단 사람(7일 이내, 1회)에게만 발송 가능
- 크리에이터/비즈니스 계정 필수 (페이스북 페이지는 **불필요** — Instagram Login 방식)
- 버튼 문구는 최대 20자, 버튼은 메시지당 최대 3개
- 팔로워 전환은 개인 단위 추적 불가 → 기간별 총 팔로워 증가로 계산

---

## 1단계. 인스타 계정 확인

크리에이터 계정이면 그대로 OK. (설정 → 계정 유형 및 도구에서 확인)

## 2단계. Meta 개발자 앱 만들기

1. https://developers.facebook.com 접속 → 로그인 → **My Apps → Create App**
2. 앱 유형: **Other → Business** 선택, 이름 아무거나
3. 왼쪽 메뉴 **Add Product**에서 **Instagram** 찾아 **Set up**
4. **API setup with Instagram login** 선택
5. **Generate access token** 버튼 → 내 인스타 계정 로그인 → 토큰 복사
   - 이 화면에 **Instagram account ID**(숫자)도 표시됨 → 복사 (= `IG_USER_ID`)
6. 발급된 토큰은 60일짜리 장기 토큰. 만료 전 갱신 필요 (아래 "토큰 갱신" 참고)

## 3단계. config.json 수정

메시지·키워드·버튼을 내 콘텐츠에 맞게 수정:

```json
{
  "comment_rules": [
    {
      "keywords": ["공략집"],              ← 이 단어가 댓글에 있으면
      "dm_message": "보내드려요!",          ← 이 DM을 보내고
      "public_reply": "DM 확인해주세요!",   ← 댓글에도 이렇게 답글
      "buttons": [                         ← 버튼 1~3개 (선택)
        { "title": "📕 받기", "url": "https://..." }
      ]
    }
  ]
}
```

- `title` = 버튼에 표시되는 문구 (최대 20자), `url` = 누르면 열리는 링크
- 버튼 링크는 자동으로 **클릭 추적 링크**로 변환됩니다 (BASE_URL 설정 시)
- `follow_prompt` = 모든 DM 끝에 자동으로 붙는 팔로우 유도 문구

## 4단계. Render 무료 배포

1. 이 폴더를 GitHub 저장소에 업로드 (Private 가능)
2. https://render.com 가입 → **New → Web Service** → 저장소 연결
3. 자동으로 render.yaml을 인식함. 환경변수 5개 입력:

| 변수 | 값 |
|---|---|
| `VERIFY_TOKEN` | 아무 문자열 (예: `yuga-verify-2026`) |
| `ACCESS_TOKEN` | 2단계에서 복사한 토큰 |
| `IG_USER_ID` | 2단계에서 복사한 숫자 ID |
| `BASE_URL` | 배포 후 생기는 주소 (예: `https://instagram-auto-dm.onrender.com`) |
| `DASH_TOKEN` | 대시보드 비밀번호 (아무 문자열) |

4. 배포 완료 후 `https://내주소.onrender.com/` 접속 → "running 🚀" 나오면 성공

> ⚠️ Render 무료 티어는 15분간 요청이 없으면 잠들어요. https://uptimerobot.com (무료)에서 5분마다 내 주소를 핑하도록 설정하면 항상 깨어 있습니다.
> ⚠️ 무료 티어는 재배포 시 클릭/발송 기록(funnel.db)이 초기화됩니다. 기록 보존이 중요해지면 Render 유료 디스크($1~) 또는 외부 DB로 업그레이드하세요.

## 5단계. 웹훅 연결

1. Meta 개발자 앱 → **Instagram → API setup with Instagram login → Configure webhooks**
2. Callback URL: `https://내주소.onrender.com/webhook`
3. Verify token: 4단계에서 정한 `VERIFY_TOKEN`과 동일하게 입력
4. **Verify and save** → 성공하면 구독 필드에서 `messages`, `comments` 체크

## 6단계. 테스트

1. 다른 계정(또는 지인)으로 내 게시물에 키워드 댓글 달기 → DM 도착 확인
2. 내 계정에 DM으로 키워드 보내기 → 자동응답 확인
3. 대시보드 확인: `https://내주소.onrender.com/dashboard?token=DASH_TOKEN값`

> 개발 모드에서는 앱에 등록된 테스터 계정만 반응합니다. 실사용자 대상으로 열려면 앱 검수(App Review)에서 `instagram_business_manage_messages` 권한 승인 필요 — 검수 신청 시 위 테스트 영상을 첨부하면 됩니다.

## 관리자 페이지 (게시물 선택 + 멘트 편집)

`/admin?token=비밀번호` 접속 — config.json을 직접 수정할 필요 없이 브라우저에서 전부 설정:

- 댓글 규칙마다 **모든 게시물 / 특정 게시물** 클릭으로 선택 (게시물 썸네일 그리드에서 클릭)
- 규칙별 키워드, DM 멘트, 공개 답글, 버튼(1~3개, 문구·링크) 편집
- 팔로우 유도 문구, 기본 DM 응답 편집
- 규칙별 켜기/끄기 스위치
- 저장 즉시 적용 (재배포 불필요)
- **설정 내보내기/가져오기** — 무료 서버는 재배포 시 설정이 초기화되므로 저장 후 백업 권장

config.json은 최초 1회 기본값으로만 쓰이고, 이후엔 관리자 페이지 저장값이 우선합니다.

## 퍼널 대시보드

`/dashboard?token=비밀번호` 접속:

- **DM 발송 수** (사람 기준 + 총 건수)
- **링크 클릭 수 + 클릭률** — 버튼 링크가 추적 링크를 경유해서 자동 집계
- **팔로워 증가 수 + 전환율** — 대시보드를 열 때마다 팔로워 수 기록 (하루 1회 이상 열어주면 그래프가 쌓임)
- 최근 활동 30건 로그

## 토큰 갱신 (60일마다)

만료 전에 한 번 호출하면 60일 연장:

```
curl "https://graph.instagram.com/refresh_access_token?grant_type=ig_refresh_token&access_token=현재토큰"
```

응답의 새 토큰을 Render 환경변수 `ACCESS_TOKEN`에 갱신하면 끝.

## 로컬 테스트 (선택)

```bash
pip install -r requirements.txt
VERIFY_TOKEN=test ACCESS_TOKEN=토큰 IG_USER_ID=아이디 python app.py
# 다른 터미널: ngrok http 5000 → 나온 주소를 웹훅에 등록
```
