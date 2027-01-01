---
status: fixed
postmortem_id: PM-019
severity: high
discovered: 2027-01-01
phase: 운영 (번들 4.4.3 배포 다음 날)
component: bushexa.crawler.arrival_poller, bushexa.api_clients.composite_location
related: [PM-008, PM-012, docs/guide/api-usage.md]
auditor_status: pending
fix: 2027-01-01 fix/fallback-silent-failure (fallback 실패 집계, arrival 기본 휴식 45초. 운영 반영·확인 전)
---

# PM-019 — 도착정보 호출이 울산 일일 한도를 넘겨 10:41 부터 도착정보가 비었고, 위치 fallback 은 그 실패를 감췄다

> 부검(postmortem)은 **비난이 아니라 재발 방지**를 위한 기록이다.

## 1. 요약 (3줄)

- **증상:** 화면의 도착정보가 비었다. 운영 로그의 첫 코드 22(`LIMITED NUMBER OF SERVICE REQUESTS EXCEEDS ERROR`)는 2027-01-01 10:41:26 이다.
- **근본 원인:** 도착정보 poller 는 "한 바퀴 뒤 7초 휴식" 이라 하루 호출 수가 응답 속도에 달려 있다. 4.4.0 의 연결 재사용(bc8f7c8)이 한 바퀴를 줄여 호출이 약 5만 → 약 21만 회(계산값)가 되었고, 일일 한도 100,000 을 넘었다. 배포 계획에 한도 확인 항목이 있었으나 확인한 기록은 없다.
- **함께 드러난 결함:** 국토부 위치조회가 실패하면 울산 도착정보로 대신하는데, 비예외 `fetch_arrivals` 를 써서 울산까지 실패해도 "성공, 차량 0대" 였다. 상태 화면은 정상인데 통과 기록만 빠진다.

## 2. 영향

- 10:41 부터 자정까지: 화면 도착정보 없음(180초 지난 캐시는 숨김), 정류장 통과 기록(`stop_passage`, 진목회관 환승의 입력) 중단.
- 2027-01-01 하루의 통과 표본은 오전 것뿐이다. 소요 프로필을 다시 만들 때 치우침을 감안한다.
- 위치조회 fallback 의 울산 호출은 호출량 계산에 "가변" 으로만 있었다. 같은 날 TAGO 실패 1,700건(대부분 `99 가용한 세션` 인지는 미확인)이면 약 1.9만 회다.

## 3. 대응

- **운영 설정(배포 전 우회, 적용 여부 미확인):** `/admin/crawl-settings` 의 arrival 휴식을 45s 로. 저장한 값은 코드 기본값보다 우선하므로, 45 보다 작은 값이 남아 있으면 배포해도 그대로다.
- **코드(이번 수정):** fallback 은 `fetch_arrivals_strict` 를 쓴다. 응답한 정류장이 하나도 없으면 원래 TAGO 오류를 올려 노선 실패로 집계하고, 코드 22 를 받으면 남은 정류장을 부르지 않는다.
- **코드(기본값):** arrival 기본 휴식을 7s → **45s** 로 올렸다(소유자 승인 2027-01-01). 근거는 [api-usage §3](../../guide/api-usage.md).
- **코드(예비 출처):** 울산이 코드 22 로 답하거나 정류장이 2분 넘게 답하지 않으면 국토부 버스도착정보(data.go.kr 15098530)로 대신한다(소유자 결정 2027-01-01, [api-usage §2.4](../../guide/api-usage.md)). 화면은 남은 시간에서 조회 뒤 흐른 시간을 뺀다.
- **남은 일:** 한도 증량 신청, fallback 이 `bus_arrival_cache` 를 읽는 방안은 미결정. 45s 간격의 통과 기록 재현율은 측정하지 않았다. 한 사이클의 조회 시간(18곳+14곳)이 15초를 넘으면 호출이 한 번 실패할 때 두 사이클이 120초를 넘어 그 정류장의 통과 판정 상태를 버린다. 국토부 도착정보의 이 계정 일일 한도와 울산이 풀린 뒤의 실제 복귀는 확인하지 못했다.

## 4. 회귀 테스트

- `tests/api_clients/test_composite_location.py::test_fallback_all_stops_failed_reraises_tago_error`
- `tests/api_clients/test_composite_location.py::test_fallback_stops_calling_after_quota_exceeded`
- `tests/api_clients/test_composite_location.py::test_cycle_counts_route_as_failed_when_fallback_fails`
- `tests/crawler/test_arrival_call_budget.py` — 기본 휴식값으로 24시간을 돌린 호출 수가 한도에서 대체 조회 몫(3만)을 뺀 값 이하이고, 한 번 실패해도 통과 판정 간격 안이며, CLI 와 폴러의 기본값이 같다.
- `tests/crawler/test_arrival_fallback.py` — 평소에는 국토부를 부르지 않고, 코드 22 면 같은 회차에 모두 대신하며, 종일 막혀도 하루 상한 안이고, 울산이 풀리면 돌아간다.
