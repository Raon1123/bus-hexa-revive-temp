"""scripts/font_subset.py 의 순수 함수와 저장소 일관성 검사 (PERF-04, #28).

fonttools 는 프로젝트 의존성이 아니므로 이 테스트는 순수 함수와 파일 일관성만 본다.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re

import pytest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "font_subset.py"
FONT_DIR = ROOT / "bushexa" / "web" / "static" / "vendor" / "fonts"
STYLE_CSS = ROOT / "bushexa" / "web" / "static" / "style.css"
PERF03_HASH_RE = re.compile(r"\.[0-9a-f]{8}\.woff2$")


def _load():
    spec = importlib.util.spec_from_file_location("font_subset", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["font_subset"] = mod
    spec.loader.exec_module(mod)
    return mod


fs = _load()


def test_ksx1001_hangul_has_2350_syllables():
    """KS X 1001 완성형 한글은 2,350자이고 '가'·'힝' 은 들어 있으며 '똠' 은 빠져 있다."""
    chars = fs.ksx1001_hangul()
    assert len(chars) == 2350
    assert "가" in chars and "힝" in chars and "힣" not in chars
    assert "똠" not in chars


def test_base_codepoints_cover_required_ranges():
    """기본 범위는 ASCII, Latin-1 보충, 일반 문장부호, 화살표, 숫자 기호(Number Forms)를 포함한다."""
    cps = fs.base_codepoints()
    for cp in (0x20, 0x41, 0x7E, 0xA0, 0xB7, 0xFF, 0x2013, 0x2026, 0x2192, 0x2190, 0x21FF, 0x2150, 0x218F):
        assert cp in cps, hex(cp)
    assert ord("가") in cps and ord("똠") not in cps


def test_extract_chars_reads_python_string_literals_not_comments(tmp_path):
    """.py 에서는 주석의 한글을 빼고 문자열 상수와 f-string 조각의 한글만 모은다."""
    p = tmp_path / "m.py"
    p.write_text(
        '# 주석뿐인글자꿝\n'
        'A = "리터럴뷁"\n'
        'B = f"조각{A}꺏"\n'
        'def f():\n    """독스트링뙓"""\n',
        encoding="utf-8",
    )
    got = fs.extract_chars(p)
    assert {"뷁", "꺏", "뙓"} <= got
    assert "꿝" not in got


def test_extract_chars_uses_whole_text_for_non_python(tmp_path):
    """.html·.json 같은 비 Python 파일은 텍스트 전체에서 문자를 모은다."""
    p = tmp_path / "t.html"
    p.write_text("<p>안녕 ↗</p>", encoding="utf-8")
    assert {"안", "녕", "↗", " "} <= fs.extract_chars(p)


def test_extract_chars_decodes_html_entities_in_templates(tmp_path):
    """템플릿의 HTML 문자 참조(&#9888;, &amp;)는 글자 그대로가 아니라 풀린 실제 문자(경고 기호 U+26A0, &)로 수집한다."""
    p = tmp_path / "t.html"
    p.write_text("&#9888; &amp;", encoding="utf-8")
    got = fs.extract_chars(p)
    assert {chr(0x26A0), "&"} <= got
    # 참조 표기 자체의 글자는 화면에 나오지 않으므로 모이면 안 된다.
    assert not ({"#", ";", "9", "a", "m", "p"} & got)


def test_extract_chars_drops_control_characters(tmp_path):
    """개행·탭 같은 제어 문자(범주 Cc)와 서로게이트는 버린다."""
    p = tmp_path / "t.txt"
    p.write_text("가\n\t나\x00", encoding="utf-8")
    got = fs.extract_chars(p)
    assert got == {"가", "나"}


def test_hashed_name_matches_perf03_cache_pattern():
    """해시 파일명은 PERF-03 정규식에 맞고 같은 바이트면 같은 이름, 다르면 다른 이름이다."""
    a = fs.hashed_name("Regular", b"abc")
    assert PERF03_HASH_RE.search(a)
    assert a == fs.hashed_name("Regular", b"abc")
    assert a != fs.hashed_name("Regular", b"abd")
    assert a == f"BushexaUI-Regular.{hashlib.sha256(b'abc').hexdigest()[:8]}.woff2"


def test_rewrite_font_css_changes_only_pretendard_src():
    """BushexaUI src 3줄만 바뀌고 SeoulNamsan 줄은 그대로이며, 이미 해시가 붙은 이름도 다시 바꾼다."""
    css = (
        'src: url("vendor/fonts/BushexaUI-Regular.woff2") format("woff2");\n'
        'src: url("vendor/fonts/BushexaUI-SemiBold.deadbeef.woff2") format("woff2");\n'
        'src: url("vendor/fonts/BushexaUI-Bold.woff2") format("woff2");\n'
        'src: url("vendor/fonts/SeoulNamsan-Bold.woff2") format("woff2");\n'
    )
    mapping = {
        "Regular": "BushexaUI-Regular.11111111.woff2",
        "SemiBold": "BushexaUI-SemiBold.22222222.woff2",
        "Bold": "BushexaUI-Bold.33333333.woff2",
    }
    out = fs.rewrite_font_css(css, mapping)
    for name in mapping.values():
        assert f"vendor/fonts/{name}" in out
    assert "vendor/fonts/SeoulNamsan-Bold.woff2" in out
    assert "deadbeef" not in out
    assert fs.rewrite_font_css(out, mapping) == out


def test_source_globs_exclude_vendor_and_logs(tmp_path):
    """소스 목록은 vendor 아래 파일, data/logs.tsv, 화면에 보이지 않는 AI 안내문(HIDDEN_TEXT_FILES)을 빼고 화면 문자열 파일은 정렬해 담는다."""
    files = [
        "bushexa/web/templates/a/x.html",
        "bushexa/web/static/js/app.js",
        "bushexa/web/static/js/vendor/lib.js",
        "bushexa/mod.py",
        "bushexa/data/c.json",
        "data/changelog.json",
        "data/timetable/513.json",
        "data/ktx_leg_profile.json",
        "data/logs.tsv",
        "bushexa/web/templates/partial/ai_notice.html",
        "bushexa/web/templates/partial/notices.html",
    ]
    for rel in files:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    got = [str(p.relative_to(tmp_path)) for p in fs.iter_source_files(tmp_path)]
    assert got == sorted(got)
    assert "data/logs.tsv" not in got
    assert "bushexa/web/static/js/vendor/lib.js" not in got
    assert "bushexa/web/static/js/app.js" in got
    assert "data/timetable/513.json" in got and "bushexa/mod.py" in got
    assert "bushexa/web/templates/partial/ai_notice.html" not in got
    assert "bushexa/web/templates/partial/notices.html" in got


def test_chars_file_roundtrip_sorted_unique(tmp_path):
    """문자 목록 파일은 코드포인트 순으로 중복 없이 쓰이고 그대로 읽힌다."""
    p = tmp_path / "c.txt"
    fs.write_chars_file(p, {"나", "가", "a", "가", " "})
    assert fs.read_chars_file(p) == {"나", "가", "a", " "}
    body = p.read_text(encoding="utf-8").replace("\n", "")
    assert body == " a가나"


def test_classify_missing_separates_dropped_from_never_present():
    """누락은 원본에는 있고 서브셋에 없는 글자뿐이며, 원본에도 없는 글자는 따로 분류한다."""
    original = {ord("a"), ord("b"), ord("c")}
    subset = {ord("a")}
    missing, never = fs.classify_missing(subset, original, {"a", "b", "z"})
    assert missing == ["b"]
    assert never == ["z"]


def test_chars_file_covers_repo_strings():
    """화면 문자열의 모든 문자가 scripts/font_subset_chars.txt 에 들어 있다(새 글자를 넣고 스크립트를 안 돌리면 실패)."""
    listed = fs.read_chars_file(fs.CHARS_FILE) if fs.CHARS_FILE.exists() else set()
    where = fs.collect_chars(ROOT)
    absent = sorted((c for c in where if c not in listed), key=ord)
    detail = "; ".join(f"{c!r} U+{ord(c):04X} {where[c][:2]}" for c in absent[:20])
    assert not absent, (
        f"문자 목록에 없는 글자 {len(absent)}개: {detail}. "
        "다시 돌린다: python3 scripts/font_subset.py chars, 그다음 build, check "
        "(docs/guide/ui-design.md §3.2)"
    )


def _css_pretendard_files():
    css = STYLE_CSS.read_text(encoding="utf-8")
    return re.findall(r'url\("vendor/fonts/(BushexaUI-[A-Za-z]+[^"]*\.woff2)"\)', css)


def test_pretendard_css_points_to_hashed_existing_files():
    """style.css 의 BushexaUI src 3개는 PERF-03 해시 정규식에 맞고, 파일이 있으며, 이름의 해시가 내용 sha256 앞 8자리와 같다."""
    names = _css_pretendard_files()
    assert len(names) == 3
    for name in names:
        assert PERF03_HASH_RE.search(name), name
        path = FONT_DIR / name
        assert path.is_file(), name
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:8]
        assert f".{digest}.woff2" in name


def test_no_unhashed_pretendard_files_remain():
    """폰트 폴더에 해시 없는 BushexaUI 파일이나 style.css 가 가리키지 않는 BushexaUI 파일이 남아 있지 않다."""
    on_disk = sorted(p.name for p in FONT_DIR.glob("BushexaUI-*.woff2"))
    assert all(PERF03_HASH_RE.search(n) for n in on_disk), on_disk
    assert on_disk == sorted(_css_pretendard_files())


def test_seoulnamsan_declarations_unchanged():
    """SeoulNamsan 선언 3개와 파일은 이 이슈에서 바뀌지 않는다."""
    css = STYLE_CSS.read_text(encoding="utf-8")
    for w in ("Light", "Medium", "Bold"):
        assert f'url("vendor/fonts/SeoulNamsan-{w}.woff2")' in css
        assert (FONT_DIR / f"SeoulNamsan-{w}.woff2").is_file()


def test_chars_file_write_failure_keeps_previous_content(tmp_path, monkeypatch):
    """문자 목록을 쓰다 실패해도 기존 파일은 그대로 남고 임시 파일이 남지 않는다(저장소 규칙 3: 원자적 쓰기)."""
    p = tmp_path / "c.txt"
    p.write_text("원본\n", encoding="utf-8")

    def boom(*a, **k):
        raise OSError("교체 실패")

    monkeypatch.setattr("os.replace", boom)
    with pytest.raises(OSError):
        fs.write_chars_file(p, {"가", "나"})
    assert p.read_text(encoding="utf-8") == "원본\n"
    assert [x.name for x in tmp_path.iterdir()] == ["c.txt"]


def test_style_css_update_is_atomic(tmp_path, monkeypatch):
    """style.css 갱신은 중간에 실패해도 기존 파일을 보존하고, 성공하면 폰트 src 만 바뀐다."""
    css = tmp_path / "style.css"
    original = STYLE_CSS.read_text(encoding="utf-8")
    css.write_text(original, encoding="utf-8")
    mapping = {w: f"BushexaUI-{w}.deadbeef.woff2" for w in fs.WEIGHTS}

    real_replace = __import__("os").replace
    monkeypatch.setattr("os.replace", lambda *a, **k: (_ for _ in ()).throw(OSError("실패")))
    with pytest.raises(OSError):
        fs.write_style_css(mapping, css)
    assert css.read_text(encoding="utf-8") == original

    monkeypatch.setattr("os.replace", real_replace)
    fs.write_style_css(mapping, css)
    assert "BushexaUI-Bold.deadbeef.woff2" in css.read_text(encoding="utf-8")


def test_committed_woff2_names_have_no_ofl_reserved_names():
    """커밋된 BushexaUI-*.woff2 의 name 표(ID 1·3·4·6·16·17)에는 원본 폰트의 예약 이름(Pretendard, Source, Inter, M PLUS 1)이 없고 ID 1 은 "Bushexa UI" 이다.

    원본 폰트는 SIL OFL 의 예약 글꼴 이름(Reserved Font Name)을 가지므로, 서브셋 같은 수정본은 그 이름을 쓸 수 없다.
    다시 생성할 때 이름 교체가 빠지면 이 테스트가 잡는다. fontTools(와 woff2 압축을 푸는 brotli)가 없으면 건너뛴다.
    """
    pytest.importorskip("brotli")
    ttlib = pytest.importorskip("fontTools.ttLib")
    files = sorted(FONT_DIR.glob("BushexaUI-*.woff2"))
    assert len(files) == 3, files
    reserved = ("Pretendard", "Source", "Inter", "M PLUS 1")
    for path in files:
        font = ttlib.TTFont(path)
        try:
            records = [r for r in font["name"].names if r.nameID in (1, 3, 4, 6, 16, 17)]
            assert records, path.name
            for rec in records:
                text = rec.toUnicode()
                for bad in reserved:
                    assert bad not in text, f"{path.name} nameID {rec.nameID}: {text!r}"
                if rec.nameID == 1:
                    assert text == "Bushexa UI", f"{path.name}: {text!r}"
        finally:
            font.close()
