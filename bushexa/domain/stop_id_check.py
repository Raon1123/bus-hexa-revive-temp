"""constants 의 정류장 ID·순번을 TAGO 노선별 경유정류소 목록과 대조한다(순수 함수, 외부 호출 없음).

노선 개편 때 정류장 ID 가 바뀌면 옛 ID 를 둔 정류장의 통과가 조용히 기록되지 않는다. 결과는 사람이
읽고 change-playbooks §1 절차로 고친다 — 여기서 constants 를 고치지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass

from bushexa.data import constants as c


@dataclass(frozen=True)
class Expected:
    """constants 한 곳이 기대하는 것. ``route_id`` 가 None 이면 노선과 짝이 없는 정류장 목록."""

    route_id: str | None
    stop_id: str
    source: str
    order: int | None = None


def expected_from_constants() -> list[Expected]:
    """정류장 ID 를 담은 상수를 모두 (노선, 정류장, 순번) 기대값으로 편다."""
    out: list[Expected] = []
    for source, table in (("ROUTEID", c.ROUTEID), ("EXTRA_TRACKED_ROUTES", c.EXTRA_TRACKED_ROUTES),
                          ("VIA_STATION_ROUTES", c.VIA_STATION_ROUTES)):
        out += [Expected(route_id, stop, source)
                for route_id, meta in table.items() for stop in meta[3]]
    for route_id, (_bus, _key, origin, orders) in c.PASSAGE_TRIP_ROUTES.items():
        out.append(Expected(route_id, origin, "PASSAGE_TRIP_ROUTES"))
        out += [Expected(route_id, stop, "PASSAGE_TRIP_ROUTES", order) for stop, order in orders.items()]
    for source, legs in (("KTX_LEGS", c.KTX_LEGS), ("BUSAN_NOPO_LEGS", c.BUSAN_NOPO_LEGS)):
        out += [Expected(route_id, stop, f"{source}[{leg}]")
                for leg, (route_id, start, end) in legs.items() for stop in (start, end)]
    out += [Expected(route_id, c.BUSAN_NOPO_TRANSFER_STOP_ID, "BUSAN_NOPO_TRANSFER_STOP_ID")
            for route_id in (*c.BUSAN_NOPO_FEEDER_ROUTE_IDS, c.BUSAN_1224_ROUTE_ID)]
    for source, stops in (("STOP_IDS", c.STOP_IDS), ("SERACH_STOPS", c.SERACH_STOPS),
                          ("PASSAGE_STOPS", c.PASSAGE_STOPS), ("PASSAGE_AUX_STOPS", c.PASSAGE_AUX_STOPS),
                          ("UNIST_STOP_IDS", sorted(c.UNIST_STOP_IDS)),
                          ("ULSAN_STATION_STOP_IDS", sorted(c.ULSAN_STATION_STOP_IDS))):
        out += [Expected(None, stop, source) for stop in stops]
    return out


def _candidates(stops, name: str, order: int | None) -> list[dict]:
    """같은 노선 목록에서 이름이 같은(없으면 괄호를 지운 이름이 같은) 정류장. 기대 순번에 있는 것을 앞에."""
    if not name:
        return []
    found = [s for s in stops if s.node_name == name]
    if not found:
        cleaned = c.clean_stop_name(name)
        found = [s for s in stops if c.clean_stop_name(s.node_name) == cleaned]
    return [{"stop_id": s.node_id, "name": s.node_name, "order": s.node_ord}
            for s in sorted(found, key=lambda s: (s.node_ord != order, s.node_ord))]


def compare(actual, expected, *, targets, route_meta, names=None,
            unserved=c.STOP_CHECK_UNSERVED) -> tuple[list[dict], list[dict]]:
    """(불일치, 확인 필요) 를 돌려준다.

    ``actual`` 은 조회에 성공한 노선만 담은 ``{route_id: [경유 정류장(node_id·node_name·node_ord)]}``,
    ``targets`` 는 조회하려던 route_id 전체다. 조회하지 않았거나 조회에 실패한 노선의 기대값은 보지 않는다.
    노선과 짝이 없는 목록은 대상 노선을 모두 조회했을 때만 본다.
    """
    names = c.STOP_IDS if names is None else names
    targets = set(targets)
    rows: dict[tuple, dict] = {}

    def add(key, source, **fields):
        row = rows.setdefault(key, {**fields, "sources": []})
        if source not in row["sources"]:
            row["sources"].append(source)

    for e in expected:
        if e.route_id not in actual or (e.route_id, e.stop_id) in unserved:
            continue
        stops = actual[e.route_id]
        orders = sorted(s.node_ord for s in stops if s.node_id == e.stop_id)
        if orders and (e.order is None or e.order in orders):
            continue
        kind = "order" if orders else "missing"
        meta = route_meta.get(e.route_id, ("", ""))
        name = names.get(e.stop_id, "")
        add((e.route_id, e.stop_id, e.order if orders else None), e.source,
            route_id=e.route_id, bus=meta[0], direction=meta[1], stop_id=e.stop_id, name=name,
            kind=kind, expected_order=e.order, actual_orders=orders,
            candidates=[] if orders else _candidates(stops, name, e.order))
    # 순번이 있는 상수와 없는 상수가 같은 정류장을 가리키면, 없어진 정류장 한 줄에 순번을 남긴다.
    for e in expected:
        row = rows.get((e.route_id, e.stop_id, None))
        if row and e.order is not None and row["expected_order"] is None:
            row["expected_order"] = e.order
    mismatches = list(rows.values())

    if not targets <= set(actual):
        return mismatches, []
    seen = {s.node_id for stops in actual.values() for s in stops}
    # 조회 대상이 아닌 노선(413·543 변형)에만 딸린 정류장은 없는 것이 정상일 수 있어 뺀다.
    in_targets = {e.stop_id for e in expected if e.route_id in targets}
    skip = {e.stop_id for e in expected if e.route_id and e.route_id not in targets} - in_targets
    skip |= {stop for _route, stop in unserved} | {r["stop_id"] for r in mismatches}
    rows = {}
    for e in expected:
        if e.route_id is None and e.stop_id not in seen and e.stop_id not in skip:
            add(e.stop_id, e.source, route_id=None, bus="", direction="", stop_id=e.stop_id,
                name=names.get(e.stop_id, ""), kind="missing", expected_order=None,
                actual_orders=[], candidates=[])
    return mismatches, list(rows.values())
