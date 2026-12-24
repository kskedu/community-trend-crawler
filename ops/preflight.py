"""merge 전 운영 호환 검사 (2026-12-22 #67 장애 후속).

배경: 로컬 3.12 에서 전체 시험이 통과했지만 운영 runner(Python 3.11)에서 문법 오류로 full 실행 전체가
import 단계에서 멈췄다. 이 검사는 **운영과 같은 Python** 으로 돌려야 의미가 있다.

실행(로컬 · 추가 CI 없음):
    <python3.11> -m ops.preflight            # 문법·import·의존성 (수 초)
    <python3.11> -m ops.preflight --tests    # + 전체 시험

검사 항목:
  1. 버전: 실행 중인 Python 이 운영 workflow 의 python-version 과 같다(다르면 즉시 실패 — 검사 무의미).
  2. 문법: 저장소의 모든 .py(시험 포함)를 이 Python 으로 compile 한다(.pyc 를 쓰지 않는다).
  3. import: 실행 진입점(main·ops.crawl_alert·news_naver_press)과 패키지의 모든 모듈을 import 하고,
     main 의 사이트 모듈 불러오기 실패가 0 인지 본다(운영은 실패한 사이트만 빼고 돌지만 merge 전엔 0 이어야 한다).
  4. 의존성: requirements*.txt·constraints.txt(간접 의존성 포함 운영 검증 구성)의 고정(==) 버전과 설치 버전이 같다.
  5. (--tests) 전체 unittest.

네트워크·DB 를 호출하지 않는다(모듈 import 만). 종료 코드 0 = 통과, 1 = 실패, 2 = 다른 Python 으로 실행.
"""
import importlib
import importlib.metadata
import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOWS = (".github/workflows/crawl.yml", ".github/workflows/naver-press-popular.yml")
PACKAGES = ("db", "keywords", "news", "news_naver_press", "ops", "processor", "scrapers")
ENTRY_MODULES = ("config", "models", "main", "ops.crawl_alert", "news_naver_press.__main__")
REQUIREMENTS = ("requirements.txt", "requirements-dev.txt", "requirements-pg.txt", "constraints.txt")
_SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules"}


def workflow_python_versions(root=ROOT):
    """운영 workflow 의 python-version 값 집합. 하나로 모이지 않으면 호출자가 실패 처리한다."""
    found = set()
    for rel in WORKFLOWS:
        path = os.path.join(root, rel)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            found.update(re.findall(r'python-version:\s*["\']?([0-9]+\.[0-9]+)', f.read()))
    return found


def python_files(root=ROOT):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in _SKIP_DIRS and not x.startswith(".venv"))
        out.extend(os.path.join(d, f) for f in sorted(files) if f.endswith(".py"))
    return out


def compile_errors(paths):
    errors = []
    for path in paths:
        try:
            with open(path, "rb") as f:
                compile(f.read(), path, "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as e:  # ValueError: 널 바이트 등
            errors.append(f"{os.path.relpath(path, ROOT)}:{getattr(e, 'lineno', '?')} {type(e).__name__}: {e}")
    return errors


def package_modules(root=ROOT):
    mods = []
    for pkg in PACKAGES:
        base = os.path.join(root, pkg)
        for d, dirs, files in os.walk(base):
            dirs[:] = sorted(x for x in dirs if x not in _SKIP_DIRS and x != "fixtures")
            for f in sorted(files):
                if f.endswith(".py") and f != "__main__.py":
                    rel = os.path.relpath(os.path.join(d, f), root)[:-3].replace(os.sep, ".")
                    mods.append(rel[:-len(".__init__")] if rel.endswith(".__init__") else rel)
    return mods


def import_errors(modules):
    errors = []
    for name in modules:
        try:
            importlib.import_module(name)
        except Exception as e:  # SyntaxError·ImportError 포함
            errors.append(f"{name}: {type(e).__name__}: {str(e)[:200]}")
    main = sys.modules.get("main")
    if main is not None:
        for attr in ("SCRAPER_LOAD_FAILED", "KEYWORD_LOAD_FAILED"):
            for source, kind in sorted(getattr(main, attr, {}).items()):
                errors.append(f"main.{attr}: {source}: {kind}")
    return errors


def pinned_requirements(root=ROOT):
    pins = {}
    for rel in REQUIREMENTS:
        path = os.path.join(root, rel)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"\s*([A-Za-z0-9_.\-]+)\s*==\s*([^\s#;]+)", line)
                if m:
                    pins[m.group(1)] = m.group(2)
    return pins


def dependency_errors(pins, version_of=importlib.metadata.version):
    errors = []
    for name, want in sorted(pins.items()):
        try:
            got = version_of(name)
        except importlib.metadata.PackageNotFoundError:
            errors.append(f"{name}: 설치 안 됨 (요구 {want})")
            continue
        if got != want:
            errors.append(f"{name}: 설치 {got} ≠ 요구 {want}")
    return errors


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    running = f"{sys.version_info.major}.{sys.version_info.minor}"
    wanted = workflow_python_versions()
    if len(wanted) != 1:
        print(f"[preflight] 실패: 운영 workflow 의 python-version 이 하나가 아니다: {sorted(wanted)}")
        return 1
    want = next(iter(wanted))
    if running != want:
        print(f"[preflight] 중단: 운영은 Python {want}, 지금은 {running} — 운영과 같은 Python 으로 다시 실행하세요.")
        return 2

    os.chdir(ROOT)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    files = python_files()
    sections = [
        ("문법", f"{len(files)}개 파일", compile_errors(files)),
    ]
    modules = list(ENTRY_MODULES) + [m for m in package_modules() if m not in ENTRY_MODULES]
    sections.append(("import", f"{len(modules)}개 모듈", import_errors(modules)))
    pins = pinned_requirements()
    sections.append(("의존성", f"{len(pins)}개 고정", dependency_errors(pins)))

    failed = False
    for name, scope, errors in sections:
        print(f"[preflight] {name}: {scope} — {'통과' if not errors else f'실패 {len(errors)}건'}")
        for e in errors:
            print(f"    {e}")
        failed = failed or bool(errors)

    if "--tests" in argv and not failed:
        print("[preflight] 전체 시험 실행")
        result = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"], cwd=ROOT)
        failed = result.returncode != 0
        print(f"[preflight] 전체 시험: {'통과' if not failed else '실패'}")

    print(f"[preflight] Python {running}: {'통과' if not failed else '실패'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
