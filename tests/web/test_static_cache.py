"""PERF-03: 정적 파일 장기 캐시(버전 쿼리 + immutable)와 정적 응답의 세션 쿠키 제거."""
from __future__ import annotations

import os
import re

import pytest

from bushexa.web.app import create_app

IMMUTABLE = "public, max-age=31536000, immutable"


@pytest.fixture
def app(app_config_test):
    return create_app(app_config_test)


@pytest.fixture
def tmp_static_app(app, tmp_path):
    """정적 폴더를 임시 폴더로 바꾼 앱(저장소 정적 파일은 건드리지 않는다)."""
    root = tmp_path / "static"
    (root / "vendor" / "fonts").mkdir(parents=True)
    app.static_folder = str(root)
    return app, root


def _mtime(app, name):
    return int(os.stat(os.path.join(app.static_folder, name)).st_mtime)


# --- 1단계: 세션/Vary ---

def test_static_response_has_no_session_cookie(app):
    """쿠키 없는 클라이언트의 정적 요청 응답에 Set-Cookie 와 Vary: Cookie 가 없다."""
    r = app.test_client().get("/static/style.css")
    assert r.status_code == 200
    assert r.headers.getlist("Set-Cookie") == []
    assert "Cookie" not in r.headers.get("Vary", "")


def test_static_response_has_no_accept_language_vary(app):
    """정적 응답에는 Accept-Language Vary 도 붙지 않는다."""
    r = app.test_client().get("/static/style.css")
    assert "Accept-Language" not in r.headers.get("Vary", "")


def test_page_still_seeds_csrf_cookie(app):
    """정적이 아닌 첫 GET 은 여전히 session 쿠키를 발급한다."""
    r = app.test_client().get("/board")
    assert any(c.startswith("session=") for c in r.headers.getlist("Set-Cookie"))


# --- 2단계: url_defaults ---

def test_url_for_static_appends_mtime_version(app):
    """url_for('static') 는 파일 mtime 정수를 v 로 붙인다."""
    from flask import url_for
    with app.test_request_context():
        url = url_for("static", filename="style.css")
    assert url.endswith(f"?v={_mtime(app, 'style.css')}")


def test_rendered_page_static_urls_are_versioned(app):
    """/board HTML 의 /static/ URL 중 디스크에 실제로 있는 파일은 모두 v= 를 가진다.

    media 처럼 .gitignore 대상이라 CI 체크아웃에 없을 수 있는 파일은 v 를
    요구하지 않는다(파일이 없으면 v 를 생략하는 것이 정상 동작). 저장소에
    커밋된 파일(style.css) 은 항상 있으므로 최소 하나는 v 가 붙었는지 확인한다.
    """
    html = app.test_client().get("/board").get_data(as_text=True)
    urls = re.findall(r'(?:href|src)="(/static/[^"]*)"', html)
    assert urls
    versioned = 0
    for u in urls:
        path = u.split("?", 1)[0][len("/static/"):]
        if not os.path.isfile(os.path.join(app.static_folder, path)):
            continue
        assert re.search(r"[?&]v=\d+", u), u
        versioned += 1
    assert versioned >= 1
    assert any(
        u.startswith("/static/style.css") and re.search(r"[?&]v=\d+", u)
        for u in urls
    ), urls


def test_render_with_missing_static_file_omits_version(tmp_static_app):
    """저장소 상태와 무관하게, 임시 정적 폴더에 없는 파일의 URL 은 v 없이 렌더되고 있는 파일은 v 를 가진다."""
    from flask import render_template_string
    app, root = tmp_static_app
    (root / "here.css").write_text("a{}")
    tpl = (
        '<link href="{{ url_for("static", filename="here.css") }}">'
        '<img src="{{ url_for("static", filename="media/absent-xyz.ico") }}">'
    )
    with app.test_request_context():
        html = render_template_string(tpl)
    assert re.search(r'/static/here\.css\?v=\d+', html)
    assert '/static/media/absent-xyz.ico"' in html
    assert "absent-xyz.ico?" not in html


def test_missing_static_file_gets_no_version(app):
    """없는 정적 파일 이름에는 v 가 붙지 않고 예외도 나지 않는다."""
    from flask import url_for
    with app.test_request_context():
        assert "v=" not in url_for("static", filename="nope.css")


def test_traversal_filename_gets_no_version(app):
    """상위 경로로 벗어나는 이름에는 v 가 붙지 않는다."""
    from flask import url_for
    with app.test_request_context():
        assert "v=" not in url_for("static", filename="../app.py")


def test_version_changes_after_file_edit_without_restart(tmp_static_app):
    """파일 mtime 이 바뀌면 앱 재생성 없이 다음 url_for 부터 v 가 바뀐다."""
    from flask import url_for
    app, root = tmp_static_app
    f = root / "a.css"
    f.write_text("a{}")
    with app.test_request_context():
        v1 = url_for("static", filename="a.css")
    new = int(os.stat(f).st_mtime) + 10
    os.utime(f, (new, new))
    with app.test_request_context():
        v2 = url_for("static", filename="a.css")
    assert v1 != v2
    assert v2.endswith(f"?v={new}")


# --- 3단계: 캐시 헤더 ---

def test_versioned_static_is_immutable(app):
    """v 가 붙은 정적 응답은 immutable 1년 캐시다."""
    r = app.test_client().get(f"/static/style.css?v={_mtime(app, 'style.css')}")
    assert r.headers["Cache-Control"] == IMMUTABLE


def test_versioned_static_304_keeps_immutable(app):
    """조건부 요청의 304 도 같은 Cache-Control 을 유지한다."""
    c = app.test_client()
    url = f"/static/style.css?v={_mtime(app, 'style.css')}"
    etag = c.get(url).headers["ETag"]
    r = c.get(url, headers={"If-None-Match": etag})
    assert r.status_code == 304
    assert r.headers["Cache-Control"] == IMMUTABLE


def test_hashed_font_is_immutable_without_version(tmp_static_app):
    """내용 해시가 파일명에 있는 폰트는 v 없이도 immutable 이다."""
    app, root = tmp_static_app
    (root / "vendor/fonts/Test-Regular.0123abcd.woff2").write_bytes(b"x")
    r = app.test_client().get("/static/vendor/fonts/Test-Regular.0123abcd.woff2")
    assert r.headers["Cache-Control"] == IMMUTABLE


def test_unhashed_font_revalidates(tmp_static_app):
    """해시 없는 폰트는 no-cache + ETag 로 재검증한다."""
    app, root = tmp_static_app
    (root / "vendor/fonts/Test-Regular.woff2").write_bytes(b"x")
    r = app.test_client().get("/static/vendor/fonts/Test-Regular.woff2")
    assert "no-cache" in r.headers["Cache-Control"]
    assert "ETag" in r.headers


def test_unversioned_static_revalidates(app):
    """v 없는 정적 요청은 no-cache + ETag 다."""
    r = app.test_client().get("/static/style.css")
    assert "no-cache" in r.headers["Cache-Control"]
    assert "ETag" in r.headers


def test_non_numeric_version_revalidates(app):
    """숫자가 아닌 v 는 장기 캐시를 받지 못한다."""
    r = app.test_client().get("/static/style.css?v=abc")
    assert "immutable" not in r.headers["Cache-Control"]
    assert "no-cache" in r.headers["Cache-Control"]


def test_missing_static_404_not_long_cached(app):
    """없는 정적 파일은 404 이고 immutable 이 아니다."""
    r = app.test_client().get("/static/nope.css?v=1")
    assert r.status_code == 404
    assert "immutable" not in r.headers.get("Cache-Control", "")
