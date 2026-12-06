"""Check the exact Git index without displaying credential values.

Run before committing. This catches common credentials and forbidden runtime
files; it is not a substitute for reviewing the staged diff.
"""

import re
import subprocess
from pathlib import PurePosixPath

PATTERNS = {
    "Telegram token": rb"\b\d{8,12}:[A-Za-z0-9_-]{30,50}\b",
    "GitHub token": rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b",
    "private key": rb"-{5}BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-{5}",
    "AWS access key": rb"\bAKIA[0-9A-Z]{16}\b",
    "literal credential": (
        rb"(?i)(?:api_key|token|password|secret)\s*[=:]\s*[\"']"
        rb"([A-Za-z0-9_+/=-]{32,})[\"']"
    ),
}


def main():
    files = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
    failures = []
    for name in filter(None, files):
        path = PurePosixPath(name)
        forbidden = (
            path.name.startswith(".env")
            and path.name != ".env.example"
            or any(
                part in {"data", "bbb-data", "vexa-data", ".vendor", ".venv", "__pycache__"}
                for part in path.parts
            )
            or path.name == "compose.workers.yaml"
            or ".session-" in path.name
            or path.suffix
            in {
                ".sqlite",
                ".sqlite3",
                ".db",
                ".log",
                ".mp4",
                ".mkv",
                ".webm",
                ".key",
                ".pem",
                ".session",
                ".har",
            }
        )
        if forbidden:
            failures.append((name, "runtime/private file"))
        data = subprocess.check_output(["git", "show", ":" + name])
        for label, pattern in PATTERNS.items():
            if re.search(pattern, data):
                failures.append((name, label))
    for name, label in failures:
        print(f"{name}: {label}")
    if failures:
        raise SystemExit(1)
    print(f"Checked {sum(bool(name) for name in files)} tracked files; no matching credentials/runtime data.")


if __name__ == "__main__":
    main()
