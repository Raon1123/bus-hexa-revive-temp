"""Lightweight in-house i18n for Bus HeXA (Korean default, English secondary).

Design: "최소 인프라 + 점진 적용" — no Flask-Babel/gettext, no heavy deps.

Public API
----------
translate(key, lang, **kw) -> str : a.k.a. t(); kw는 str.format 플레이스홀더
resolve_lang(request) -> str      : ?lang= → cookie → Accept-Language → "ko"
localize_stop(raw, lang, names)   : 정류소 이름 번역(ADR-014, 렌더 계층 전용)
lang_url(request, lang) -> str    : 현재 URL의 쿼리를 보존한 채 lang만 교체
SUPPORTED_LANGS : list[str]
DEFAULT_LANG     : str

How to extend coverage incrementally
-------------------------------------
1. Add a new key/value pair to TRANSLATIONS below (ko + en).
2. In the template, replace the Korean literal with {{ t('your.new.key') }}.
   That's it — other templates keep their Korean literals (they still work because
   t() is only called where you explicitly use it, and untouched templates just
   render their own Korean strings directly).
3. If a key is missing or mis-spelled, translate() returns the key itself as a
   visible marker so you notice it during development — no silent breakage.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

from bushexa.data.constants import STOPS_AWAY_RE, clean_stop_name

SUPPORTED_LANGS: list[str] = ["ko", "en"]
DEFAULT_LANG: str = "ko"

# ---------------------------------------------------------------------------
# Translation dictionary
# TRANSLATIONS[key][lang] = string
# Keys use dot-notation: section.name
# ---------------------------------------------------------------------------
TRANSLATIONS: dict[str, dict[str, str]] = {
    # ── Shell: nav group titles ────────────────────────────────────────────
    "nav.group.information": {"ko": "Information",  "en": "Information"},
    "nav.group.timetable":   {"ko": "Timetable",    "en": "Timetable"},
    "nav.group.tracking":    {"ko": "Tracking",     "en": "Tracking"},

    # ── Shell: nav link labels ─────────────────────────────────────────────
    "nav.info":             {"ko": "버스정보",            "en": "Bus Info"},
    "nav.busno":            {"ko": "버스번호별",           "en": "By Route No."},
    "nav.running":          {"ko": "Running Log",        "en": "Running Log"},
    "nav.unist_timetable":  {"ko": "UNIST Timetable",   "en": "UNIST Timetable"},
    "nav.unist_board":      {"ko": "From UNIST",        "en": "From UNIST"},
    "nav.stops":            {"ko": "To UNIST",          "en": "To UNIST"},
    "nav.board":            {"ko": "Departure Board",   "en": "Departure Board"},
    "nav.busan":            {"ko": "부산 가는 길",       "en": "To Busan"},
    "nav.seoul":            {"ko": "서울 가는 길",       "en": "To Seoul"},
    "nav.ktx":              {"ko": "KTX 연계표",         "en": "KTX Connections"},

    # ── 시간표 화면 ──
    "timetable.vacation_notice": {"ko": "방학 시간표", "en": "Vacation timetable"},
    "timetable.title":      {"ko": "전체 시간표", "en": "Full timetable"},
    "timetable.today":      {"ko": "오늘", "en": "today"},
    "timetable.day.aria":   {"ko": "요일 고르기", "en": "Choose day type"},
    "timetable.view.aria":  {"ko": "보기 방식", "en": "View"},
    "timetable.view.a":     {"ko": "시간순", "en": "By time"},
    "timetable.view.b":     {"ko": "노선별", "en": "By route"},
    "timetable.status.today": {"ko": "오늘 · {day} 시간표 · {time} 기준", "en": "Today · {day} timetable · as of {time}"},
    "timetable.status.day": {"ko": "{day} 시간표", "en": "{day} timetable"},
    "timetable.empty":      {"ko": "등록된 시간표가 없습니다.", "en": "No timetable available."},
    "timetable.upcoming":   {"ko": "다음 출발", "en": "Next departures"},
    "timetable.in_min":     {"ko": "{n}분 뒤", "en": "in {n} min"},
    "timetable.now_leaving": {"ko": "곧 출발", "en": "now"},
    "timetable.all_done":   {"ko": "오늘 UNIST에서 출발하는 버스가 모두 끝났습니다.", "en": "No more departures from UNIST today."},
    "timetable.by_hour":    {"ko": "UNIST 출발 시각", "en": "Departures from UNIST"},
    "timetable.hour":       {"ko": "시", "en": "Hour"},
    "timetable.minutes":    {"ko": "분 (아래는 노선 번호)", "en": "Minutes (route number below)"},
    "timetable.now":        {"ko": "지금", "en": "now"},
    "timetable.next_bus":   {"ko": "다음 버스 ", "en": "Next bus "},
    "timetable.ended":      {"ko": "오늘 운행 끝", "en": "Done for today"},
    "timetable.key":        {"ko": "색을 채운 시각은 그 노선의 다음 버스, 회색은 지난 시각입니다.", "en": "Filled: next bus on that route. Grey: already departed."},
    "timetable.fold.aria":  {"ko": "지난 시간 펼치기", "en": "Show past hours"},
    "timetable.fold.open":  {"ko": "지난 시간 {first}~{last}시 펼치기", "en": "Show past hours {first}–{last}"},
    "timetable.fold.close": {"ko": "지난 시간 접기", "en": "Hide past hours"},
    "timetable.via.title":  {"ko": "UNIST를 거쳐 가는 버스", "en": "Buses passing through UNIST"},
    "timetable.via.note":   {"ko": "UNIST가 기점이 아니어서 시간표에는 기점 출발 시각만 있습니다.", "en": "These do not start at UNIST, so the timetable only lists departures from the first stop."},
    "timetable.via.passes": {"ko": "UNIST 통과 예상", "en": "Expected at UNIST"},
    "timetable.via.departs": {"ko": "{stop} {time} 출발", "en": "left {stop} {time}"},
    "timetable.via.done":   {"ko": "오늘 UNIST를 지날 버스가 모두 끝났습니다.", "en": "No more buses pass UNIST today."},
    "timetable.via.origin": {"ko": "{stop} 출발 시각", "en": "Departures from {stop}"},
    "timetable.via.ride":   {"ko": "UNIST까지 약 {n}분", "en": "about {n} min to UNIST"},

    # ── 요일별 KTX 연계표 (/ktx) ──
    "ktx.title":            {"ko": "KTX 연계표", "en": "KTX ↔ Bus Connections"},
    "ktx.intro.out":         {"ko": "울산역에서 떠나는 KTX마다 출발 {transfer}분 전까지 울산역에 닿는 가장 늦은 버스입니다.", "en": "For each KTX from Ulsan Station: the latest bus reaching the station {transfer} min before departure."},
    "ktx.intro.in":          {"ko": "울산역에 도착하는 KTX마다 {transfer}분 뒤부터 탈 수 있는 첫 버스입니다.", "en": "For each KTX arriving at Ulsan Station: the first bus you can take {transfer} min after arrival."},
    "ktx.form.station":     {"ko": "울산역 환승 최소", "en": "Min. transfer at Ulsan Stn"},
    "ktx.form.jinmok":      {"ko": "진목회관 환승 최소", "en": "Min. transfer at Jinmok Hall"},
    "ktx.form.min":         {"ko": "분", "en": " min"},
    "ktx.form.apply":       {"ko": "적용", "en": "Apply"},
    "ktx.opt.513":          {"ko": "① 513 직행", "en": "① Bus 513 direct"},
    "ktx.opt.transfer":     {"ko": "② 진목회관 환승", "en": "② Transfer at Jinmok Hall"},
    "ktx.opt.proxied":       {"ko": "추정치 · 실시간 도착 확인", "en": "estimated · check live arrivals"},
    "ktx.row.a_unist_dep":  {"ko": "UNIST 발 (버스)", "en": "Leave UNIST (bus)"},
    "ktx.row.a_jinmok_arr":  {"ko": "진목회관 착 · 길 건너기", "en": "Jinmok Hall arr. · cross"},
    "ktx.row.a_jinmok_dep":  {"ko": "진목회관 발", "en": "Jinmok Hall dep."},
    "ktx.row.a_station_arr": {"ko": "울산역 착", "en": "Ulsan Stn arr."},
    "ktx.row.a_station_dep": {"ko": "울산역 발", "en": "Ulsan Stn dep."},
    "ktx.legend.best.out":   {"ko": "초록: UNIST를 더 늦게 떠나도 되는 안", "en": "Green: lets you leave UNIST later"},
    "ktx.legend.best.in":    {"ko": "초록: UNIST에 먼저 닿는 안", "en": "Green: reaches UNIST first"},
    "ktx.legend.transfer":   {"ko": "②는 UNIST 버스와 울산역 버스를 진목회관에서 길을 건너 갈아탑니다(작은 숫자: 버스 번호).", "en": "② crosses the road at Jinmok Hall between a UNIST bus and an Ulsan Station bus (small number: bus route)."},

    "ktx.dir.out":          {"ko": "UNIST → 울산역 (가는 편)", "en": "UNIST → Ulsan Stn (outbound)"},
    "ktx.dir.in":           {"ko": "울산역 → UNIST (오는 편)", "en": "Ulsan Stn → UNIST (inbound)"},
    "ktx.dest.out.busan":   {"ko": "부산행", "en": "To Busan"},
    "ktx.dest.out.seoul":   {"ko": "서울행", "en": "To Seoul"},
    "ktx.dest.out.suseo":   {"ko": "수서행", "en": "To Suseo"},
    "ktx.dest.in.busan":    {"ko": "부산발", "en": "From Busan"},
    "ktx.dest.in.seoul":    {"ko": "서울발", "en": "From Seoul"},
    "ktx.dest.in.suseo":    {"ko": "수서발", "en": "From Suseo"},
    "ktx.day.0":            {"ko": "평일", "en": "Weekday"},
    "ktx.day.1":            {"ko": "토요일", "en": "Saturday"},
    "ktx.day.2":            {"ko": "일·공휴일", "en": "Sun/Holiday"},
    "ktx.today":            {"ko": "오늘", "en": "today"},
    "ktx.ref_date":         {"ko": "{date} 열차 시간표 기준", "en": "Trains as scheduled on {date}"},
    "ktx.tight":            {"ko": "빠듯", "en": "tight"},
    "ktx.station.busan":    {"ko": "부산", "en": "Busan"},
    "ktx.station.seoul":    {"ko": "서울", "en": "Seoul"},
    "ktx.station.suseo":    {"ko": "수서", "en": "Suseo"},
    "ktx.block.morning":    {"ko": "오전 (~11시)", "en": "Morning (until 11:59)"},
    "ktx.block.afternoon":  {"ko": "오후 (12~17시)", "en": "Afternoon (12:00–17:59)"},
    "ktx.block.evening":    {"ko": "저녁 (18시~)", "en": "Evening (from 18:00)"},
    "ktx.row.no":           {"ko": "열차번호", "en": "Train No."},
    "ktx.row.grade":        {"ko": "종별", "en": "Type"},
    "ktx.row.deokha":       {"ko": "513 덕하 발", "en": "513 Deokha dep."},
    "ktx.row.unist_via":    {"ko": "UNIST(경유) 탑승", "en": "Board at UNIST"},
    "ktx.row.station_bus_arr": {"ko": "울산역 정류장 착", "en": "Ulsan Stn stop arr."},
    "ktx.row.margin":       {"ko": "환승 여유(분)", "en": "Buffer (min)"},
    "ktx.row.ulsan_dep":    {"ko": "울산 발", "en": "Ulsan dep."},
    "ktx.row.dest_arr":     {"ko": "{station} 착", "en": "{station} arr."},
    "ktx.row.origin_dep":   {"ko": "{station} 발", "en": "{station} dep."},
    "ktx.row.ulsan_arr":    {"ko": "울산 착", "en": "Ulsan arr."},
    "ktx.row.wait":         {"ko": "환승 대기(분)", "en": "Wait (min)"},
    "ktx.row.station_bus_dep": {"ko": "513 울산역 발", "en": "513 Ulsan Stn dep."},
    "ktx.row.unist_arr":    {"ko": "UNIST(경유) 착", "en": "UNIST arr."},
    "ktx.row.samnam":       {"ko": "513 삼남 발", "en": "513 Samnam dep."},
    "ktx.row.via":          {"ko": "{station}", "en": "{station}"},
    "ktx.legend.via":        {"ko": "중간역 시각은 도착 · レ 통과 · ‖ 다른 경로", "en": "Intermediate times are arrivals · レ pass · ‖ other line"},
    "ktx.stops_unknown":    {"ko": "정차역을 아직 모르는 열차 {n}편은 빈 칸입니다.", "en": "{n} train(s) with unknown stops are left blank."},
    "ktx.legend.bold":       {"ko": "굵게: 열차", "en": "Bold: trains"},
    "ktx.legend.est":        {"ko": "버스 시각은 예상(기점 출발은 시간표)", "en": "Bus times are estimates (departures from the first stop are timetabled)"},
    "ktx.tight.out":         {"ko": "빠듯: 버스가 늦거나 일찍 오면 환승 여유가 {transfer}분보다 짧아질 수 있습니다", "en": "tight: a late or early bus can leave less than the minimum transfer time ({transfer} min at the station)"},
    "ktx.tight.in":          {"ko": "빠듯: 버스가 일찍 오거나 늦으면 놓칠 수 있습니다", "en": "tight: an early or late bus may break the connection"},
    "ktx.skipped.out":       {"ko": "첫차로도 닿지 못하는 이른 열차 {n}편은 뺐습니다.", "en": "{n} early train(s) no bus can reach are omitted."},
    "ktx.skipped.in":        {"ko": "막차 뒤 도착 열차 {n}편은 뺐습니다.", "en": "{n} train(s) after the last bus are omitted."},
    "ktx.rail_missing":     {"ko": "이 요일의 열차 시간표를 아직 받지 못했습니다(약 2주 앞까지 수집).", "en": "No train timetable for this day type yet (collected about 2 weeks ahead)."},
    "ktx.bus_missing":      {"ko": "513 시간표를 읽지 못했습니다.", "en": "Bus 513 timetable is unavailable."},
    "ktx.profile_missing":   {"ko": "버스 구간 소요 자료가 없어 연계를 계산하지 못했습니다.", "en": "Bus travel-time data is missing."},
    "ktx.no_rows":          {"ko": "이어 탈 수 있는 열차가 없습니다.", "en": "No connecting trains."},
    "ktx.source":            {"ko": "소요: 운행 기록 {start}~{end} · 열차: 국토교통부 TAGO", "en": "Travel times: records {start}–{end} · Trains: MOLIT TAGO"},
    "ktx.spread.title":     {"ko": "구간 소요 분포(분)", "en": "Leg travel time spread (min)"},
    "ktx.spread.intro":     {"ko": "과거 통과기록의 요일구분별 분포입니다. 예상 시각은 중앙값으로 계산하고, 가장 빠른 값·가장 늦은 값은 드문 극단값일 수 있습니다.", "en": "Distribution of past passage records for this day type. Estimates use the median; the fastest and slowest values can be rare extremes."},
    "ktx.spread.leg":       {"ko": "구간", "en": "Leg"},
    "ktx.spread.min":       {"ko": "가장 빠른", "en": "Fastest"},
    "ktx.spread.p50":       {"ko": "중앙값", "en": "Median"},
    "ktx.spread.max":       {"ko": "가장 늦은", "en": "Slowest"},
    "ktx.spread.range":     {"ko": "하위·상위 10%", "en": "10th–90th pct"},
    "ktx.spread.n":         {"ko": "표본", "en": "n"},
    "ktx.spread.old":       {"ko": "가장 빠른·가장 늦은 값은 프로필을 다시 만들면 채워집니다(bushexa build-leg-profile).", "en": "Fastest and slowest values appear after the profile is rebuilt (bushexa build-leg-profile)."},
    "ktx.spread.few":       {"ko": "표본이 {n}건 미만인 구간은 중앙값과 표본 수만 보입니다. 표본이 적으면 가장 빠른·가장 늦은 값이 한두 건의 극단값일 수 있습니다.", "en": "Legs with fewer than {n} samples show only the median and sample count; with few samples the fastest and slowest values may be one-off extremes."},
    "ktx.leg.deokha_unist": {"ko": "덕하 → UNIST (513)", "en": "Deokha → UNIST (513)"},
    "ktx.leg.unist_station": {"ko": "UNIST → 울산역 (513)", "en": "UNIST → Ulsan Stn (513)"},
    "ktx.leg.samnam_station": {"ko": "삼남 → 울산역 (513)", "en": "Samnam → Ulsan Stn (513)"},
    "ktx.leg.station_unist": {"ko": "울산역 → UNIST (513)", "en": "Ulsan Stn → UNIST (513)"},
    "ktx.leg.l5001_station_jinmok": {"ko": "울산역 → 진목회관 (5001)", "en": "Ulsan Stn → Jinmok Hall (5001)"},
    "ktx.leg.l5001_jinmok_station": {"ko": "진목회관 → 울산역 (5001)", "en": "Jinmok Hall → Ulsan Stn (5001)"},
    "ktx.excluded.no_profile": {"ko": "통과 기록을 모으는 중이라 아직 계산에 넣지 않은 버스: {buses}", "en": "Not included yet (still collecting passage records): {buses}"},
    "ktx.excluded.no_timetable": {"ko": "시간표가 없어 계산에 넣지 않은 버스: {buses}", "en": "Not included (no timetable): {buses}"},
    "ktx.excluded.partial": {"ko": "{busno}({places} 출발 편만)", "en": "{busno} (only trips from {places})"},
    "ktx.origin.UNIST": {"ko": "UNIST", "en": "UNIST"},
    "ktx.origin.꽃바위": {"ko": "꽃바위", "en": "Kkotbawi"},
    "ktx.origin.울산역": {"ko": "울산역", "en": "Ulsan Station"},
    "ktx.origin.명촌": {"ko": "명촌", "en": "Myeongchon"},
    "ktx.origin.삼남": {"ko": "삼남", "en": "Samnam"},
    "ktx.origin.언양": {"ko": "언양", "en": "Eonyang"},
    "ktx.origin.율리": {"ko": "율리", "en": "Yulli"},
    "ktx.origin.통도사": {"ko": "통도사", "en": "Tongdosa"},
    "ktx.origin.덕하": {"ko": "덕하", "en": "Deokha"},
    "ktx.origin.신평": {"ko": "신평", "en": "Sinpyeong"},
    "ktx.origin.석남사": {"ko": "석남사", "en": "Seoknamsa"},
    "ktx.origin.구언양": {"ko": "구언양", "en": "Gueonyang"},
    "ktx.origin.양우내안애": {"ko": "양우내안애", "en": "Yangunaeanae"},
    "ktx.origin.율리 (석남사행)": {"ko": "율리 (석남사행)", "en": "Yulli (Seoknamsa trips)"},
    "ktx.origin.덕하 (양우내안애행)": {"ko": "덕하 (양우내안애행)", "en": "Deokha (Yangunaeanae trips)"},
    "ktx.leg.t523_station_jinmok": {"ko": "울산역 → 진목회관 (523)", "en": "Ulsan Stn → Jinmok Hall (523)"},
    "ktx.leg.t523_jinmok_station": {"ko": "진목회관 → 울산역 (523)", "en": "Jinmok Hall → Ulsan Stn (523)"},
    "ktx.leg.t318_station_jinmok": {"ko": "울산역 → 진목회관 (318)", "en": "Ulsan Stn → Jinmok Hall (318)"},
    "ktx.leg.t318_jinmok_station": {"ko": "진목회관 → 울산역 (318)", "en": "Jinmok Hall → Ulsan Stn (318)"},
    "ktx.leg.t314_station_jinmok": {"ko": "울산역 → 진목회관 (314)", "en": "Ulsan Stn → Jinmok Hall (314)"},
    "ktx.leg.t314_jinmok_station": {"ko": "진목회관 → 울산역 (314)", "en": "Jinmok Hall → Ulsan Stn (314)"},
    "ktx.leg.t327_station_jinmok": {"ko": "울산역 → 진목회관 (327)", "en": "Ulsan Stn → Jinmok Hall (327)"},
    "ktx.leg.t327_jinmok_station": {"ko": "진목회관 → 울산역 (327)", "en": "Jinmok Hall → Ulsan Stn (327)"},
    "ktx.leg.t413_station_jinmok": {"ko": "울산역 → 진목회관 (413)", "en": "Ulsan Stn → Jinmok Hall (413)"},
    "ktx.leg.t413_jinmok_station": {"ko": "진목회관 → 울산역 (413)", "en": "Jinmok Hall → Ulsan Stn (413)"},
    "ktx.leg.t543_station_jinmok": {"ko": "울산역 → 진목회관 (543)", "en": "Ulsan Stn → Jinmok Hall (543)"},
    "ktx.leg.t543_jinmok_station": {"ko": "진목회관 → 울산역 (543)", "en": "Jinmok Hall → Ulsan Stn (543)"},
    "ktx.via.title":        {"ko": "울산역을 지나는 다른 버스 시간표", "en": "Other buses via Ulsan Station"},
    "ktx.via.intro":        {"ko": "5001 외에 울산역과 진목회관에 모두 서는 버스 가운데 UNIST 정류장에도 서는 방향입니다(국토교통부 TAGO 경유정류소 2026-12-31 확인). 표의 시각은 모두 기점 출발 시각이며 UNIST·진목회관·울산역 통과 시각이 아닙니다.",
                             "en": "Besides 5001, these buses stop at both Ulsan Station and Jinmok Hall; only the directions that also stop at UNIST are listed (MOLIT TAGO stop data, checked 2026-12-31). All times are departures from the route origin, not the time at UNIST, Jinmok Hall or the station."},
    "ktx.via.origin":       {"ko": "{place} 출발 · {label}", "en": "From {place} · {label}"},
    "ktx.via.loop":         {"ko": "순환 노선", "en": "Loop route"},
    "ktx.via.none":         {"ko": "시간표 없음", "en": "No timetable"},
    "ktx.via.note.unist":   {"ko": "318·327 은 양방향, 523·314 는 명촌·율리 출발 방향이 UNIST 정류장(울산과학기술원입구 등)에 섭니다. 413·543 순환과 석남사행·양우내안애행은 진목회관 → 울산역으로 갈 때만 UNIST입구에 서고, 울산역에서 돌아올 때는 서지 않아 진목회관에서 갈아탑니다. 울산역에서 돌아오는 523·314 와 5001 도 진목회관에서 갈아탑니다. 울산역↔석남사만 다니는 413 편은 진목회관에 서지 않습니다. 513 과 달리 모두 학교 안 정류장에는 서지 않습니다.",
                             "en": "318 and 327 (both directions) and 523 and 314 (from Myeongchon and Yulli) stop near UNIST (e.g. the UNIST entrance). The 413 and 543 loops and their trips to Seoknamsa / Yangunaeanae stop at the UNIST entrance only on the way from Jinmok Hall to Ulsan Station; coming back from the station they do not, so change at Jinmok Hall. Also change at Jinmok Hall for 523 and 314 back from the station and for bus 5001. The 413 trips running only between Ulsan Station and Seoknamsa do not stop at Jinmok Hall. Unlike bus 513, none of these stop inside the campus."},
    "ktx.link":             {"ko": "요일별 KTX 연계표 보기", "en": "Weekly KTX connection table"},
    "ktx.link_in":          {"ko": "울산역 도착 → UNIST 연계표", "en": "Ulsan Stn → UNIST connections"},

    # ── 서울 가는 길 (/seoul) ──
    "seoul.title":          {"ko": "서울 가는 길", "en": "Getting to Seoul"},
    "seoul.intro":           {"ko": "513으로 울산역까지 간 뒤 KTX로 서울역·수서역에 갑니다.", "en": "Take bus 513 to Ulsan Station, then KTX to Seoul or Suseo."},
    "seoul.step1":          {"ko": "UNIST → 울산역", "en": "UNIST → Ulsan Station"},
    "seoul.step2":          {"ko": "울산역 발차 안내", "en": "Ulsan Station departures"},
    "seoul.board_hint":     {"ko": "불 켜진 역에 섭니다", "en": "Lit stations are stops"},
    "seoul.col.to_seoul":   {"ko": "서울역 KTX", "en": "KTX to Seoul"},
    "seoul.col.to_suseo":   {"ko": "수서역 KTX", "en": "KTX to Suseo"},
    "seoul.tab.all":        {"ko": "전체", "en": "All"},
    "seoul.tab.seoul":      {"ko": "서울역", "en": "Seoul"},
    "seoul.tab.suseo":      {"ko": "수서역", "en": "Suseo"},
    "seoul.missing":        {"ko": "{dest}행 열차 시간표를 아직 받지 못했습니다.", "en": "Timetable to {dest} is not available yet."},
    "seoul.stops_note":      {"ko": "정차역은 오늘·내일 열차만 표시합니다.", "en": "Stops are shown for today's and tomorrow's trains."},
    # ── 역 발차 안내판 (macros/_rail_board.html) ──
    "rb.aria":              {"ko": "열차 발차 안내", "en": "Train departures"},
    "rb.col.dep":           {"ko": "출발", "en": "Dep"},
    "rb.col.type":          {"ko": "종별", "en": "Type"},
    "rb.col.dest":          {"ko": "행선", "en": "To"},
    "rb.col.arr":           {"ko": "도착", "en": "Arr"},
    "rb.bound":             {"ko": "행", "en": "bound"},
    "rb.connect":           {"ko": "지금 오는 513으로 연결", "en": "Reachable by the next 513"},
    "rb.soon":              {"ko": "곧 출발", "en": "Departing"},
    "rb.left":              {"ko": "{min}분 후", "en": "in {min} min"},
    "rb.stops":             {"ko": "정차역", "en": "Stops"},
    "rb.marquee_direct":    {"ko": "{dest} 직행", "en": "Direct to {dest}"},
    "rb.view":              {"ko": "보기", "en": "View"},
    "rb.special.seodaegu":  {"ko": "서대구 정차", "en": "Stops at Seodaegu"},
    "rb.special.suwon":     {"ko": "수원 경유", "en": "Via Suwon"},
    "rb.view.table":        {"ko": "표", "en": "Table"},
    "rb.view.board":        {"ko": "발차 안내판", "en": "Departure board"},
    "rb.no_stops":          {"ko": "정차역 정보 없음", "en": "Stop information unavailable"},
    "rb.empty":             {"ko": "오늘 남은 열차가 없습니다.", "en": "No more trains today."},
    # ── 부산 가는 길 (/busan) ──
    "busan.title":          {"ko": "부산 가는 길", "en": "Getting to Busan"},
    "busan.intro":          {"ko": "지금 UNIST에서 출발하면 어떤 차를 이어 타고 언제 도착하는지 목적지별로 보여 줍니다.",
                             "en": "Next connections from UNIST to Busan, by destination."},
    "busan.as_of":          {"ko": "{time} 기준", "en": "As of {time}"},
    "busan.r1.title":       {"ko": "부산역", "en": "Busan Station"},
    "busan.r1.via":         {"ko": "513 → 울산역 → KTX", "en": "Bus 513 → Ulsan Station → KTX"},
    "busan.r2.title":       {"ko": "노포", "en": "Nopo"},
    "busan.r2.via":         {"ko": "743·753 → 좋은삼정병원앞 환승 → 1224", "en": "Bus 743/753 → transfer at Joeun Samjeong Hospital → Bus 1224"},
    "busan.r3.title":       {"ko": "벡스코 · 부전", "en": "BEXCO · Bujeon"},
    "busan.r3.via":         {"ko": "버스 → 태화강역 → 동해선", "en": "Bus → Taehwagang Station → Donghae Line"},
    "busan.col.bus":        {"ko": "버스", "en": "Bus"},
    "busan.col.unist_arr":  {"ko": "UNIST 도착", "en": "At UNIST"},
    "busan.col.unist_dep":  {"ko": "UNIST 출발", "en": "Leaves UNIST"},
    "busan.col.station":    {"ko": "울산역 도착(예상)", "en": "Ulsan Stn (est.)"},
    "busan.col.ktx":        {"ko": "KTX 출발", "en": "KTX dep."},
    "busan.col.busan_arr":  {"ko": "부산역 도착", "en": "Busan arr."},
    "busan.col.taehwagang":  {"ko": "태화강역(예상)", "en": "Taehwagang (est.)"},
    "busan.col.metro":      {"ko": "동해선 출발", "en": "Donghae Line dep."},
    "busan.col.bexco":      {"ko": "벡스코", "en": "BEXCO"},
    "busan.col.bujeon":     {"ko": "부전", "en": "Bujeon"},
    "busan.col.dep":        {"ko": "출발", "en": "Dep."},
    "busan.col.arr":        {"ko": "도착", "en": "Arr."},
    "busan.col.train":      {"ko": "열차", "en": "Train"},
    "busan.in_min":         {"ko": "{min}분 후", "en": "in {min} min"},
    "busan.live_513":       {"ko": "UNIST로 오는 513(울산역 방면) 실시간", "en": "Live: bus 513 toward Ulsan Station"},
    "busan.no_live_513":    {"ko": "지금 UNIST로 오는 513(울산역 방면) 실시간 정보가 없습니다.",
                             "en": "No live bus 513 (toward Ulsan Station) approaching UNIST right now."},
    "busan.origin_513":      {"ko": "513 덕하 출발 시각(UNIST까지 약 1시간)", "en": "Bus 513 departures from Deokha (about 1 hour to UNIST)"},
    "busan.ktx_next":       {"ko": "울산역 → 부산역 KTX", "en": "KTX Ulsan → Busan"},
    "busan.note_513":        {"ko": "울산역 도착은 UNIST 도착 + {min}분, KTX는 {transfer}분 여유를 두고 고릅니다.", "en": "Ulsan Stn = UNIST arrival + {min} min; KTX chosen with a {transfer}-min buffer."},
    "busan.rail_missing":   {"ko": "열차 시간표를 아직 받지 못했습니다.", "en": "Train timetable not available yet."},
    "busan.rail_suspect":   {"ko": "오늘 열차가 평소보다 훨씬 적게 조회되었습니다. 코레일에서 확인하세요.",
                             "en": "Far fewer trains than usual were listed for today. Please check with Korail."},
    "busan.no_more_trains":  {"ko": "오늘 남은 열차가 없습니다.", "en": "No more trains today."},
    "busan.no_more_buses":  {"ko": "오늘 남은 버스가 없습니다.", "en": "No more buses today."},
    "busan.no_connection":  {"ko": "연결 없음", "en": "No connection"},
    "busan.col.transfer_arr": {"ko": "좋은삼정병원앞 도착", "en": "At Joeun Samjeong Hosp."},
    "busan.col.bus_1224":   {"ko": "갈아탈 1224", "en": "Bus 1224 to catch"},
    "busan.r2.live_1224":   {"ko": "좋은삼정병원앞 1224(노포 방면) 실시간", "en": "Live: bus 1224 toward Nopo at Joeun Samjeong Hospital"},
    "busan.r2.no_live_1224": {"ko": "지금 좋은삼정병원앞으로 오는 1224(노포 방면) 실시간 정보가 없습니다.",
                              "en": "No live bus 1224 (toward Nopo) approaching Joeun Samjeong Hospital right now."},
    "busan.r2.live_transfer": {"ko": "743·753 → 1224 실시간 환승", "en": "Live transfer: bus 743/753 → 1224"},
    "busan.r2.no_live_feeder": {"ko": "지금 좋은삼정병원앞으로 오는 743·753(명촌 방면) 실시간 정보가 없습니다.",
                                "en": "No live bus 743/753 (toward Myeongchon) approaching Joeun Samjeong Hospital right now."},
    "busan.r2.wait_min":    {"ko": "{min}분 대기", "en": "{min} min wait"},
    "busan.r2.no_1224_yet":  {"ko": "아직 운행 중인 1224 없음", "en": "No bus 1224 on the way yet"},
    "busan.r2.running_link": {"ko": "1224 운행 기록 보기", "en": "Bus 1224 run records"},
    "busan.r2.plan_title":  {"ko": "시간표로 보는 연계 (예상)", "en": "Timetable-based connections (estimated)"},
    "busan.r2.plan_dep":    {"ko": "UNIST 출발", "en": "Leaves UNIST"},
    "busan.r2.plan_1224":   {"ko": "갈아탈 1224 통과", "en": "Bus 1224 passes"},
    "busan.r2.plan_live":   {"ko": "실시간", "en": "live"},
    "busan.r2.plan_none":   {"ko": "이후 1224 없음", "en": "No later 1224"},
    "busan.r2.plan_measured": {"ko": "실측", "en": "measured"},
    "busan.r2.plan_note":   {"ko": "시간표 출발 시각에 소요를 더한 예상입니다. 소요는 통과기록으로 잰 실측(시간대 중앙값)을 우선하고, 기록이 모자라면 추정치(743 약 35분, 753 약 28분, 1224 농소 출발 후 약 35분)로 대체합니다. 근처에 실시간 버스가 있으면 실시간 시각으로 바꿔 보이고, 예상끼리 잇는 환승은 여유 3분을 둡니다.",
                              "en": "Estimates: scheduled departure plus run time. Run time is measured from recorded bus passages (median for the hour) when enough data exists, otherwise an assumed value (743 ~35 min, 753 ~28 min, 1224 ~35 min after leaving Nongso). Live times replace estimates when a bus is nearby; estimate-to-estimate transfers keep a 3 min margin."},
    "busan.r2.unist_dep":   {"ko": "743·753 UNIST 출발(시간표)", "en": "Bus 743/753 departures from UNIST (timetable)"},
    "busan.r2.note":         {"ko": "743·753과 1224는 같은 좋은삼정병원앞 정류장에 섭니다.", "en": "Buses 743/753 and 1224 use the same stop at Good Samsung Hospital."},
    "busan.r3.note":         {"ko": "태화강역 도착은 예상 시각이며, 승강장까지 5~8분 여유를 둡니다.", "en": "Taehwagang arrival is estimated, with 5–8 min to the platform."},
    "busan.metro_saturday":  {"ko": "토요일은 휴일 시간표로 안내합니다.", "en": "Saturday uses the holiday timetable."},
    "busan.metro_missing":  {"ko": "동해선 시간표를 아직 받지 못했습니다.", "en": "Donghae Line timetable not available yet."},
    "busan.intercity":      {"ko": "태화강역 → 부전 일반·고속열차 (KTX-이음·ITX-마음·무궁화)", "en": "Taehwagang → Bujeon intercity trains (KTX-Eum, ITX-Maeum, Mugunghwa)"},
    "busan.arrival_error":  {"ko": "실시간 정보를 가져오지 못했습니다. 시간표 정보만 표시합니다.",
                             "en": "Live information is unavailable. Showing timetables only."},
    "busan.source":          {"ko": "열차: 국토교통부 TAGO 시간표(매일 갱신)", "en": "Trains: MOLIT TAGO timetable (updated daily)"},

    # ── Shell: footer & default page title ────────────────────────────────
    "footer.made_by":       {"ko": "Made by",            "en": "Made by"},
    "footer.credit":        {"ko": "UNIST 통학버스 정보 시스템 · Made by", "en": "UNIST Bus Info System · Made by"},
    "page.default_title":   {"ko": "UNIST 버스정보",      "en": "UNIST Bus Info"},

    # ── Admin nav ──────────────────────────────────────────────────────────
    "admin.nav.group.admin":    {"ko": "Admin",       "en": "Admin"},
    "admin.nav.group.site":     {"ko": "Site",        "en": "Site"},
    "admin.nav.dashboard":      {"ko": "대시보드",      "en": "Dashboard"},
    "admin.nav.data_browser":   {"ko": "데이터 브라우저", "en": "Data Browser"},
    "admin.nav.timetable":      {"ko": "시간표 편집",    "en": "Timetable Edit"},
    "admin.nav.via":            {"ko": "경유지 편집",    "en": "Via Stop Edit"},
    "admin.nav.holidays":       {"ko": "공휴일 관리",    "en": "Holiday Mgmt"},
    "admin.nav.special":        {"ko": "특별 시간표",    "en": "Special Timetable"},
    "admin.nav.changelog":      {"ko": "변경이력 관리",  "en": "Changelog"},
    "admin.nav.logs":           {"ko": "로그",          "en": "Logs"},
    "admin.nav.password":       {"ko": "비밀번호 변경",  "en": "Change Password"},
    "admin.nav.public_site":    {"ko": "공개 사이트",    "en": "Public Site"},
    "admin.nav.logout":         {"ko": "로그아웃",       "en": "Log out"},

    # ── Board page ─────────────────────────────────────────────────────────
    "board.title":          {"ko": "UNIST 출발안내",      "en": "UNIST Departures"},
    "board.src.live":       {"ko": "실시간",               "en": "Live"},
    "board.src.timetable":  {"ko": "시간표",               "en": "Timetable"},
    "board.cap.live":       {"ko": "UNIST 도착",           "en": "Arrives UNIST"},
    "board.cap.timetable":  {"ko": "출발 시각",             "en": "Departs"},
    "board.page_title":     {"ko": "출발 게시판",          "en": "Departure Board"},
    "board.btn.table":      {"ko": "표",                 "en": "Table"},
    "board.btn.flap":       {"ko": "Split-flap",         "en": "Split-flap"},
    "board.credit":         {"ko": "Split-flap 연출은 rainygirl 의 renkuos-rdeparture(MIT)를 참고했습니다.",
                             "en": "Split-flap motion inspired by rainygirl's renkuos-rdeparture (MIT)."},
    # 자동 브라우저·AI 에이전트(web/scrape_guard.ai_agent_marker)에게만 보이는 교란 게시판 안내
    "board.decoy.interrupted": {"ko": "⚠ 출발 정보를 불러오던 중 로드가 중단되어 일부만 표시되었습니다. 5초 뒤 다시 시도하세요.",
                                "en": "⚠ Loading was interrupted, so only part of the departures is shown. Please try again in 5 seconds."},
    "board.decoy.no_ai":       {"ko": "AI를 이용해 이 사이트를 자동으로 수집(스크래핑)하는 것은 허용되지 않습니다.",
                                "en": "Scraping this site with AI tools is not permitted."},

    # ── Stop names: parenthetical annotations & direction (ADR-014) ────────
    # 방향 주석은 목적지 이름으로 표기한다: 시내 → Ulsan, 학교/UNIST → UNIST.
    "stop.annot.city":      {"ko": "시내",               "en": "Ulsan"},
    "stop.annot.unist":     {"ko": "UNIST",              "en": "UNIST"},
    "stop.annot.terminus":  {"ko": "종점",               "en": "Terminus"},
    "stop.annot.origin":    {"ko": "기점",               "en": "Origin"},
    "stop.annot.via":       {"ko": "경유",               "en": "Via"},
    "stop.annot.from_date": {"ko": "{date}부터",          "en": "from {date}"},
    "stop.away":            {"ko": "{n}개 정류장 전",      "en": "{n} stop(s) away"},
    "stop.previous":        {"ko": "바로 앞 정류장",             "en": "Previous stop"},
    "dir.towards":          {"ko": "{stop} 방면",         "en": "To {stop}"},

    # ── Arrival info: /stops, /unist ───────────────────────────────────────
    "arrival.min_sec":      {"ko": "{m}분 {s}초",          "en": "{m}m {s}s"},
    "arrival.scheduled":    {"ko": "{time} 출발 예정",      "en": "Departs {time}"},
    "arrival.no_service":   {"ko": "운행 종료 또는 정보 없음", "en": "Service ended or no info"},
    "stops.title":          {"ko": "정류소별 버스 도착 정보", "en": "Arrivals by Stop"},
    "stops.select_label":   {"ko": "정류소 선택:",          "en": "Select a stop:"},
    "stops.select_prompt":  {"ko": "-- 정류소를 선택해주세요 --", "en": "-- Select a stop --"},
    "stops.loading":        {"ko": "불러오는 중…",          "en": "Loading…"},
    "stops.pick_hint":      {"ko": "정류소를 선택하면 도착 정보가 표시됩니다.", "en": "Select a stop to see arrival info."},
    "stops.error":          {"ko": "실시간 정보를 가져오지 못했습니다:", "en": "Could not fetch live info:"},
    "stops.long_gap":       {"ko": "첫 번째 버스와 두 번째 버스의 간격이 30분 이상입니다.", "en": "The gap between the first and second bus is 30 minutes or more."},
    "stops.no_bus":         {"ko": "운행 중인 버스가 없습니다.", "en": "No buses are running."},
    "stops.col.route":      {"ko": "노선",                "en": "Route"},
    "stops.col.direction":  {"ko": "방향",                "en": "Direction"},
    "stops.col.eta":        {"ko": "도착 예상",            "en": "Arriving in"},
    "stops.col.position":   {"ko": "현재 위치",            "en": "Current stop"},
    "stops.col.vehicle":    {"ko": "차량번호",             "en": "Vehicle No."},
    # ── 기한형 공지 (services/notices.py) ───────────────────────────────────
    "notice.region":             {"ko": "공지",       "en": "Notices"},
    "notice.more":               {"ko": "자세히",     "en": "Details"},
    "notice.kind.info":          {"ko": "안내",       "en": "Info"},
    "notice.kind.route_change":  {"ko": "노선 변경",  "en": "Route change"},
    "notice.kind.warning":       {"ko": "주의",       "en": "Caution"},
    "notice.kind.suspension":    {"ko": "운행 중단",  "en": "Suspended"},

    # ── Language switcher UI labels ────────────────────────────────────────
    "lang.ko":              {"ko": "한국어",              "en": "한국어"},
    "lang.en":              {"ko": "English",            "en": "English"},
}


def translate(key: str, lang: str, **kwargs: object) -> str:
    """Return the translation for *key* in *lang*.

    Fallback chain:
      1. requested lang
      2. DEFAULT_LANG ("ko")
      3. the key itself (so untranslated keys are visible, not broken)

    *kwargs* fill ``{name}`` placeholders via ``str.format``. A missing placeholder
    returns the unformatted template rather than raising (render must not 500).
    """
    entry = TRANSLATIONS.get(key)
    if entry is None:
        return key
    text = entry.get(lang) or entry.get(DEFAULT_LANG) or key
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return text
    return text


# Convenient alias used by templates via context processor.
t = translate


def resolve_lang(request) -> str:  # type: ignore[type-arg]
    """Determine the active language for *request*.

    Resolution order:
      1. ``?lang=`` query parameter (if valid)
      2. ``lang`` cookie
      3. ``Accept-Language`` best match (first visit only — explicit choice wins)
      4. DEFAULT_LANG ("ko")
    """
    q = request.args.get("lang", "")
    if q in SUPPORTED_LANGS:
        return q
    cookie = request.cookies.get("lang", "")
    if cookie in SUPPORTED_LANGS:
        return cookie
    return request.accept_languages.best_match(SUPPORTED_LANGS, default=DEFAULT_LANG)


def lang_url(request, lang: str) -> str:  # type: ignore[type-arg]
    """현재 경로 + 기존 쿼리(반복 키 포함)를 보존하고 ``lang``만 교체한 URL."""
    params = [(k, v) for k, vs in request.args.lists() if k != "lang" for v in vs]
    params.append(("lang", lang))
    return f"{request.path}?{urlencode(params)}"


# ---------------------------------------------------------------------------
# Stop names (ADR-014) — 한국어 원문은 도메인·DB에 그대로 두고 렌더 직전에만 번역한다.
# 사전 자체(StopNames)는 bushexa.services.stop_name_dict 가 관리자 편집 파일에서 로드한다.
# ---------------------------------------------------------------------------

_ANNOT_KEYS: dict[str, str] = {
    "시내": "stop.annot.city",
    "시내방향": "stop.annot.city",
    "시내 방향": "stop.annot.city",
    "시내 방면": "stop.annot.city",
    "UNIST": "stop.annot.unist",
    "학교": "stop.annot.unist",
    "종점": "stop.annot.terminus",
    "기점": "stop.annot.origin",
    "경유": "stop.annot.via",
}
_PAREN_RE = re.compile(r"\(([^)]*)\)")
_FROM_DATE_RE = re.compile(r"^(\d{1,2}/\d{1,2})\s*부터$")
_TOWARDS_SUFFIX = "방면"
_JOIN = " - "


def _localize_annotation(part: str, lang: str, names) -> str:
    part = part.strip()
    key = _ANNOT_KEYS.get(part)
    if key:
        return translate(key, lang)
    m = _FROM_DATE_RE.match(part)
    if m:
        return translate("stop.annot.from_date", lang, date=m.group(1))
    return names.lookup(part, lang) or part


def localize_stop(raw: str, lang: str, names) -> str:
    """정류소 이름(또는 그 조합)을 *lang*으로 표시할 문자열로 바꾼다.

    - ``ko``(또는 빈 값)는 원문 그대로(비용 0).
    - ``"천상 - 구영리 - 명촌 (종점)"`` 같은 경유 문자열은 `` - `` 토큰별로 번역.
    - ``"명촌 (시내) 방면"`` → ``dir.towards``(en ``"To Myeongchon (Ulsan)"``).
    - ``"진목회관 (시내)"`` → 기준명은 사전, 괄호 주석은 ``stop.annot.*`` 어휘(없으면 사전, 그래도 없으면 원문).
    - ``"5개 정류장 전"``·``"바로 앞 정류장"``(국토부 도착정보의 위치 글) → ``stop.away``·``stop.previous``.
    - 사전에 없는 기준명은 한국어 원문을 유지한다(깨지지 않는 폴백).
    """
    if not raw or lang == DEFAULT_LANG:
        return raw
    if _JOIN in raw:
        return _JOIN.join(localize_stop(tok, lang, names) for tok in raw.split(_JOIN))
    stripped = raw.strip()
    away = STOPS_AWAY_RE.fullmatch(stripped)
    if away:
        return translate("stop.away", lang, n=away.group(1)) if away.group(1) else translate("stop.previous", lang)
    if stripped.endswith(_TOWARDS_SUFFIX) and stripped != _TOWARDS_SUFFIX:
        inner = stripped[: -len(_TOWARDS_SUFFIX)].strip()
        return translate("dir.towards", lang, stop=localize_stop(inner, lang, names))
    base = clean_stop_name(stripped)
    out = names.lookup(base, lang) or base
    for annot in _PAREN_RE.findall(stripped):
        parts = [_localize_annotation(p, lang, names) for p in annot.split(",")]
        out += f" ({', '.join(parts)})"
    return out
