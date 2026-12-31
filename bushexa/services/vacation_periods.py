"""방학 기간 저장소 — ``<data_dir>/vacation_periods.json``. 관리자 화면이 쓰고 시간표 선택이 읽는다.

형식: ``[{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}]``. 양끝 날짜를 포함하며 여러 개를 둘 수 있다.

``services/crawl_settings.py`` 와 같은 검증 방식이다:

- 저장은 엄격 — 형식 오류·종료일이 시작일보다 앞·기존 기간과 겹치면 ValueError.
- 읽기는 관대 — 파일이 없으면 빈 목록. 파손·형식 오류는 경고 로그를 남기고 그 값을 버린다.

gunicorn 워커가 둘 이상이므로 추가·삭제는 ``locked_update_json`` 으로 한다.
"""
from __future__ import annotations

import logging
import re
from datetime import date
from pathlib import Path

from bushexa.fileio import locked_update_json, read_json

logger = logging.getLogger("bushexa.services.vacation_periods")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def default_vacation_path(data_dir) -> Path:
    """방학 기간 파일 경로."""
    return Path(data_dir) / "vacation_periods.json"


def _parse(entry) -> tuple[date, date]:
    """``{"start", "end"}`` 1건을 (시작, 끝) 날짜로. 위반 시 ValueError."""
    values = []
    for name, label in (("start", "시작일"), ("end", "종료일")):
        raw = entry.get(name) if isinstance(entry, dict) else None
        if not (isinstance(raw, str) and _DATE_RE.match(raw)):
            raise ValueError(f"{label} 형식은 YYYY-MM-DD 입니다: {raw!r}")
        try:
            values.append(date.fromisoformat(raw))
        except ValueError:
            raise ValueError(f"{label}이 없는 날짜입니다: {raw!r}") from None
    start, end = values
    if end < start:
        raise ValueError(f"종료일({end})이 시작일({start})보다 앞입니다")
    return start, end


def _valid_periods(data) -> list[dict]:
    """읽은 값에서 형식이 맞는 기간만 시작일 순으로. 버린 항목은 경고한다."""
    if not isinstance(data, list):
        logger.warning("방학 기간 파일의 최상위 값이 목록이 아닙니다(방학 없음으로 처리)")
        return []
    out = []
    for entry in data:
        try:
            start, end = _parse(entry)
        except ValueError as exc:
            logger.warning("방학 기간 항목 무시: %s", exc)
            continue
        out.append({"start": start.isoformat(), "end": end.isoformat()})
    return sorted(out, key=lambda p: p["start"])


class VacationPeriodStore:
    """``vacation_periods.json`` 읽기·추가·삭제."""

    def __init__(self, path):
        self.path = Path(path)

    def load(self) -> list[dict]:
        """저장된 기간 목록(시작일 순). 파일 부재·파손이면 빈 목록."""
        return _valid_periods(read_json(self.path, [], warn_label="방학 기간", logger=logger))

    def is_vacation(self, day: date) -> bool:
        """``day`` 가 어느 방학 기간 안(양끝 포함)인지."""
        iso = day.strftime("%Y-%m-%d")
        return any(p["start"] <= iso <= p["end"] for p in self.load())

    def add(self, start: str, end: str) -> None:
        """기간을 더한다. 형식 오류·역순·겹침이면 ValueError 를 내고 파일을 바꾸지 않는다."""
        new_start, new_end = _parse({"start": start, "end": end})

        def _mutate(data):
            periods = _valid_periods(data)
            for p in periods:
                old_start, old_end = _parse(p)
                if new_start <= old_end and old_start <= new_end:
                    raise ValueError(f"기존 방학 기간({p['start']} ~ {p['end']})과 겹칩니다")
            periods.append({"start": start, "end": end})
            return sorted(periods, key=lambda p: p["start"])

        locked_update_json(self.path, _mutate, default=[], logger=logger)

    def remove(self, start: str, end: str) -> bool:
        """같은 시작·종료일의 기간을 지운다. 없으면 False."""
        target = {"start": start, "end": end}
        if target not in self.load():
            return False
        locked_update_json(self.path, lambda data: [p for p in _valid_periods(data) if p != target],
                           default=[], logger=logger)
        return True
