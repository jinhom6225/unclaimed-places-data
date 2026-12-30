# unclaimed-places-data

Class Action Deadline Alerts 앱(`com.joe.classactionalert`)의 **Unclaimed 탭**이 읽는, 사람이 관리하는 정적 목록 데이터. 수집기·API 키·서버는 없다. 앱은 대신 조회하지 않고 공식 사이트로 링크만 건다(이름·SSN 입력 없음).

- 앱이 읽는 주소: **https://jinhom6225.github.io/unclaimed-places-data/places.json** (GitHub Pages, ETag)
- 앱 번들 사본: 앱 `assets/data/places.json`(빌드 때 이 저장소에서 복사)
- 이 파일 하나만 Pages에 올라간다. `ops/evidence/`(근거 기록)·`tools/`·`tests/`·`state/`는 올라가지 않는다.

## 흐름

```
places.json 편집 → python3 -I tools/validate.py places.json      # places: states=51 federal=N
                 → python3 -I -m unittest discover -s tests
                 → git add <경로> && git commit   (push는 저장소 소유자)
push → Actions "validate" → 테스트·검증 통과 시에만 deploy 단계가 Pages에 places.json을 올림
       (검증 실패 → deploy 안 함 → Pages는 마지막 정상 파일 유지 → 앱은 캐시 유지)
매주 월 09:27 KST → Actions "link-check" → 링크 상태 점검 → 바뀐 것만 Telegram + state/link_baseline.json 커밋
매주 월 09:47 KST → Actions "keepalive" → 예약 workflow 재활성화(60일 비활동 정지 방지)
```

URL을 바꿀 때는 근거(접속일, 최종 도착 URL, 상태)를 `ops/evidence/sources_YYYYMMDD.md`에 먼저 적는다. 기억으로 URL을 쓰지 않는다.

## places.json (schemaVersion 1)

```json
{
  "schemaVersion": 1,
  "generatedAt": "2026-12-01T20:00:00Z",
  "places": [
    {"id": "st-ca", "scope": "state", "state": "CA", "order": 0,
     "title": "California unclaimed property", "who": "…", "need": "…",
     "url": "https://…", "sourceUrl": "https://…", "lastVerified": "2026-12-02", "status": "ok"}
  ]
}
```

| 필드 | 규칙 |
|---|---|
| `schemaVersion` | `1` |
| `generatedAt` | `YYYY-MM-DDTHH:MM:SSZ` (UTC). 서울 기준 오늘 끝 + 1일보다 뒤면 오류 |
| `id` | `[a-z0-9-]{1,40}`, 중복 없음. 주는 `st-<코드 소문자>` |
| `scope` | `state` 또는 `federal` |
| `state` | `state`면 50개 주 + DC 코드 중 하나, **코드마다 정확히 1개(51개 모두 필수)**. `federal`이면 `null` |
| `order` | 0 이상 정수. 연방 묶음 표시 순서(연방 안에서 중복 없음, MissingMoney = 0). 주는 0 |
| `title` / `who` / `need` | 비어 있지 않은 문장, 각 60 / 120 / 160자 이하, 금지 표현 없음 |
| `url` / `sourceUrl` | `https://`, 호스트 이름(IP·userinfo·포트 없음), 2048자 이하. `sourceUrl` = `url`(2026-12-30부터: 앱이 여는 곳과 출처 표시를 같게). 주 51곳은 모두 USA.gov 페이지. **주소를 바꾸면 앱의 Play 설명도 함께 고친다**(앱 `test/structure/store_listing_test.dart`) |
| `lastVerified` | 마지막으로 확인한 날 `YYYY-MM-DD`(서울 날짜), 미래 아님 |
| `status` | `ok` · `moved`(사람이 이미 `url`을 고침, 앱은 보통처럼 보임) · `down`(앱은 "Temporarily unavailable — check later") |

- 레코드 하나라도 틀리면 앱은 **문서 전체를 거절**하고 캐시/번들을 유지한다(D-H10). 그래서 이 저장소의 검증도 같은 규칙으로 엄격하다.
- 금지 표현(`title`·`who`·`need`, 대소문자 무관): "official"(단 "official site(s)/website(s)" 앞은 허용), "find your money", "scan", "search your name", "free money", "owed to you", "cash", "get paid", "guarantee". `$`도 쓰지 않는다.
- 상표: MissingMoney·NAUPA·IRS·Treasury·주 Treasurer 이름은 `title`에 쓰지 않고 `who`/`need`에만.

## 주간 링크 점검 (`tools/link_check.py`)

- 모든 고유 `url`·`sourceUrl`에 HEAD(10초) → 405/501이면 GET(본문 읽지 않음), 리디렉션 최대 5번, 실패 시 1번 재시도. User-Agent `Mozilla/5.0 (compatible; unclaimed-places-link-check/1.0)`. 페이지 내용은 보지 않는다.
- 종류: `ok`(2xx) · `redirect`(5번 넘게 3xx) · `blocked`(401·403·429·그 밖의 4xx) · `missing`(404·410) · `error`(5xx·네트워크·시간 초과).
- 알림: `missing`·`error`는 고칠 때까지 **매주**. 그 밖은 종류나 최종 호스트가 기준선과 달라졌을 때, 새 URL·사라진 URL일 때만.
- 기준선 `state/link_baseline.json` = `{url: {kind, finalHost}}`. 첫 기준선은 2026-12-02 한국에서 만들었으므로, 미국에서 도는 Actions 첫 실행에서는 지역 차단이던 링크들이 한 번에 "바뀜"으로 보고될 수 있다.

```
python3 -I tools/link_check.py places.json --message-file /tmp/links.txt            # 확인만
python3 -I tools/link_check.py places.json --message-file /tmp/links.txt --write-baseline
```

## Secrets

`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (없으면 로그에만 출력). 파일에 비밀 값을 적지 않는다.
