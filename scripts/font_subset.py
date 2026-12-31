#!/usr/bin/env python3
"""웹폰트 서브셋 도구 (PERF-04, GitHub #28). Pretendard 를 줄여 "Bushexa UI" 로 이름을 바꿔 낸다.

하위 명령:
  chars  저장소 화면 문자열의 문자를 모아 scripts/font_subset_chars.txt 에 쓴다 (표준 라이브러리만).
  build  원본 Pretendard woff2 3종(git 개정 ORIGINAL_REV 의 blob)을 서브셋으로 줄이고 글꼴 이름을
         "Bushexa UI" 로 바꿔 BushexaUI-<굵기>.<sha256 앞 8자리>.woff2 로 저장한다.
         순서: 새 파일 3개 쓰기 → style.css 갱신 → 옛 파일 삭제.
         (Pretendard 는 SIL OFL 1.1 의 예약 글꼴 이름이라 서브셋 수정본은 이름을 바꿔야 한다. 다시 만들 때도 같다.
         저작권·라이선스 name 항목은 그대로 둔다. 라이선스 원문은 vendor/fonts/OFL.txt.)
  check  서브셋 문자표(cmap)를 원본과 대조해 누락 글자를 찾는다. 누락이 있으면 종료 코드 1.

재생성 순서:
  python3 -m venv <fontenv> && <fontenv>/bin/pip install fonttools==4.69.1 brotli==1.2.1
  python3 scripts/font_subset.py chars
  <fontenv>/bin/python scripts/font_subset.py build
  <fontenv>/bin/python scripts/font_subset.py check

해시 재현성은 fonttools 4.69.1 / brotli 1.2.1 에 묶인다(버전이 다르면 같은 입력에서 다른 바이트가 나올 수 있다).
fonttools 는 프로젝트 의존성이 아니므로 build·check 함수 안에서만 import 한다.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import re
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bushexa.fileio import atomic_write_bytes, atomic_write_text  # noqa: E402  (저장소 규칙 3)
SCRIPTS = ROOT / "scripts"
CHARS_FILE = SCRIPTS / "font_subset_chars.txt"
EXTRA_FILE = SCRIPTS / "font_subset_extra.txt"
FONT_DIR = ROOT / "bushexa" / "web" / "static" / "vendor" / "fonts"
STYLE_CSS = ROOT / "bushexa" / "web" / "static" / "style.css"

ORIGINAL_REV = "f805f8a"
WEIGHTS = ("Regular", "SemiBold", "Bold")
ORIGINAL_SHA256 = {
    "Regular": "fad853f7f47c6c8b103171e7193fa095708cdcd70850a71d93aa5379e8a61d63",
    "SemiBold": "c863f76a7de5c1ddc1ed8b2fa794964530774592c4f31407a84e2a2ae93f17f0",
    "Bold": "4609c3356e536fafe38f4add0daeceb3d8595d3057bce13c428c33ddbd43d362",
}
SUBSET_ARGS = [
    "--flavor=woff2",
    "--no-hinting",
    "--layout-features=*",
    "--name-IDs=0,1,2,3,4,5,6,13,14,16,17",
]

SOURCE_GLOBS = (
    "bushexa/web/templates/**/*.html",
    "bushexa/**/*.py",
    "bushexa/web/static/js/**/*",
    "bushexa/web/static/css/**/*",
    "bushexa/web/static/data/**/*",
    "bushexa/web/static/style.css",
    "bushexa/data/*.json",
    "data/changelog.json",
    "data/timetable/*.json",
    "data/timetable_vacation/*.json",
    "data/ktx_leg_profile.json",
)
# 화면에 보이지 않는 안내문(AI 도구용, .ai-notice 숨김 블록·/ai-notice 페이지). 웹폰트로 그리지 않으므로
# 중국어·일본어 글자가 있어도 서브셋에 넣지 않는다. 화면에 보일 문구를 이 파일에 넣지 않는다.
HIDDEN_TEXT_FILES = frozenset({"bushexa/web/templates/partial/ai_notice.html"})
_FONT_URL_RE = re.compile(
    r"vendor/fonts/BushexaUI-(Regular|SemiBold|Bold)(\.[0-9a-f]{8})?\.woff2"
)


# ── 순수 함수 ───────────────────────────────────────────────────────────

def ksx1001_hangul() -> set[str]:
    """KS X 1001 완성형 한글 음절 2,350자."""
    # Python 의 euc_kr 코덱은 확장 한글(11,172자)까지 인코딩하므로, KS X 1001 의
    # 한글 영역(첫 바이트 0xB0–0xC8, 둘째 바이트 0xA1–0xFE)을 디코딩해 모은다.
    out = set()
    for lead in range(0xB0, 0xC9):
        for trail in range(0xA1, 0xFF):
            try:
                ch = bytes((lead, trail)).decode("euc_kr")
            except UnicodeDecodeError:
                continue
            if 0xAC00 <= ord(ch) <= 0xD7A3:
                out.add(ch)
    return out


def base_codepoints() -> set[int]:
    """항상 넣는 기본 범위: ASCII, Latin-1 보충, 일반 문장부호, 숫자 기호, 화살표, KS X 1001 한글."""
    cps: set[int] = set()
    for lo, hi in ((0x20, 0x7E), (0xA0, 0xFF), (0x2000, 0x206F), (0x2150, 0x218F), (0x2190, 0x21FF)):
        cps.update(range(lo, hi + 1))
    cps.update(ord(c) for c in ksx1001_hangul())
    return cps


def iter_source_files(root: Path) -> list[Path]:
    """화면 문자열이 들어 있는 파일을 정렬해 돌려준다(vendor·logs.tsv·HIDDEN_TEXT_FILES 제외)."""
    root = Path(root)
    found: set[Path] = set()
    for pattern in SOURCE_GLOBS:
        for p in root.glob(pattern):
            if not p.is_file():
                continue
            rel = p.relative_to(root)
            if "vendor" in rel.parts or "__pycache__" in rel.parts or p.name == "logs.tsv":
                continue
            if rel.as_posix() in HIDDEN_TEXT_FILES:
                continue
            found.add(p)
    return sorted(found)


def _keep(ch: str) -> bool:
    return unicodedata.category(ch) not in ("Cc", "Cs")


def extract_chars(path: Path) -> set[str]:
    """파일에서 화면에 나올 수 있는 문자를 모은다. .py 는 문자열 상수만(주석 제외). HTML 문자 참조(&rarr; 등)는 풀어서 센다."""
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    if Path(path).suffix == ".py":
        import ast

        try:
            tree = ast.parse(text)
        except SyntaxError:
            pass
        else:
            text = "".join(
                n.value for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
            )
    return {ch for ch in html.unescape(text) if _keep(ch)}


def hashed_name(weight: str, data: bytes) -> str:
    return f"BushexaUI-{weight}.{hashlib.sha256(data).hexdigest()[:8]}.woff2"


def rewrite_font_css(css: str, mapping: dict[str, str]) -> str:
    """style.css 의 BushexaUI src url 만 mapping(굵기 -> 파일명)으로 바꾼다."""
    return _FONT_URL_RE.sub(lambda m: f"vendor/fonts/{mapping[m.group(1)]}", css)


def read_chars_file(path: Path) -> set[str]:
    return {ch for ch in Path(path).read_text(encoding="utf-8") if ch != "\n"}


def write_chars_file(path: Path, chars: set[str], per_line: int = 64) -> None:
    s = "".join(sorted(chars, key=ord))
    lines = [s[i:i + per_line] for i in range(0, len(s), per_line)]
    atomic_write_text(path, "\n".join(lines) + "\n")


def classify_missing(subset_cmap, original_cmap, chars) -> tuple[list[str], list[str]]:
    """(누락, 원본에도 없음). 누락 = 원본에는 있는데 서브셋에 없는 글자."""
    missing, never = [], []
    for ch in sorted(chars, key=ord):
        cp = ord(ch)
        if cp not in original_cmap:
            never.append(ch)
        elif cp not in subset_cmap:
            missing.append(ch)
    return missing, never


def collect_chars(root: Path = ROOT) -> dict[str, list[str]]:
    """문자 -> 그 문자가 나온 파일(저장소 기준 상대 경로) 목록."""
    where: dict[str, list[str]] = {}
    for p in iter_source_files(root):
        rel = str(p.relative_to(root))
        for ch in extract_chars(p):
            where.setdefault(ch, []).append(rel)
    return where


# ── 하위 명령 ───────────────────────────────────────────────────────────

def cmd_chars(args) -> int:
    if args.list_sources:
        for p in iter_source_files(ROOT):
            print(p.relative_to(ROOT))
        return 0
    chars = set(collect_chars(ROOT))
    write_chars_file(CHARS_FILE, chars)
    print(f"{len(chars)}자 -> {CHARS_FILE.relative_to(ROOT)}")
    return 0


def _load_original(weight: str, source_dir: str | None, rev: str) -> bytes:
    if source_dir:
        data = (Path(source_dir) / f"Pretendard-{weight}.woff2").read_bytes()
    else:
        rel = f"bushexa/web/static/vendor/fonts/Pretendard-{weight}.woff2"
        data = subprocess.run(
            ["git", "show", f"{rev}:{rel}"], cwd=ROOT, check=True, capture_output=True
        ).stdout
    if hashlib.sha256(data).hexdigest() != ORIGINAL_SHA256[weight]:
        sys.exit(f"원본 {weight} 의 sha256 이 기대값과 다르다")
    return data


def _subset_codepoints() -> set[int]:
    cps = base_codepoints()
    cps.update(ord(c) for c in read_chars_file(CHARS_FILE))
    if EXTRA_FILE.exists():
        cps.update(ord(c) for c in read_chars_file(EXTRA_FILE) if _keep(c))
    return cps


def write_style_css(mapping: dict[str, str], path: Path = STYLE_CSS) -> None:
    """style.css 의 BushexaUI src 만 고쳐 원자적으로 쓴다(도중 실패해도 기존 파일 보존)."""
    atomic_write_text(path, rewrite_font_css(Path(path).read_text(encoding="utf-8"), mapping))


FAMILY = "Bushexa UI"
PS_PREFIX = "BushexaUI"
DESCRIPTION = "Subset of Pretendard by Kil Hyung-jin, modified for bushexa (OFL 1.1)"
_NAME_REPLACED_IDS = (1, 2, 3, 4, 6, 16, 17)


def rename_font(font, weight: str) -> None:
    """name 표의 글꼴 이름 항목을 "Bushexa UI" 로 바꾼다(OFL 예약 이름 'Pretendard' 등을 이름으로 쓰지 않기 위함).

    저작권(0)·라이선스(13, 14)는 그대로 두고, 설명(10)은 출처 문장으로 둔다.
    모든 플랫폼·언어 레코드가 대상이다. 16/17 이 없으면 3/1/0x409 로 만든다.
    """
    name = font["name"]
    version = "1.000"
    for r in name.names:
        if r.nameID == 5:
            m = re.search(r"\d+\.\d+", r.toUnicode())
            if m:
                version = m.group(0)
            break
    values = {
        1: FAMILY,
        3: f"{version};BUSHEXA;{PS_PREFIX}-{weight}",
        4: f"{FAMILY} {weight}",
        6: f"{PS_PREFIX}-{weight}",
        16: FAMILY,
        17: weight,
    }
    seen: set[int] = set()
    for r in list(name.names):
        if r.nameID in (2, 17):
            r.string = weight
            seen.add(r.nameID)
        elif r.nameID in values:
            r.string = values[r.nameID]
            seen.add(r.nameID)
        elif r.nameID == 10:
            r.string = DESCRIPTION
            seen.add(10)
    for nid in (16, 17):
        if nid not in seen:
            name.setName(values[nid], nid, 3, 1, 0x409)
    if 10 not in seen:
        name.setName(DESCRIPTION, 10, 3, 1, 0x409)


def cmd_build(args) -> int:
    from fontTools import subset
    from fontTools.ttLib import TTFont

    cps = _subset_codepoints()
    mapping: dict[str, str] = {}
    built: dict[str, bytes] = {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        ufile = tmp / "unicodes.txt"
        ufile.write_text("".join(f"U+{cp:04X}\n" for cp in sorted(cps)), encoding="utf-8")
        for w in WEIGHTS:
            src = tmp / f"in-{w}.woff2"
            out = tmp / f"out-{w}.woff2"
            src.write_bytes(_load_original(w, args.source_dir, args.source_rev))
            subset.main([str(src), f"--output-file={out}", f"--unicodes-file={ufile}", *SUBSET_ARGS])
            font = TTFont(out)
            rename_font(font, w)
            font.flavor = "woff2"
            renamed = tmp / f"renamed-{w}.woff2"
            font.save(renamed)
            built[w] = renamed.read_bytes()
    # 순서: 새 파일 3개 쓰기 → style.css 갱신 → 옛 파일 삭제 (도중에 실패해도 style.css 가 가리키는 파일은 남는다)
    for w, data in built.items():
        name = hashed_name(w, data)
        atomic_write_bytes(FONT_DIR / name, data)
        mapping[w] = name
        print(f"{name} {len(data)} B")
    write_style_css(mapping)
    keep = set(mapping.values())
    for pattern in ("Pretendard-*.woff2", "BushexaUI-*.woff2"):
        for old in FONT_DIR.glob(pattern):
            if old.name not in keep:
                old.unlink()
    return 0


def _css_fonts() -> dict[str, Path]:
    out = {}
    for m in _FONT_URL_RE.finditer(STYLE_CSS.read_text(encoding="utf-8")):
        out[m.group(1)] = FONT_DIR / Path(m.group(0)).name
    return out


def cmd_check(args) -> int:
    from fontTools.ttLib import TTFont

    where = collect_chars(ROOT)
    chars = set(where)
    chars.update(chr(cp) for cp in base_codepoints())
    for f in args.extra or []:
        chars.update(extract_chars(Path(f)))
    fonts = _css_fonts()
    cmaps = {}
    total_missing = 0
    for w in WEIGHTS:
        sub = set(TTFont(fonts[w]).getBestCmap())
        orig = set(TTFont(_orig_path(w, args)).getBestCmap())
        cmaps[w] = sub
        missing, never = classify_missing(sub, orig, chars)
        total_missing += len(missing)
        print(f"[{w}] 서브셋 {len(sub)}자, 원본 {len(orig)}자, 검사 대상 {len(chars)}자, 누락 {len(missing)}")
        for ch in missing:
            print(f"  누락 {ch!r} U+{ord(ch):04X} {where.get(ch, ['(기본 범위/--extra)'])[:3]}")
        if w == WEIGHTS[0]:
            shown = " ".join(f"U+{ord(c):04X}" for c in never[:40])
            print(f"  원래 시스템 폰트 대체(원본에도 없음) {len(never)}자: {shown}")
    if len({frozenset(c) for c in cmaps.values()}) != 1:
        print("굵기별 문자표가 서로 다르다")
        total_missing += 1
    print("누락 0건" if total_missing == 0 else f"누락 합계 {total_missing}")
    return 0 if total_missing == 0 else 1


_ORIG_TMP: dict[str, Path] = {}


def _orig_path(weight: str, args) -> Path:
    if weight not in _ORIG_TMP:
        d = Path(tempfile.mkdtemp(prefix="pretendard-orig-"))
        p = d / f"Pretendard-{weight}.woff2"
        p.write_bytes(_load_original(weight, args.source_dir, args.source_rev))
        _ORIG_TMP[weight] = p
    return _ORIG_TMP[weight]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chars")
    c.add_argument("--list-sources", action="store_true")
    for name in ("build", "check"):
        p = sub.add_parser(name)
        p.add_argument("--source-rev", default=ORIGINAL_REV)
        p.add_argument("--source-dir", default=None)
        if name == "check":
            p.add_argument("--extra", action="append", help="추가로 검사할 텍스트 파일(여러 번 가능)")
    args = ap.parse_args(argv)
    return {"chars": cmd_chars, "build": cmd_build, "check": cmd_check}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
