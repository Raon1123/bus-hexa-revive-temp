"""Flask application factory (P4 W1).

create_app(config) -> Flask
- Registers blueprints (W2 board_bp, future blueprints).
- Sets session cookie security flags (S1: HttpOnly, SameSite=Lax, Secure if HTTPS).
- Uses config.session_secret as SECRET_KEY (S7: no hardcoding).
- Template/static folders under bushexa/web/ (not package root).
- Seeds a CSRF-ready session token on every request so Set-Cookie is emitted
  (session write required for cookie headers; also lays the S5 groundwork).
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
import time
from pathlib import Path

from flask import Flask, g, redirect, request, session, url_for
from flask.sessions import SecureCookieSessionInterface
from flask_compress import Compress
from werkzeug.security import safe_join

from bushexa.config import AppConfig
from bushexa.logging_setup import setup_logging
from bushexa.services.stop_name_dict import get_stop_names
from bushexa.web.i18n import SUPPORTED_LANGS, lang_url, localize_stop, resolve_lang, translate
from bushexa.web.scrape_guard import notice_key
from bushexa.time_utils import get_now
from bushexa.web.timing import record, server_timing_header

_HERE = Path(__file__).parent

# PERF-03: 내용 해시가 파일명에 든 폰트(<이름>.<해시 8자리>.woff2)는 URL 이 곧 버전이다.
_HASHED_FONT_RE = re.compile(r"\.[0-9a-f]{8}\.woff2$")
_IMMUTABLE_CACHE = "public, max-age=31536000, immutable"

# 세션 쿠키·lang 쿠키·Vary: Cookie 를 붙이지 않는 endpoint. 정적 파일과 공지 이미지(PERF-03),
# 그리고 사람이 아닌 클라이언트가 읽는 robots.txt·AI 안내 페이지(routes/bot_policy.py).
_NO_COOKIE_ENDPOINTS = frozenset({
    "static", "notices.notice_image", "bot_policy.robots", "bot_policy.ai_notice",
})


def create_app(config: AppConfig) -> Flask:
    """Construct and return a configured Flask application.

    Parameters
    ----------
    config : AppConfig
        Resolved runtime configuration (frozen dataclass).
    """
    app = Flask(
        __name__,
        template_folder=str(_HERE / "templates"),
        static_folder=str(_HERE / "static"),
    )

    # --- Logging setup (W16) --------------------------------------------
    setup_logging(level=config.log_level, log_dir=config.log_dir)

    # --- Core settings --------------------------------------------------
    app.secret_key = config.session_secret            # S7: from config, never hardcoded

    # --- Session cookie security flags (S1) -----------------------------
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    # Secure flag: driven by config.session_cookie_secure (env: BUSHEXA_SESSION_COOKIE_SECURE).
    # Default False for dev/HTTP environments; set True for HTTPS production deployments.
    # Flask cannot vary SECURE per-request from static config, so this must be set at
    # startup time (W1 §2, S1).
    app.config["SESSION_COOKIE_SECURE"] = config.session_cookie_secure

    # --- 앞단 nginx 뒤의 접속자 주소 (ADR-015) ---------------------------
    # remote_addr 를 쓰는 곳: 로그인 잠금, 감사 로그, gunicorn 접근 로그(같은 environ 을 읽는다).
    if config.trust_proxy:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=0, x_host=0)

    # Stash the config object so blueprints/routes can retrieve it.
    app.config["BUSHEXA_CONFIG"] = config

    # --- A/B 카운터 테이블 생성·JSON 이력 이관(멱등). 실패해도 기동은 계속한다 --------
    # 기록·요약 경로가 "no such table" 때 같은 함수를 다시 부르므로 안전망이 있다.
    try:
        from bushexa.services import route_map_ab
        route_map_ab.ensure_store(route_map_ab.db_path_for(config),
                                  route_map_ab.default_path(config.data_dir),
                                  get_now().date())
    except Exception:  # noqa: BLE001 — 부가 기능이 기동을 막으면 안 된다
        app.logger.exception("route_map_ab 저장소 준비 실패")

    # --- CSRF session token seeding (S5 groundwork) ---------------------
    # Writing to the session forces Flask to emit Set-Cookie on every first
    # response.  This also provides the token storage point for admin POST
    # CSRF enforcement (W10+).  No enforcement happens here — W1/W2 are
    # GET-only, and CSRF is for state-changing admin POSTs only.
    @app.before_request
    def _seed_csrf_token() -> None:
        # 정적 요청은 session 을 읽기만 해도 Flask 가 Vary: Cookie 를 붙이므로 먼저 건너뛴다(PERF-03).
        # 공지 이미지도 immutable 로 나가므로 같은 이유로 세션 쿠키를 붙이지 않는다.
        if request.endpoint in _NO_COOKIE_ENDPOINTS:
            return
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)

    # --- Server-Timing: request wall-clock start (perf 진단) -------------
    # 단계별 구간은 라우트/도메인에서 bushexa.web.timing.span() 으로 누적되고,
    # 전체 소요(total)는 여기서 시작점을 잡아 after_request에서 마감한다.
    @app.before_request
    def _timing_start() -> None:
        g._timing_t0 = time.perf_counter()

    # --- CSRF enforcement for admin state-changing requests (S5) --------
    # All POST/PUT/PATCH/DELETE under /admin/ must supply a matching CSRF
    # token either in the form body (csrf_token) or the X-CSRFToken header.
    # Mismatch or absence → 400.  GET/HEAD/OPTIONS are exempt.
    @app.before_request
    def _csrf_protect() -> None:
        from flask import request as _req, abort as _abort
        if _req.method in ("GET", "HEAD", "OPTIONS", "TRACE"):
            return
        if not _req.path.startswith("/admin/"):
            return
        expected = session.get("csrf_token")
        if not expected:
            _abort(400)
        provided = (
            _req.form.get("csrf_token")
            or _req.headers.get("X-CSRFToken")
        )
        # 타이밍 안전 비교(S5): 단순 != 는 일치 길이에 비례한 비교 시간을 누설한다.
        # bytes로 인코딩 — compare_digest는 비ASCII str(공격자 제어 폼 값)에 TypeError를
        # 던지므로 encode 없이는 400 대신 500이 된다.
        if not provided or not hmac.compare_digest(
                provided.encode("utf-8"), expected.encode("utf-8")):
            _abort(400)

    # --- i18n: language resolution (before_request) ---------------------
    # Resolves ?lang= → cookie → "ko" and stores result in flask.g so the
    # context processor and any route handler can read g.lang without
    # repeating the resolution.
    @app.before_request
    def _resolve_lang() -> None:
        g.lang = resolve_lang(request)

    # --- i18n: context processor ----------------------------------------
    # Exposes `lang`, `t(key, **kw)` and `lang_url(code)` to every template.
    # lang_url keeps the current query string (e.g. /busno?bus=713) when switching.
    @app.context_processor
    def _inject_i18n() -> dict:
        lang = getattr(g, "lang", "ko")
        return {
            "lang": lang,
            "t": lambda key, **kw: translate(key, lang, **kw),
            "lang_url": lambda code: lang_url(request, code),
        }

    # --- AI 안내 주소(web/scrape_guard.notice_key) ------------------------
    # _base.html 의 숨김 안내 끝에 적는 /ai-notice?k=<발급 분-서명>. 렌더할 때마다 계산한다(상태 없음).
    app.jinja_env.globals["ai_notice_url"] = lambda: url_for(
        "bot_policy.ai_notice", k=notice_key(config.session_secret, get_now()),
    )

    # --- 검색 색인 제외 -----------------------------------------------------
    # 검색 노출이 필요 없는 서비스라 모든 응답을 색인·보관하지 않게 한다. robots.txt 는 검색 엔진을
    # 막지 않으므로(routes/bot_policy.py) 검색 엔진이 이 헤더를 읽는다.
    @app.after_request
    def _no_index(response):
        response.headers.setdefault("X-Robots-Tag", "noindex, noarchive")
        return response

    # --- i18n: stop-name filter (ADR-014) -------------------------------
    # {{ name | stop }} — 정류소 이름을 현재 언어로. 사전은 관리자 편집 파일
    # (<data_dir>/stop_names.json) + 시드이며, mtime 캐시라 다른 워커의 저장도 즉시 반영.
    @app.template_filter("stop")
    def _stop_filter(name):
        lang = getattr(g, "lang", "ko")
        if lang == "ko" or not name:
            return name
        return localize_stop(str(name), lang, get_stop_names(config.data_dir))

    # --- 기한형 공지: 공개 화면(endpoint→surface)마다 표시할 공지 --------
    # 부분 갱신(partial)·admin endpoint 는 surface 가 없어 빈 목록. 어떤 오류도
    # 페이지를 깨뜨리지 않도록 삼킨다(공지는 부가 정보).
    @app.context_processor
    def _inject_notices() -> dict:
        from bushexa.services.notices import (
            ENDPOINT_SURFACES, LINK_ENDPOINTS, POLL_SURFACES, NoticeStore,
            default_notices_path, select_notices,
        )
        endpoint = request.endpoint or ""
        if endpoint == "notices.notices_partial":
            # 부분 갱신 요청: ?surface= 로 원래 화면을 지정받는다(POLL_SURFACES 만).
            surface = request.args.get("surface")
            surface = surface if surface in POLL_SURFACES else None
        else:
            surface = ENDPOINT_SURFACES.get(endpoint)
        ctx = {
            "notices": [],
            "notice_link_endpoints": LINK_ENDPOINTS,
            "notice_poll_surface": surface if surface in POLL_SURFACES else None,
        }
        if surface is None:
            return ctx
        try:
            store = NoticeStore(default_notices_path(config.data_dir))
            # 노선을 고른 화면은 라우트가 g.notice_routes 에 **실제로 보여 주는** 노선을 넣는다
            # (예: /busno 는 bus 미지정·오류 시 기본 노선으로 폴백하므로 쿼리값을 쓰면 안 된다).
            ctx["notices"] = select_notices(
                store.load(), surface=surface, now=get_now(),
                lang=getattr(g, "lang", "ko"), routes=getattr(g, "notice_routes", None),
            )
        except Exception as exc:  # noqa: BLE001 — 공지 실패가 페이지를 막으면 안 된다
            app.logger.error("공지 로드 실패: %s", exc)
        return ctx

    # --- i18n: persist lang cookie on valid ?lang= ----------------------
    # Sets a 1-year cookie only when the user explicitly sends ?lang=.
    # This is done in after_request so we always return a response object.
    @app.after_request
    def _persist_lang(response):
        # 정적 응답·robots.txt·AI 안내에는 lang 쿠키·Vary 를 붙이지 않는다(PERF-03).
        if request.endpoint in _NO_COOKIE_ENDPOINTS:
            return response
        q = request.args.get("lang", "")
        if q in SUPPORTED_LANGS:
            response.set_cookie(
                "lang", q,
                max_age=365 * 24 * 3600,
                samesite="Lax",
                httponly=False,  # readable by client JS if needed
            )
        # 같은 URL이 쿠키·Accept-Language에 따라 다른 언어로 렌더되므로 캐시 키에 포함시킨다.
        response.vary.add("Cookie")
        response.vary.add("Accept-Language")
        return response

    # --- 정적 URL 버전(PERF-03) --------------------------------------
    # url_for('static') 에 파일 mtime 정수를 v 로 붙인다. 요청마다 os.stat — 메모리 캐시 금지
    # (규칙 4, 운영은 bind-mount 라 파일이 재시작 없이 바뀐다).
    def _static_file_version(filename: str) -> int | None:
        """정적 파일의 현재 버전(mtime 정수). 없거나 경로 이탈이면 None. 요청마다 os.stat."""
        path = safe_join(app.static_folder, str(filename))
        if path is None:
            return None
        try:
            return int(os.stat(path).st_mtime)
        except OSError:
            return None

    @app.url_defaults
    def _version_static_urls(endpoint, values) -> None:
        if endpoint != "static" or "v" in values or "filename" not in values:
            return
        version = _static_file_version(values["filename"])
        if version is not None:
            values["v"] = version

    # v 가 현재 파일 mtime 과 같거나 해시 폰트명인 정적 200/304 응답만 immutable 1년(PERF-02 §0).
    # Set-Cookie 가 붙은 응답은 공유 캐시에 저장되면 안 되므로 제외한다. 그 밖은 Werkzeug 기본(no-cache+ETag).
    @app.after_request
    def _static_cache_headers(response):
        if request.endpoint == "static" and response.status_code in (200, 304):
            if response.headers.getlist("Set-Cookie"):
                return response
            filename = (request.view_args or {}).get("filename", "")
            v = request.args.get("v", "")
            if (
                (v.isascii() and v.isdigit() and str(_static_file_version(filename)) == v)
                or _HASHED_FONT_RE.search(filename)
            ):
                response.headers["Cache-Control"] = _IMMUTABLE_CACHE
        return response

    # 세션 쿠키는 after_request 가 모두 끝난 뒤 save_session 에서 붙는다. 그 시점에 Set-Cookie 가 있는
    # 정적 응답의 immutable 을 재검증 헤더로 되돌린다(after_request 에서 session 을 읽으면 Vary: Cookie 가 붙는다).
    class _NoImmutableWithCookieInterface(SecureCookieSessionInterface):
        def save_session(self, app_, session_, response):
            super().save_session(app_, session_, response)
            if response.headers.getlist("Set-Cookie") and "immutable" in response.headers.get("Cache-Control", ""):
                response.headers["Cache-Control"] = "no-cache"

    app.session_interface = _NoImmutableWithCookieInterface()

    # --- Server-Timing 응답 헤더 (perf 진단) ----------------------------
    # 라우트/도메인이 span()으로 누적한 구간 + 전체(total)를 직렬화해 헤더로 노출.
    # 브라우저 DevTools Network → 요청 → Timing → "Server Timing" 에서 확인.
    @app.after_request
    def _emit_server_timing(response):
        t0 = getattr(g, "_timing_t0", None)
        if t0 is not None:
            record("total", (time.perf_counter() - t0) * 1000.0)
        header = server_timing_header()
        if header:
            response.headers["Server-Timing"] = header
        return response

    # --- 응답 압축 (PERF-02) -----------------------------------------------
    # gzip 만(단계 6, 500 B 이상, 대상 6형식). 프로세스 메모리 캐시 없음(규칙 4).
    # COMPRESS_STREAMS=True: send_file 응답(style.css·htmx.min.js)이 is_streamed 로 판정되므로 False 면
    # 정적 파일이 압축되지 않는다. SSE 는 형식 목록에 text/event-stream 이 없고 아래 가드로도 건너뛴다.
    app.config.update(
        COMPRESS_ALGORITHM="gzip",
        COMPRESS_ALGORITHM_STREAMING="gzip",
        COMPRESS_LEVEL=6,
        COMPRESS_MIN_SIZE=500,
        COMPRESS_MIMETYPES=[
            "text/html", "text/css", "application/javascript", "text/javascript",
            "image/svg+xml", "application/json",
        ],
        COMPRESS_EVALUATE_CONDITIONAL_REQUEST=True,
        COMPRESS_CACHE_KEY=None,
        COMPRESS_CACHE_BACKEND=None,
        COMPRESS_REGISTER=False,
        COMPRESS_STREAMS=True,
    )
    compress = Compress(app)

    # after_request 는 등록의 역순으로 실행된다. 이 훅은 가장 마지막에 등록하므로 앱 수준 after_request 훅 가운데 가장 먼저 실행된다
    # (블루프린트 훅과 after_this_request 는 그보다 먼저 실행된다):
    # 본문을 바꾸는 훅은 없고, _emit_server_timing 보다 앞이라 Server-Timing 에 압축 시간이 들어가며,
    # 이후 훅(_static_cache_headers·_persist_lang)이 압축된 응답의 헤더를 그대로 다룬다.
    @app.after_request
    def _compress_response(response):
        if response.mimetype == "text/event-stream" or response.headers.get("X-Accel-Buffering") == "no":
            return response
        # 206 은 Content-Range 가 원본 바이트 기준이라 압축하면 본문과 어긋난다.
        # 표현이 Accept-Encoding 에 따라 달라지므로 Vary 는 붙인다.
        if response.status_code == 206:
            response.vary.add("Accept-Encoding")
            return response
        response = compress.after_request(response)
        # 압축된 표현은 바이트 범위 요청의 기준이 될 수 없으므로 Accept-Ranges 를 알리지 않는다.
        if response.headers.get("Content-Encoding") == "gzip":
            response.headers.pop("Accept-Ranges", None)
        return response

    # --- Root redirect --------------------------------------------------
    @app.route("/")
    def index():
        return redirect(url_for("board.departure_board"))

    # --- Blueprint registration -----------------------------------------
    from bushexa.web.routes.board import bp as board_bp
    app.register_blueprint(board_bp)

    from bushexa.web.routes.bot_policy import bp as bot_policy_bp
    app.register_blueprint(bot_policy_bp)

    from bushexa.web.routes.board_lite import bp as board_lite_bp
    app.register_blueprint(board_lite_bp)

    from bushexa.web.routes.busno import bp as busno_bp
    app.register_blueprint(busno_bp)

    from bushexa.web.routes.info import bp as info_bp
    app.register_blueprint(info_bp)

    from bushexa.web.routes.stops import bp as stops_bp
    app.register_blueprint(stops_bp)

    from bushexa.web.routes.unist_board import bp as unist_board_bp
    app.register_blueprint(unist_board_bp)

    from bushexa.web.routes.unist_timetable import bp as unist_timetable_bp
    app.register_blueprint(unist_timetable_bp)

    from bushexa.web.routes.busan import bp as busan_bp
    app.register_blueprint(busan_bp)

    from bushexa.web.routes.seoul import bp as seoul_bp
    app.register_blueprint(seoul_bp)

    from bushexa.web.routes.ktx import bp as ktx_bp
    app.register_blueprint(ktx_bp)

    from bushexa.web.routes.running import bp as running_bp
    app.register_blueprint(running_bp)

    from bushexa.web.routes.admin import bp as admin_bp
    app.register_blueprint(admin_bp)

    from bushexa.web.routes.notices import bp as notices_bp
    app.register_blueprint(notices_bp)

    return app
