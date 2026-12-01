# unclaimed-places-data

Class Action Deadline Alerts 앱(`com.joe.classactionalert`)의 **Unclaimed 탭**이 읽는, 사람이 관리하는 정적 목록 데이터. 수집기·API 키·서버는 없다. 앱은 대신 조회하지 않고 공식 사이트로 링크만 건다.

- 앱이 읽는 주소: **https://jinhom6225.github.io/unclaimed-places-data/places.json** (GitHub Pages, ETag)
- 이 파일 하나만 Pages에 올라간다. `ops/evidence/`(근거 기록)·`tools/`·`tests/`·`state/`는 올라가지 않는다.

## 검증

```
python3 -I tools/validate.py places.json          # → places: states=51 federal=N
python3 -I -m unittest discover -s tests -v
```
