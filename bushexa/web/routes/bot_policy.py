"""robots.txt 와 AI 도구용 안내 페이지(/ai-notice).

- /robots.txt: 이름을 밝히는 AI 수집기(scrape_guard.ROBOTS_AI_AGENTS)는 사이트 전체, 나머지는 /admin/ 만
  막는다. 모든 응답에는 X-Robots-Tag: noindex, noarchive 가 붙는다(web/app.py).
- /ai-notice: _base.html 의 숨김 안내(partial/ai_notice.html) 끝에 적힌 주소. 사람 화면에는 이 주소가
  보이지 않으므로, 여기로 오는 요청은 숨김 안내를 읽은 AI 도구(또는 그 답을 본 사용자)다.
  k 는 scrape_guard.notice_key 값(발급 분-서명)이라 언제 읽힌 안내인지 알 수 있다. 접근은
  bushexa.log 에 남기고, 응답은 같은 안내문이다.
"""
from __future__ import annotations

import logging

from flask import Blueprint, Response, current_app, render_template, request

from bushexa.web.scrape_guard import notice_key_issued_at, robots_txt

log = logging.getLogger(__name__)

bp = Blueprint("bot_policy", __name__)


@bp.route("/robots.txt", methods=["GET"])
def robots() -> Response:
    """AI 수집기 차단 robots.txt."""
    return Response(robots_txt(), mimetype="text/plain")


@bp.route("/ai-notice", methods=["GET"])
def ai_notice() -> str:
    """숨김 안내의 주소. 접근을 기록하고 안내문을 돌려준다."""
    key = request.args.get("k", "")[:64]
    config = current_app.config["BUSHEXA_CONFIG"]
    issued = notice_key_issued_at(config.session_secret, key) if key else None
    log.warning(
        "AI 안내 주소 접근: k=%r 발급=%s UA=%r Referer=%r",
        key, issued or "-", request.headers.get("User-Agent", ""), request.headers.get("Referer", ""),
    )
    return render_template("ai_notice_page.html")
