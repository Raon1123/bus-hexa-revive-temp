"""공지 이미지 첨부 — 업로드 검증, 표시, 교체·삭제 시 파일 정리, 공개 서빙 헤더.

네트워크 없음. 이미지는 매직 바이트만 맞춘 가짜 바이트열을 쓴다.
"""
from __future__ import annotations

import io
import json
import pytest
from zoneinfo import ZoneInfo

from bushexa.config import AppConfig
from bushexa.services import notices as N
from bushexa.web.app import create_app

_KST = ZoneInfo("Asia/Seoul")
_CSRF = "notice-image-csrf"
PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png-body-1"
PNG2 = b"\x89PNG\r\n\x1a\n" + b"fake-png-body-2"
JPG = b"\xff\xd8\xff\xe0" + b"fake-jpg"


@pytest.fixture(autouse=True)
def _fresh_cache():
    N._clear_cache()
    yield
    N._clear_cache()


@pytest.fixture
def app(tmp_path):
    config = AppConfig(
        api_key="k", database_url="sqlite:///:memory:", session_secret="s",
        manager_password_path=tmp_path / "pw.txt", data_dir=tmp_path / "data",
        tz=_KST, log_level="INFO", log_dir=tmp_path / "logs",
    )
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    return create_app(config)


@pytest.fixture
def authed(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["admin_authed"] = True
        sess["csrf_token"] = _CSRF
    return client


def _store(app) -> N.NoticeStore:
    return N.NoticeStore(N.default_notices_path(app.config["BUSHEXA_CONFIG"].data_dir))


def _form(**over):
    base = {
        "csrf_token": _CSRF, "id": "img-1", "kind": "info", "surfaces": ["info"],
        "text_ko": "사진 공지", "text_en": "Photo notice", "enabled": "1",
        "image_alt_ko": "정류장 사진", "image_alt_en": "Bus stop photo",
    }
    base.update(over)
    return base


def _post(client, data, **files):
    payload = dict(data)
    for k, (content, name) in files.items():
        payload[k] = (io.BytesIO(content), name)
    return client.post("/admin/notices/save", data=payload, content_type="multipart/form-data")


def test_upload_saves_file_and_public_page_shows_it(authed, app):
    """이미지를 올리면 내용 해시 이름으로 저장되고 공개 화면에 alt 와 함께 나온다."""
    assert _post(authed, _form(), image=(PNG, "x.png")).status_code == 302
    entry = _store(app).get("img-1")
    name = entry["image"]["file"]
    assert N.IMAGE_NAME_RE.match(name) and name.endswith(".png")
    assert (_store(app).images_dir / name).read_bytes() == PNG
    html = app.test_client().get("/info").data.decode()
    assert f"/notice-image/{name}" in html and 'alt="정류장 사진"' in html
    assert 'alt="Bus stop photo"' in app.test_client().get("/info?lang=en").data.decode()


def test_image_is_served_with_safe_headers(authed, app):
    """공개 서빙은 저장된 확장자로 Content-Type 을 고정하고 nosniff·장기 캐시를 단다."""
    _post(authed, _form(), image=(JPG, "x.jpg"))
    name = _store(app).get("img-1")["image"]["file"]
    resp = app.test_client().get(f"/notice-image/{name}")
    assert resp.status_code == 200 and resp.data == JPG
    assert resp.mimetype == "image/jpeg"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "immutable" in resp.headers["Cache-Control"]


@pytest.mark.parametrize("name", ["../notices.json", "notices.json", "a" * 32 + ".svg", "A" * 32 + ".png",
                                  "0" * 32 + ".png"])
def test_image_route_rejects_bad_or_missing_names(app, name):
    """형식이 틀리거나 없는 이름은 404 — notices.json 같은 다른 파일을 내주지 않는다."""
    assert app.test_client().get(f"/notice-image/{name}").status_code == 404


@pytest.mark.parametrize("content,fname", [
    (b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "a.svg"),
    (b"<html>not an image</html>", "a.png"),          # 확장자가 png 여도 내용이 아니면 거부
])
def test_upload_rejects_non_images_and_keeps_nothing(authed, app, content, fname):
    """SVG·가짜 확장자·빈 파일은 거부하고 공지도 이미지 파일도 만들지 않는다."""
    _post(authed, _form(), image=(content, fname))
    assert _store(app).get("img-1") is None
    assert not _store(app).images_dir.exists() or not list(_store(app).images_dir.iterdir())


def test_upload_rejects_oversize(authed, app):
    """3MB 를 넘는 파일은 거부한다."""
    _post(authed, _form(), image=(PNG + b"0" * N.IMAGE_MAX_BYTES, "big.png"))
    assert _store(app).get("img-1") is None


def test_edit_without_new_file_keeps_image_and_updates_alt(authed, app):
    """수정 때 파일을 다시 올리지 않으면 이미지는 유지되고 설명만 바뀐다."""
    _post(authed, _form(), image=(PNG, "x.png"))
    name = _store(app).get("img-1")["image"]["file"]
    _post(authed, _form(original_id="img-1", image_alt_ko="바뀐 설명"))
    entry = _store(app).get("img-1")
    assert entry["image"]["file"] == name and entry["image"]["alt"]["ko"] == "바뀐 설명"


def test_replace_deletes_old_file_but_shared_file_survives(authed, app):
    """이미지를 교체하면 안 쓰는 옛 파일을 지운다. 다른 공지가 같은 파일을 쓰면 남긴다."""
    _post(authed, _form(), image=(PNG, "x.png"))
    _post(authed, _form(id="img-2"), image=(PNG, "x.png"))        # 같은 내용 → 같은 파일
    old = _store(app).get("img-1")["image"]["file"]
    _post(authed, _form(original_id="img-1"), image=(PNG2, "y.png"))
    assert (_store(app).images_dir / old).exists()                 # img-2 가 아직 쓴다
    _post(authed, _form(id="img-2", original_id="img-2"), image=(PNG2, "y.png"))
    assert not (_store(app).images_dir / old).exists()


def test_remove_image_and_remove_notice_clean_files(authed, app):
    """'이미지 삭제'와 공지 삭제는 파일도 정리한다."""
    _post(authed, _form(), image=(PNG, "x.png"))
    name = _store(app).get("img-1")["image"]["file"]
    _post(authed, _form(original_id="img-1", remove_image="1"))
    assert "image" not in _store(app).get("img-1") and not (_store(app).images_dir / name).exists()
    _post(authed, _form(original_id="img-1"), image=(JPG, "z.jpg"))
    name = _store(app).get("img-1")["image"]["file"]
    authed.post("/admin/notices/remove", data={"csrf_token": _CSRF, "id": "img-1"})
    assert not (_store(app).images_dir / name).exists()


def test_failed_save_discards_new_upload(authed, app):
    """공지 검증이 실패(한국어 문구 없음)하면 방금 올린 파일을 남기지 않는다."""
    _post(authed, _form(text_ko=""), image=(PNG, "x.png"))
    assert not _store(app).images_dir.exists() or not list(_store(app).images_dir.iterdir())


def test_validate_rejects_forged_image_name_in_json():
    """JSON 직접 편집으로 경로를 넣어도 검증이 막는다."""
    with pytest.raises(N.NoticeError):
        N.validate({"id": "x", "text": {"ko": "a"}, "image": {"file": "../../etc/passwd"}})


def test_existing_entries_without_image_keep_old_shape():
    """이미지 없는 항목은 저장 형식에 image 키가 생기지 않는다."""
    assert "image" not in N.validate({"id": "x", "text": {"ko": "a"}})


def test_upload_requires_csrf(authed):
    """CSRF 토큰 없는 multipart POST 는 거부된다."""
    data = _form(); data.pop("csrf_token")
    assert _post(authed, data, image=(PNG, "x.png")).status_code in (400, 403)
