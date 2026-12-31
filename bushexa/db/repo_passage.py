"""stop_passage 저장소 — 울산 도착정보로 판정한 정류장 통과 기록(명세 04 §3.0).

``bus_timelog``(TAGO 위치 기반)와 섞지 않는다. 시각은 ``bus_timelog.idx`` 와 같은 KST 벽시계
``YYYYMMDD_HH:MM:SS`` 다.
"""
from __future__ import annotations

from collections.abc import Iterable

from bushexa.db.connection import placeholder_for_conn
from bushexa.time_utils import KST

TIME_FORMAT = "%Y%m%d_%H:%M:%S"


def _stamp(at) -> str:
    return (at.astimezone(KST) if at.tzinfo else at).strftime(TIME_FORMAT)


class StopPassageRepo:
    def __init__(self, conn):
        self.conn = conn
        self._ph = placeholder_for_conn(conn)

    def insert_batch(self, events: Iterable) -> int:
        """``crawler.stop_passage.StopPassage`` 들을 한 트랜잭션으로 적는다. 실패하면 rollback 후 raise."""
        marks = ", ".join([self._ph] * 7)
        sql = (f"INSERT INTO stop_passage (passed_at, stop_id, route_id, route_name, vehicle_number, "
               f"first_seen_at, first_stops_left) VALUES ({marks})")
        cur = self.conn.cursor()
        count = 0
        try:
            for e in events:
                cur.execute(sql, (_stamp(e.passed_at), e.stop_id, e.route_id, e.route_name,
                                  e.vehicle_number, _stamp(e.first_seen_at), e.first_stops_left))
                count += 1
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return count
