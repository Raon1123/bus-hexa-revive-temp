---
status: fixed
postmortem_id: PM-018
severity: low
discovered: 2026-12-15
phase: 운영 crawl-rail 로그 (번들 4.2.1 배포 무렵)
component: bushexa.api_clients.tago_rail, bushexa.services.rail_timetable
related: [PM-008, PM-017, docs/guide/api-usage.md]
auditor_status: pending
fix: 2026-12-15 fix/rail-unset-time
---

# PM-018 — 열차 한 편의 시각이 999999 이면 그 날짜 열차 조회 전체가 형식 오류로 버려짐

> 부검(postmortem)은 **비난이 아니라 재발 방지**를 위한 기록이다.

## 1. 요약 (3줄)

- **증상:** 운영 crawl-rail 로그에 `열차 시각 형식 오류: '20261216999999'` 경고가 났다. 태화강→부전 2026-12-16~18 열차 시간표 조회가 실패해 기존 값을 유지했고, 정차역 후보 태화강→남창 12-16·17 조회가 실패해 그날 정차역이 모름이 됐다.
- **근본 원인:** TAGO 열차정보가 일부 열차의 시각 자리에 `999999` 를 준다(무엇을 뜻하는지는 미확인). `_parse_plan_time` 은 이를 형식 오류로 보고 `ParseError` 를 올렸고, `parse_trains` 는 행 하나의 오류로 응답 전체를 실패시켰다. "오류를 빈 결과로 만들지 않는다"(PM-008)를 지키는 엄격함이, 처음 보는 자리표시 값 하나 때문에 하루치 전체를 잃게 했다.
- **재발 방지:** 시각 자리 `999999` 만 미정(`None`)으로 파싱하고 `fetch_trains` 는 그 열차를 맨 뒤에 둔 채 열차번호·출발·도착을 경고로 남긴다. 서비스는 열차 목록에서 그 열차만 빼고, 정차역 후보 조회에서 도착이 미정이면 그 열차의 정차역을 모름(`None`)으로 둬 기존 값을 옮겨 싣는다(PM-017). 자리수·날짜가 틀린 값은 여전히 `ParseError`.

## 2. 영향

- 실패한 날짜는 기존 값을 유지한다(PM-008 가드). 매일 14일 앞까지 받으므로 이전 수집분이 있던 날짜는 화면에 그 값이 남고, 이전 수집분이 없던 날짜는 `/busan` 의 태화강→부전 열차가 비어 보인다. 실패가 있으면 그날 갱신 완료로 기록되지 않아 부팅 때 다시 받는다. 운영 화면은 확인하지 못했다.

## 3. 회귀 테스트

- `tests/api_clients/test_tago_rail.py::test_parse_trains_unset_time_is_none_but_bad_date_raises`
- `tests/api_clients/test_tago_rail.py::test_fetch_trains_keeps_day_and_puts_unset_time_train_last`
- `tests/services/test_rail_timetable.py::test_refresh_trains_skips_unset_time_train_without_failing_the_day`
- `tests/services/test_rail_timetable.py::test_stop_map_marks_unset_arrival_as_unknown_not_passing`

네 테스트 모두 수정 전 코드에서 실패하는 것을 확인했다.

## 4. 교훈

- 외부 응답에 처음 보는 값이 나오면 "형식 오류면 전체 실패"로 끝내지 말고, 그 행만 뺄 수 있는지 본다. 빼는 값은 알려진 표시(여기서는 시각 자리 `999999`)로 좁히고 로그로 남겨 "오류를 빈 결과로 만들지 않는다"와 함께 지킨다.
- 행을 뺄 때 그 행이 "없음"의 근거가 되는 곳(정차역 후보 조회)에서는 빼는 대신 모름으로 둔다.

## 5. 남은 것

- `999999` 의 뜻(시각 미정, 그 역 통과, 시간표 개정 대기 등)은 확인하지 못했다. 새 경고에 열차번호·출발·도착이 찍히므로 다음 수집 로그로 판단한다.
