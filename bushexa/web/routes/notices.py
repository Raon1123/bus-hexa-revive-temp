"""기한형 공지 부분 갱신 — GET /partial/notices?surface=board|unist|stops

출발 게시판·UNIST 출발·정류소 화면은 전체 페이지를 다시 읽지 않고 HTMX 로 표만 갱신한다.
공지 영역도 이 엔드포인트를 주기적으로 불러(outerHTML 교체) 시행일 전환·만료·관리자 끄기를
열린 화면에 반영한다. 공지 선택은 app.py 의 context processor 가 한다.
"""

from __future__ import annotations

from flask import Blueprint, abort, current_app, make_response, render_template, send_file

bp = Blueprint("notices", __name__)


@bp.route("/partial/notices", methods=["GET"])
def notices_partial():
    resp = make_response(render_template("partial/notices.html"))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.route("/notice-image/<name>", methods=["GET"])
def notice_image(name: str):
    """공지에 붙은 이미지. 파일 이름은 내용 해시라 바뀌지 않으므로 오래 캐시한다.

    이름 형식(32자 hex + 허용 확장자)을 NoticeStore.image_path 가 먼저 검사해 경로 탈출을 막는다.
    Content-Type 은 파일 이름이 아니라 저장된 확장자(= 업로드 때 내용으로 판별한 값)로 고정한다.
    """
    from bushexa.services.notices import IMAGE_MIMES, NoticeStore, default_notices_path
    config = current_app.config["BUSHEXA_CONFIG"]
    path = NoticeStore(default_notices_path(config.data_dir)).image_path(name)
    if path is None:
        abort(404)
    resp = send_file(path, mimetype=IMAGE_MIMES[name.rsplit(".", 1)[1]], conditional=True)
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return resp
