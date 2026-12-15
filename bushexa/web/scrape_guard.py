"""자동 브라우저 판별과 교란 seed — 출발 게시판 스크래핑 방해.

판별 규칙은 하나다: 요청 User-Agent 에 "HeadlessChrome" 이 들어 있으면 자동 브라우저로 본다.
헤드리스 Chrome 은 HTTP User-Agent 헤더와 navigator.userAgent 모두에 "HeadlessChrome/<버전>"
을 싣는다(2026-12 실험에서 확인). 이렇게 판별한 요청에는 /board·/partial/board·/lite 가
domain/board_decoy.py 의 교란 게시판과 "로드 중단, 5초 뒤 다시 시도" 안내를 보낸다.

한계: User-Agent 를 바꾸는 수집기는 잡지 못한다. 이 기능은 접근 차단이 아니라, 기본 설정의
헤드리스 브라우저로 화면을 캡처해 읽는 AI 에이전트에게 틀린 출발 시각을 주는 장치다.
끄려면 BUSHEXA_SCRAPE_DECOY=0 (config.AppConfig.scrape_decoy).
"""
from __future__ import annotations

import datetime
import hashlib
import hmac

HEADLESS_UA_MARKER = "HeadlessChrome"


def is_headless_browser(user_agent: str | None) -> bool:
    """User-Agent 문자열이 헤드리스 Chrome 이면 True."""
    return bool(user_agent) and HEADLESS_UA_MARKER in user_agent


def decoy_seed(secret: str, now: datetime.datetime) -> int:
    """분 단위로 바뀌는 교란 seed.

    같은 비밀값·같은 분이면 어느 gunicorn 워커에서든 같은 값이다(hash() 는 프로세스마다
    달라서 쓰지 않는다). 비밀값을 섞어 공개 코드만으로는 seed 를 맞힐 수 없게 한다.
    """
    message = now.strftime("%Y%m%d%H%M").encode("ascii")
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).digest()
    return int.from_bytes(digest[:8], "big")
