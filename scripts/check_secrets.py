"""Pre-commit secret scan: block commits that contain API keys or .env files.

Standard library only. Scans the *staged* content (what will actually be committed).
Detected values are never printed - only the file, line and type of secret.

Usage:
    python scripts/check_secrets.py            # scan staged changes (used by the git hook)
    python scripts/check_secrets.py FILE...    # scan files on disk

Put ``secret-scan: allow`` on a line to accept an intentional, fake test value.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import PurePosixPath

MAX_FILE_BYTES = 2 * 1024 * 1024
ALLOW_PRAGMA = "secret-scan: allow"

SECRET_PATTERNS: dict[str, re.Pattern[str]] = {
    "Google / Gemini API key": re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    "Groq API key": re.compile(r"gsk_[A-Za-z0-9]{20,}"),
    "Anthropic API key": re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    "OpenAI API key": re.compile(r"sk-(?:proj-)?[A-Za-z0-9_\-]{32,}"),
    "Hugging Face token": re.compile(r"hf_[A-Za-z0-9]{30,}"),
    "GitHub token": re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})"),
    "AWS access key id": re.compile(r"(?:AKIA|ASIA)[0-9A-Z]{16}"),
    "Private key": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    # KEY=value lines in env-style text, e.g. GEMINI_API_KEY=abc123... (value of 12+ chars)
    "Secret assignment": re.compile(
        r"^\s*(?:export\s+)?[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD)[A-Z0-9_]*\s*=\s*"
        r"['\"]?(?!<)[^\s'\"#]{12,}",
        re.MULTILINE,
    ),
}

ENV_STYLE_SUFFIXES = {
    "", ".env", ".example", ".sample", ".template",
    ".sh", ".ps1", ".bat", ".cmd", ".ini", ".cfg", ".txt",
}  # fmt: skip


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"  {where}: {self.kind}"


def is_forbidden_path(path: str) -> bool:
    """True for .env files (any directory); .env.example / .env.sample are allowed."""
    name = PurePosixPath(path.replace("\\", "/")).name.lower()
    if name in {".env.example", ".env.sample", ".env.template"}:
        return False
    return name == ".env" or name.startswith(".env.") or name.endswith(".env")


def scan_text(path: str, text: str) -> list[Finding]:
    """Return secret findings in ``text``. Values themselves are not included."""
    suffix = PurePosixPath(path.replace("\\", "/")).suffix.lower()
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if ALLOW_PRAGMA in line:
            continue
        for kind, pattern in SECRET_PATTERNS.items():
            if kind == "Secret assignment" and suffix not in ENV_STYLE_SUFFIXES:
                continue  # avoid false positives such as code: api_key = settings_value
            if pattern.search(line):
                findings.append(Finding(path, lineno, kind))
                break
    return findings


def _git(*args: str) -> bytes:
    # Fixed executable and arguments built by this script only.
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout  # noqa: S603, S607


def staged_files() -> list[str]:
    out = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def _decode(data: bytes) -> str | None:
    if len(data) > MAX_FILE_BYTES or b"\0" in data[:8192]:
        return None  # binary or very large: skip content scan
    return data.decode("utf-8", errors="replace")


def scan_staged() -> list[Finding]:
    findings: list[Finding] = []
    for path in staged_files():
        if is_forbidden_path(path):
            findings.append(Finding(path, 0, ".env file must not be committed"))
            continue
        text = _decode(_git("show", f":{path}"))
        if text is not None:
            findings.extend(scan_text(path, text))
    return findings


def scan_paths(paths: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in paths:
        if is_forbidden_path(path):
            findings.append(Finding(path, 0, ".env file must not be committed"))
            continue
        with open(path, "rb") as fh:
            text = _decode(fh.read())
        if text is not None:
            findings.extend(scan_text(path, text))
    return findings


def main(argv: list[str]) -> int:
    findings = scan_paths(argv) if argv else scan_staged()
    if not findings:
        return 0
    print("Secret scan: commit blocked. Possible secrets found:", file=sys.stderr)
    for finding in findings:
        print(finding, file=sys.stderr)
    print(
        "\nRemove the secret (keep keys only in .env, which git ignores) and unstage the file:\n"
        "  git restore --staged <file>\n"
        f"If a value is an intentional fake for tests, add '{ALLOW_PRAGMA}' on that line.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
