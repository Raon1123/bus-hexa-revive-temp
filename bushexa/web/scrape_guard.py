"""자동 브라우저·AI 에이전트 판별, 교란 seed, AI 안내 주소 키 — 출발 게시판 스크래핑 방해.

판별은 요청 User-Agent 만 본다(ai_agent_marker). 표지는 셋이다.
- "HeadlessChrome": 헤드리스 Chrome 은 HTTP User-Agent 헤더와 navigator.userAgent 모두에
  "HeadlessChrome/<버전>" 을 싣는다(2026-12 실험에서 확인).
- "Claude/<숫자>": Claude 데스크톱 앱의 내장 브라우저. 2026-12-15 운영 로그에서
  "... Claude/19.9903.1 Chrome/156.0.8078.129 Safari/537.36 MSIX" 로 기록되었다. 일반 Chrome 과 달리
  HeadlessChrome 표지가 없어 그 전에는 교란되지 않았다. 사람이 이 앱의 브라우저로 열어도 같은 UA 다.
- AI_UA_MARKERS: 이름을 밝히는 AI 수집기·대리 조회 UA(Claude-User, ChatGPT-User, GPTBot 등).
판별한 요청에는 /board·/partial/board·/lite 가 domain/board_decoy.py 의 교란 게시판과
"로드 중단, 5초 뒤 다시 시도" 안내를 보낸다.

한계: User-Agent 를 바꾸거나 사람의 브라우저를 그대로 쓰는 에이전트(브라우저 확장 등)는 잡지 못한다.
그런 요청에는 robots.txt 와 _base.html 의 숨김 안내(partial/ai_notice.html)만 닿는다.
이 기능은 접근 차단이 아니라, AI 에이전트에게 틀린 출발 시각을 주는 장치다.
끄려면 BUSHEXA_SCRAPE_DECOY=0 (config.AppConfig.scrape_decoy).
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import re

HEADLESS_UA_MARKER = "HeadlessChrome"

# Claude 데스크톱 앱 내장 브라우저의 "Claude/19.9903.1". "Claude-User/1.0" 같은 하이픈 이름과는
# 앞 글자로 구별한다(그 이름들은 AI_UA_MARKERS 가 잡는다).
CLAUDE_DESKTOP_MARKER = "Claude/"
_CLAUDE_DESKTOP_RE = re.compile(r"(?<![\w-])Claude/\d")

# 이름을 밝히는 AI 수집기·대리 조회 UA. 대소문자는 가리지 않는다. 검색 엔진(Googlebot 등)과
# curl 은 넣지 않는다 — curl 은 컨테이너 healthcheck 와 운영자 점검이 쓴다.
AI_UA_MARKERS: tuple[str, ...] = (
    "Claude-User", "ClaudeBot", "Claude-SearchBot", "anthropic-ai",
    "ChatGPT-User", "GPTBot", "OAI-SearchBot",
    "PerplexityBot", "Perplexity-User",
    "MistralAI-User", "DuckAssistBot", "cohere-ai",
    "meta-externalagent", "meta-externalfetcher",
    "Bytespider", "CCBot", "Amazonbot",
)

# robots.txt 에서 사이트 전체를 막는 AI 수집기 이름. AI_UA_MARKERS 와 겹치지만 같지 않다:
# Google-Extended·Applebot-Extended 는 robots.txt 에만 쓰는 이름이라 요청 UA 에는 나오지 않고,
# HeadlessChrome·Claude 데스크톱은 robots.txt 를 읽지 않는다.
ROBOTS_AI_AGENTS: tuple[str, ...] = (
    "GPTBot", "ChatGPT-User", "OAI-SearchBot",
    "ClaudeBot", "Claude-User", "Claude-SearchBot", "anthropic-ai",
    "PerplexityBot", "Perplexity-User",
    "Google-Extended", "Applebot-Extended",
    "meta-externalagent", "meta-externalfetcher",
    "Bytespider", "CCBot", "Amazonbot", "cohere-ai", "MistralAI-User", "DuckAssistBot",
)


def is_headless_browser(user_agent: str | None) -> bool:
    """User-Agent 문자열이 헤드리스 Chrome 이면 True."""
    return bool(user_agent) and HEADLESS_UA_MARKER in user_agent


def ai_agent_marker(user_agent: str | None) -> str | None:
    """User-Agent 가 자동 브라우저·AI 에이전트면 걸린 표지(로그에 남긴다), 아니면 None."""
    if not user_agent:
        return None
    if HEADLESS_UA_MARKER in user_agent:
        return HEADLESS_UA_MARKER
    if _CLAUDE_DESKTOP_RE.search(user_agent):
        return CLAUDE_DESKTOP_MARKER
    lowered = user_agent.lower()
    for marker in AI_UA_MARKERS:
        if marker.lower() in lowered:
            return marker
    return None


def robots_txt() -> str:
    """robots.txt 본문: ROBOTS_AI_AGENTS 는 전체, 그 밖의 수집기는 /admin/ 만 막는다.

    검색 엔진은 막지 않는다. 막으면 페이지를 읽지 못해 X-Robots-Tag noindex(web/app.py)도 보지 못하고,
    이미 색인된 주소가 검색 결과에 남는다.
    """
    lines = ["# Bus HeXA: AI crawlers and AI assistants may not collect this site.", ""]
    lines += [f"User-agent: {name}" for name in ROBOTS_AI_AGENTS]
    lines += ["Disallow: /", "", "User-agent: *", "Disallow: /admin/", ""]
    return "\n".join(lines)


def decoy_seed(secret: str, now: datetime.datetime) -> int:
    """분 단위로 바뀌는 교란 seed.

    같은 비밀값·같은 분이면 어느 gunicorn 워커에서든 같은 값이다(hash() 는 프로세스마다
    달라서 쓰지 않는다). 비밀값을 섞어 공개 코드만으로는 seed 를 맞힐 수 없게 한다.
    """
    message = now.strftime("%Y%m%d%H%M").encode("ascii")
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).digest()
    return int.from_bytes(digest[:8], "big")


def _notice_sig(secret: str, stamp: str) -> str:
    message = f"ai-notice|{stamp}".encode("ascii")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()[:8]


def notice_key(secret: str, now: datetime.datetime) -> str:
    """숨김 안내에 적는 /ai-notice?k= 값: "발급 분(YYYYMMDDHHMM)-서명 8자리".

    상태를 저장하지 않고도 /ai-notice 가 우리가 적어 준 값인지, 언제 읽힌 안내인지 알 수 있다.
    """
    stamp = now.strftime("%Y%m%d%H%M")
    return f"{stamp}-{_notice_sig(secret, stamp)}"


def notice_key_issued_at(secret: str, key: str) -> str | None:
    """notice_key 가 만든 값이면 발급 분(YYYYMMDDHHMM), 형식이 다르거나 서명이 틀리면 None."""
    stamp, sep, sig = key.partition("-")
    if not (sep and len(stamp) == 12 and stamp.isascii() and stamp.isdigit() and len(sig) == 8):
        return None
    if not hmac.compare_digest(sig.encode("utf-8"), _notice_sig(secret, stamp).encode("ascii")):
        return None
    return stamp
