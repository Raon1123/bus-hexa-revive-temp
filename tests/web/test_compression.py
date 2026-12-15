"""PERF-02: 응답 압축(flask-compress, gzip 만) 정책 테스트. 네트워크는 쓰지 않는다."""
from __future__ import annotations

import gzip
import os
import threading

import pytest
from flask import Response, jsonify

from bushexa.web.app import create_app

GZ = {"Accept-Encoding": "gzip"}
IMMUTABLE = "public, max-age=31536000, immutable"
_BIG = "<p>" + "버스 도착 정보 " * 120 + "</p>"
_CSRF = "t"


@pytest.fixture
def app(app_config_test):
    app = create_app(app_config_test)

    @app.get("/_t/big.svg")
    def _svg():
        return Response("<svg xmlns='http://www.w3.org/2000/svg'>" + "<g/>" * 300 + "</svg>", mimetype="image/svg+xml")

    @app.get("/_t/big.json")
    def _json():
        return jsonify({"rows": ["x" * 20] * 100})

    @app.get("/_t/small")
    def _small():
        return Response("<p>hi</p>", mimetype="text/html")

    @app.get("/_t/vary")
    def _vary():
        r = Response(_BIG, mimetype="text/html")
        r.headers["Vary"] = "X-Custom"
        return r

    gate = threading.Event()
    app.config["_T_GATE"] = gate

    @app.get("/_t/sse")
    def _sse():
        def gen():
            yield "event: a\ndata: 1\n\n"
            gate.wait(timeout=5)
            yield "event: b\ndata: 2\n\n"
        return Response(gen(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app


def _mtime(app, name):
    return int(os.stat(os.path.join(app.static_folder, name)).st_mtime)


def _body(r):
    """압축 응답이면 풀어서 본문을 돌려준다."""
    data = r.get_data()
    return gzip.decompress(data) if r.headers.get("Content-Encoding") == "gzip" else data


# --- 압축되는 경우 ---

def test_info_html_gzip_with_vary(app):
    """/info HTML 은 gzip 으로 압축되고 Vary 에 Accept-Encoding 이 있으며 풀면 비압축 본문과 같다."""
    c = app.test_client()
    plain = c.get("/info")
    r = c.get("/info", headers=GZ)
    assert plain.status_code == 200
    assert r.headers["Content-Encoding"] == "gzip"
    assert "Accept-Encoding" in r.headers["Vary"]
    assert gzip.decompress(r.get_data()) == plain.get_data()


@pytest.mark.parametrize("path", ["/partial/board", "/timetable"])
def test_partial_board_and_timetable_gzip(app, path):
    """500 B 이상인 /partial/board·/timetable 응답은 gzip 이고 풀면 원문과 같다."""
    c = app.test_client()
    plain = c.get(path)
    assert plain.status_code == 200
    r = c.get(path, headers=GZ)
    if len(plain.get_data()) >= 500:
        assert r.headers["Content-Encoding"] == "gzip"
    assert _body(r) == plain.get_data()


@pytest.mark.parametrize("name,limit", [("style.css", 9216), ("vendor/htmx.min.js", 17408)])
def test_static_css_js_gzip_within_limits(app, name, limit):
    """style.css·htmx.min.js 는 gzip 으로 압축되고 압축 바이트가 PERF-02 상한(이슈 §4-2: 9 KB, 17 KB) 이하다."""
    r = app.test_client().get(f"/static/{name}?v={_mtime(app, name)}", headers=GZ)
    assert r.headers["Content-Encoding"] == "gzip"
    assert len(r.get_data()) <= limit, f"{name} 압축 {len(r.get_data())} B > 상한 {limit} B (PERF-02 합격 기준 2, 9 KB. style.css 를 바꾼 브랜치(PERF-04 등)와 합칠 때 다시 확인)"


def test_svg_and_json_over_500b_gzip(app):
    """500 B 이상인 SVG·JSON 응답도 gzip 이다."""
    c = app.test_client()
    for p in ("/_t/big.svg", "/_t/big.json"):
        r = c.get(p, headers=GZ)
        assert r.headers["Content-Encoding"] == "gzip", p
        assert gzip.decompress(r.get_data()) == c.get(p).get_data()


# --- 압축되지 않는 경우 ---

def test_response_under_500b_not_compressed(app):
    """500 B 미만 응답은 압축하지 않는다."""
    r = app.test_client().get("/_t/small", headers=GZ)
    assert "Content-Encoding" not in r.headers


def test_no_accept_encoding_identity(app):
    """Accept-Encoding 이 없으면 비압축 본문이 나간다(Vary 만 추가됨)."""
    r = app.test_client().get("/info")
    assert "Content-Encoding" not in r.headers
    assert b"<html" in r.get_data().lower()
    assert "Accept-Encoding" in r.headers["Vary"]


@pytest.mark.parametrize("ae", ["identity", "br"])
def test_identity_or_br_only_not_gzip(app, ae):
    """identity 또는 br 만 받는 클라이언트에게는 gzip 을 쓰지 않는다(gzip 만 활성)."""
    r = app.test_client().get("/info", headers={"Accept-Encoding": ae})
    assert "Content-Encoding" not in r.headers


def test_precompressed_types_not_recompressed(app, tmp_path):
    """woff2·png·ico 는 다시 압축하지 않는다."""
    (tmp_path / "f.woff2").write_bytes(b"w" * 2000)
    app.static_folder = str(tmp_path)
    (tmp_path / "a.png").write_bytes(b"p" * 2000)
    (tmp_path / "a.ico").write_bytes(b"i" * 2000)
    c = app.test_client()
    for n in ("f.woff2", "a.png", "a.ico"):
        r = c.get(f"/static/{n}", headers=GZ)
        assert r.status_code == 200 and "Content-Encoding" not in r.headers, n


# --- SSE ---

def test_sse_not_compressed_and_streams(app):
    """SSE 는 압축되지 않고 X-Accel-Buffering 이 유지되며, 생성기가 끝나기 전에 첫 이벤트를 읽을 수 있다."""
    gate = app.config["_T_GATE"]
    r = app.test_client().get("/_t/sse", headers=GZ, buffered=False)
    try:
        assert r.mimetype == "text/event-stream"
        assert "Content-Encoding" not in r.headers
        assert r.headers["X-Accel-Buffering"] == "no"
        it = iter(r.response)
        first = next(it)
        assert b"event: a" in first
        assert not gate.is_set()
    finally:
        gate.set()
        r.close()


def _authed(client):
    with client.session_transaction() as s:
        s["admin_authed"] = True
        s["csrf_token"] = _CSRF


def test_admin_recrawl_and_govtrack_streams_not_compressed(app):
    """실제 관리자 SSE 두 엔드포인트(recrawl·govtrack)는 gzip 요청에도 압축되지 않는다(크롤러는 mock)."""
    class Job:
        def start(self, *, vacation=False):
            return "job-abc"

        def progress(self, job_id):
            yield ("progress", {"route": "713", "day": 0, "page": 1})
            yield ("done", None)

    app.config["_TIMETABLE_CRAWL_JOB"] = Job()
    c = app.test_client()
    _authed(c)
    r1 = c.get("/admin/timetable/recrawl/job-abc/stream", headers=GZ)
    assert r1.status_code == 200 and r1.mimetype == "text/event-stream"
    assert "Content-Encoding" not in r1.headers
    assert b"event: progress" in r1.get_data()
    r2 = c.get("/admin/govtrack/status/stream", headers=GZ, buffered=False)
    try:
        assert r2.status_code == 200 and r2.mimetype == "text/event-stream"
        assert "Content-Encoding" not in r2.headers
        assert r2.headers["X-Accel-Buffering"] == "no"
        assert b"event: status" in next(iter(r2.response))
    finally:
        r2.close()


# --- PERF-03 캐시 헤더와 ETag ---

def test_versioned_static_gzip_keeps_immutable_and_etag(app):
    """v 가 현재 mtime 과 같은 압축 정적 응답은 immutable 을 유지하고 ETag 가 있다."""
    r = app.test_client().get(f"/static/style.css?v={_mtime(app, 'style.css')}", headers=GZ)
    assert r.headers["Content-Encoding"] == "gzip"
    assert r.headers["Cache-Control"] == IMMUTABLE
    assert r.headers.get("ETag")


def test_gzip_etag_conditional_304(app):
    """압축 응답의 ETag 로 조건부 요청하면 304 이고, 비압축 ETag 로도 304 다."""
    c = app.test_client()
    url = f"/static/style.css?v={_mtime(app, 'style.css')}"
    gz = c.get(url, headers=GZ)
    r = c.get(url, headers={**GZ, "If-None-Match": gz.headers["ETag"]})
    assert r.status_code == 304
    plain = c.get(url)
    r2 = c.get(url, headers={"If-None-Match": plain.headers["ETag"]})
    assert r2.status_code == 304


def test_gzip_and_identity_etags_differ(app):
    """압축 표현과 비압축 표현의 ETag 는 서로 다르다(':gzip' 접미)."""
    c = app.test_client()
    url = "/static/style.css"
    assert c.get(url, headers=GZ).headers["ETag"] != c.get(url).headers["ETag"]


def test_unversioned_static_gzip_revalidates(app):
    """v 없는 압축 정적 응답은 PERF-03 의 재검증 헤더(no-cache)를 유지한다."""
    r = app.test_client().get("/static/style.css", headers=GZ)
    assert r.headers["Content-Encoding"] == "gzip"
    assert "no-cache" in r.headers["Cache-Control"]
    assert "immutable" not in r.headers["Cache-Control"]


# --- Range 요청 ---

def test_range_206_not_compressed_and_content_range_matches(app):
    """Range 요청의 206 응답은 압축하지 않아 Content-Range 와 본문 길이가 일치한다."""
    c = app.test_client()
    r = c.get("/static/style.css", headers={**GZ, "Range": "bytes=0-1999"})
    assert r.status_code == 206
    assert "Content-Encoding" not in r.headers
    assert len(r.get_data()) == 2000
    assert r.headers["Content-Range"].startswith("bytes 0-1999/")


def test_range_206_has_vary_accept_encoding(app):
    """압축하지 않는 206 응답에도 Vary: Accept-Encoding 이 붙는다."""
    r = app.test_client().get("/static/style.css", headers={**GZ, "Range": "bytes=0-99"})
    assert r.status_code == 206 and "Content-Encoding" not in r.headers
    assert "Accept-Encoding" in r.headers["Vary"]


def test_huge_numeric_v_revalidates_not_500(app):
    """4,300자리를 넘는 숫자 v 로 요청해도 500 이 아니라 재검증 헤더(no-cache)가 나간다."""
    r = app.test_client().get("/static/style.css?v=" + "9" * 5000, headers=GZ)
    assert r.status_code == 200
    assert "immutable" not in r.headers["Cache-Control"]
    assert "no-cache" in r.headers["Cache-Control"]


def test_compress_streams_explicit_true(app):
    """COMPRESS_STREAMS 를 True 로 명시한다(flask-compress 기본값 변경에 정적 압축이 꺼지지 않게)."""
    assert app.config["COMPRESS_STREAMS"] is True


def test_compressed_200_does_not_advertise_accept_ranges(app):
    """압축된 200 응답은 바이트 범위를 지원한다고 알리지 않는다(Accept-Ranges 없음)."""
    r = app.test_client().get("/static/style.css", headers=GZ)
    assert r.headers["Content-Encoding"] == "gzip"
    assert "Accept-Ranges" not in r.headers


def test_static_gzip_content_length_not_original_size(app):
    """압축된 정적 응답에 Content-Length 가 있다면 원본 크기가 아니라 실제 전송 바이트와 같다."""
    r = app.test_client().get("/static/style.css", headers=GZ)
    body = r.get_data()
    cl = r.headers.get("Content-Length")
    assert cl is None or int(cl) == len(body)
    assert len(body) < os.stat(os.path.join(app.static_folder, "style.css")).st_size


# --- 그 밖 ---

def test_vary_not_duplicated_or_clobbered(app):
    """기존 Vary 값(Cookie, Accept-Language, X-Custom)이 남고 Accept-Encoding 은 한 번만 나온다."""
    r = app.test_client().get("/_t/vary", headers=GZ)
    vals = [v.strip() for v in r.headers["Vary"].split(",")]
    assert "X-Custom" in vals and "Cookie" in vals
    assert vals.count("Accept-Encoding") == 1


def test_server_timing_present_on_gzip_response(app):
    """압축 훅이 Server-Timing 훅보다 먼저 실행되어 압축 응답에도 Server-Timing 이 붙는다."""
    r = app.test_client().get("/info", headers=GZ)
    assert r.headers["Content-Encoding"] == "gzip"
    assert "total" in r.headers.get("Server-Timing", "")


def test_compress_uses_no_process_memory_cache(app):
    """프로세스 메모리 압축 캐시를 쓰지 않는다(규칙 4)."""
    assert app.config["COMPRESS_CACHE_KEY"] is None
    assert app.config["COMPRESS_CACHE_BACKEND"] is None
