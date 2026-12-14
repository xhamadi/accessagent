"""Tests for the pre-commit secret scan (scripts/check_secrets.py and .githooks/pre-commit).

Fake keys are assembled at runtime so this file itself never contains a key-shaped string.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_secrets.py"
HOOK = ROOT / ".githooks" / "pre-commit"

_spec = importlib.util.spec_from_file_location("check_secrets", SCRIPT)
assert _spec and _spec.loader
check_secrets = importlib.util.module_from_spec(_spec)
sys.modules["check_secrets"] = check_secrets  # dataclasses look the module up while loading
_spec.loader.exec_module(check_secrets)

FAKE_GEMINI = "AI" + "za" + "Sy" + "X" * 33
FAKE_GROQ = "gs" + "k_" + "a1B2" * 10
FAKE_GITHUB = "gh" + "p_" + "Z" * 36
FAKE_PRIVATE_KEY = "-----BEGIN " + "RSA PRIVATE KEY-----"


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (f'client = Client(api_key="{FAKE_GEMINI}")', "Google / Gemini API key"),
        (f"GROQ={FAKE_GROQ}", "Groq API key"),
        (f"token: {FAKE_GITHUB}", "GitHub token"),
        (FAKE_PRIVATE_KEY, "Private key"),
    ],
)
def test_detects_known_key_formats(text: str, kind: str) -> None:
    findings = check_secrets.scan_text("src/app.py", f"x = 1\n{text}\n")
    assert [(f.line, f.kind) for f in findings] == [(2, kind)]


def test_detects_secret_assignment_in_env_style_files() -> None:
    text = "LOG_LEVEL=INFO\nMY_SERVICE_API_KEY=abcdefghijklmnop123\n"
    assert [f.line for f in check_secrets.scan_text("deploy/settings.env", text)] == [2]
    assert [f.line for f in check_secrets.scan_text(".env.example", text)] == [2]


@pytest.mark.parametrize(
    "text",
    [
        "GEMINI_API_KEY=\n",  # empty value, as in .env.example
        "GEMINI_API_KEY=<your-key-here>\n",
        "api_key = settings.gemini_api_key_value\n",  # code, not a secret
        "password_field = 'Password'\n",
    ],
)
def test_no_false_positives(text: str) -> None:
    assert check_secrets.scan_text("src/app.py", text) == []
    assert check_secrets.scan_text(".env.example", text) == []


def test_allow_pragma() -> None:
    text = f'FAKE = "{FAKE_GEMINI}"  # secret-scan: allow\n'
    assert check_secrets.scan_text("tests/test_x.py", text) == []


@pytest.mark.parametrize(
    ("path", "forbidden"),
    [
        (".env", True),
        ("config/.env", True),
        (".env.local", True),
        (".env.production", True),
        ("prod.env", True),
        (".env.example", False),
        ("docs/environment.md", False),
        ("src/accessagent/env.py", False),
    ],
)
def test_forbidden_paths(path: str, forbidden: bool) -> None:
    assert check_secrets.is_forbidden_path(path) is forbidden


def test_findings_never_contain_the_secret_value() -> None:
    findings = check_secrets.scan_text("a.py", f'k = "{FAKE_GEMINI}"\n')
    assert findings
    assert all(FAKE_GEMINI not in str(f) for f in findings)


# --- end to end: the real hook in a throwaway git repository ---------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / "check_secrets.py")
    (tmp_path / ".githooks").mkdir()
    shutil.copy(HOOK, tmp_path / ".githooks" / "pre-commit")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "core.hooksPath", ".githooks")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    return tmp_path


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "SECRET_SCAN_PYTHON": sys.executable}
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _commit(
    repo: Path, name: str, content: str, *, force: bool = False
) -> subprocess.CompletedProcess[str]:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(content, encoding="utf-8")
    _git(repo, "add", *(["-f"] if force else []), name)
    return _git(repo, "commit", "-m", f"add {name}")


def test_hook_allows_clean_commit(repo: Path) -> None:
    result = _commit(repo, "app.py", "print('hello')\n")
    assert result.returncode == 0, result.stderr


def test_hook_blocks_fake_api_key(repo: Path) -> None:
    result = _commit(repo, "config.py", f'GEMINI = "{FAKE_GEMINI}"\n')
    assert result.returncode != 0
    assert "commit blocked" in result.stderr
    assert "config.py:1: Google / Gemini API key" in result.stderr
    assert FAKE_GEMINI not in result.stderr + result.stdout
    assert _git(repo, "log", "--oneline").stdout == ""  # nothing was committed


def test_hook_blocks_env_file(repo: Path) -> None:
    result = _commit(repo, ".env", "LOG_LEVEL=INFO\n")
    assert result.returncode != 0
    assert ".env file must not be committed" in result.stderr
