"""CLI ktx-connections 출력 검증 — 로컬 파일만 읽는다."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from bushexa import cli
from bushexa.config import AppConfig
from bushexa.time_utils import KST, KSTClock, get_weekday

ROOT = Path(__file__).resolve().parents[2]


def test_cli_prints_transfer_bus_numbers_and_excluded_buses(tmp_path, monkeypatch, capsys):
    """② 줄에 두 버스 번호를 적고, 통과 기록이 없어 빠진 버스를 따로 알린다(실제 시간표·프로필)."""
    monkeypatch.setenv("BUSHEXA_TIMETABLE_DIR", str(ROOT / "data" / "timetable"))
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    shutil.copy(ROOT / "tests" / "fixtures" / "ktx" / "leg_profile_before_passages.json",
                data_dir / "ktx_leg_profile.json")
    today = KSTClock().now().date()
    day = today.isoformat()
    train = {"no": "69", "grade": "KTX", "dep": f"{day}T12:00:00+09:00", "arr": f"{day}T12:20:00+09:00"}
    (data_dir / "rail_timetable.json").write_text(json.dumps({"version": 1, "metro": {}, "trains": {
        "pairs": {"NATH13717-NAT014445": {"dates": {day: {"trains": [train]}}}}}}), encoding="utf-8")
    config = AppConfig(api_key="k", database_url="sqlite:///:memory:", session_secret="s",
                       manager_password_path=tmp_path / "pw.txt", data_dir=data_dir,
                       tz=KST, log_level="INFO", log_dir=tmp_path / "logs")
    monkeypatch.setattr(cli, "_load_config", lambda: config)

    assert cli.main(["ktx-connections", "--dir", "out", "--day", str(get_weekday(today, set()))]) == 0
    out = capsys.readouterr().out
    assert "통과 기록을 모으는 중이라 아직 계산에 넣지 않은 버스: " in out and "523" in out
    assert "→ 5001 " in out and "② UNIST " in out
