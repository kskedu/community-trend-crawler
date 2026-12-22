"""ops.preflight(merge 전 운영 호환 검사) 회귀 테스트 (2026-12-22 #67 장애 후속).

네트워크·DB 를 호출하지 않는다. 운영 Python 과 다른 Python 으로 실행하면 main() 이 2 를 돌려야 한다.
"""
import importlib.metadata
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops import preflight  # noqa: E402


def _write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class WorkflowVersionTest(unittest.TestCase):
    def test_reads_python_version_from_both_workflows(self):
        with tempfile.TemporaryDirectory() as d:
            _write(d, ".github/workflows/crawl.yml", 'with:\n  python-version: "3.11"\n')
            _write(d, ".github/workflows/naver-press-popular.yml", "python-version: '3.11'\n")
            self.assertEqual(preflight.workflow_python_versions(d), {"3.11"})
            _write(d, ".github/workflows/naver-press-popular.yml", "python-version: 3.12\n")
            self.assertEqual(preflight.workflow_python_versions(d), {"3.11", "3.12"})

    def test_repo_workflows_agree(self):
        self.assertEqual(len(preflight.workflow_python_versions()), 1)

    def test_other_python_is_refused_with_2(self):
        running = f"{sys.version_info.major}.{sys.version_info.minor}"
        with patch.object(preflight, "workflow_python_versions", return_value={"2.7"}):
            self.assertEqual(preflight.main([]), 2)
        with patch.object(preflight, "workflow_python_versions", return_value={running, "2.7"}):
            self.assertEqual(preflight.main([]), 1)   # 운영 버전이 하나로 모이지 않으면 실패


class CompileTest(unittest.TestCase):
    def test_syntax_error_reported_with_line(self):
        with tempfile.TemporaryDirectory() as d:
            good = _write(d, "a.py", "x = 1\n")
            bad = _write(d, "b.py", "x = 1\ndef (:\n")
            errors = preflight.compile_errors([good, bad])
        self.assertEqual(len(errors), 1)
        self.assertIn("b.py:2 SyntaxError", errors[0])

    @unittest.skipUnless(sys.version_info[:2] == (3, 11), "운영 Python(3.11)에서만 의미 있는 대조")
    def test_1222_fstring_backslash_rejected_on_311(self):
        with tempfile.TemporaryDirectory() as d:
            bad = _write(d, "k.py", 'x = "a"\ny = f"{x.replace(chr(10), \'\\\\n\')}"\n')
            self.assertEqual(len(preflight.compile_errors([bad])), 1)

    def test_python_files_skip_venv_and_git(self):
        with tempfile.TemporaryDirectory() as d:
            _write(d, "m.py", "")
            _write(d, ".venv311/lib/x.py", "")
            _write(d, ".git/hooks/y.py", "")
            _write(d, "pkg/__pycache__/z.py", "")
            files = [os.path.relpath(p, d) for p in preflight.python_files(d)]
        self.assertEqual(files, ["m.py"])


class ModulesTest(unittest.TestCase):
    def test_package_modules_cover_sites_and_skip_fixtures(self):
        mods = preflight.package_modules()
        for name in ("keywords.daangn", "scrapers.ygosu", "db.supabase", "ops.crawl_alert", "news"):
            self.assertIn(name, mods)
        self.assertFalse([m for m in mods if "fixtures" in m or m.endswith("__main__")])

    def test_import_errors_include_main_load_failures(self):
        import main as m
        with patch.dict(m.KEYWORD_LOAD_FAILED, {"daangn": "SyntaxError"}, clear=True):
            errors = preflight.import_errors(["config"])
        self.assertEqual(errors, ["main.KEYWORD_LOAD_FAILED: daangn: SyntaxError"])

    def test_missing_module_reported(self):
        errors = preflight.import_errors(["iso_preflight_no_such_module"])
        self.assertEqual(len(errors), 1)
        self.assertIn("ModuleNotFoundError", errors[0])


class DependencyTest(unittest.TestCase):
    def test_pins_parsed_from_requirements(self):
        pins = preflight.pinned_requirements()
        self.assertEqual(pins.get("requests"), "2.31.0")
        self.assertIn("PyYAML", pins)   # requirements-dev.txt 도 읽는다

    def test_constraints_pin_indirect_dependencies(self):
        # 간접 의존성(예: soupsieve·numpy)까지 운영 검증 버전으로 고정하고, 검사 대상에 넣는다(2026-12-22).
        pins = preflight.pinned_requirements()
        for name in ("soupsieve", "numpy", "httpx", "urllib3"):
            self.assertIn(name, pins)

    def test_workflows_install_with_constraints(self):
        for rel in preflight.WORKFLOWS:
            with open(os.path.join(preflight.ROOT, rel), encoding="utf-8") as f:
                self.assertIn("pip install -r requirements.txt -c constraints.txt", f.read(), rel)

    def test_mismatch_and_missing_reported(self):
        def version_of(name):
            if name == "absent":
                raise importlib.metadata.PackageNotFoundError(name)
            return {"same": "1.0", "other": "2.0"}[name]
        errors = preflight.dependency_errors({"same": "1.0", "other": "1.9", "absent": "3"}, version_of)
        self.assertEqual(errors, ["absent: 설치 안 됨 (요구 3)", "other: 설치 2.0 ≠ 요구 1.9"])


if __name__ == "__main__":
    unittest.main()
