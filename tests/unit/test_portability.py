"""Guards for running on Windows (developers use VS Code + PowerShell).

These can't run on Windows here, so they check the known Windows pitfalls
statically: platform-specific dependencies, Unix-only imports, and text I/O
that would silently use the Windows default encoding (cp1252) instead of UTF-8.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _lock_lines() -> list[str]:
    return [l for l in (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.startswith("#")]


def test_uvloop_is_excluded_on_windows():
    line = next(l for l in _lock_lines() if l.startswith("uvloop=="))
    assert 'sys_platform != "win32"' in line


def test_windows_only_colorama_is_pinned():
    line = next(l for l in _lock_lines() if l.startswith("colorama=="))
    assert 'sys_platform == "win32"' in line


def test_every_lock_line_is_pinned_exactly():
    for line in _lock_lines():
        spec = line.split(";")[0].split("  #")[0].strip()
        assert "==" in spec or re.search(r"@ https://.+#sha256=[0-9a-f]{64}$", spec), line


def test_no_unused_psycopg():
    assert not any(l.lower().startswith("psycopg") for l in _lock_lines())


def _python_files():
    return [*ROOT.joinpath("src").rglob("*.py"), *ROOT.joinpath("tests").rglob("*.py")]


def test_no_top_level_unix_only_imports():
    unix_only = {"resource", "fcntl", "termios", "pwd", "grp"}
    for f in _python_files():
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in tree.body:  # module level only; guarded imports inside functions are fine
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not (set(names) & unix_only), f"{f}: {names}"


def test_text_io_always_states_an_encoding():
    offenders = []
    for f in _python_files():
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name not in ("read_text", "write_text", "open"):
                continue
            modes = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            modes += [k.value.value for k in node.keywords if k.arg == "mode" and isinstance(k.value, ast.Constant)]
            binary = any("b" in m for m in modes if len(m) <= 3)
            if not binary and "encoding" not in {k.arg for k in node.keywords}:
                offenders.append(f"{f.relative_to(ROOT)}:{node.lineno}")
    assert offenders == []


def test_powershell_script_covers_the_makefile():
    make_targets = set(re.findall(r"^([a-z][a-z-]*):", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M))
    ps = (ROOT / "run.ps1").read_text(encoding="utf-8")
    ps_commands = set(re.findall(r'^\s+"([a-z][a-z-]*)"\s*\{', ps, re.M))
    assert {"run", "test", "up", "down", "clean", "benchmark", "dataset", "evaluate", "samples"} <= ps_commands
    assert make_targets - {"api", "test-local", "build"} <= ps_commands | {"build"}


def test_env_example_has_no_secrets_and_matching_db_settings():
    env = dict(l.split("=", 1) for l in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
               if l and not l.startswith("#") and "=" in l)
    assert env["OPENAI_API_KEY"] == "" and env["GOOGLE_API_KEY"] == ""
    url = env["DATABASE_URL"]
    assert f"{env['POSTGRES_USER']}:{env['POSTGRES_PASSWORD']}@localhost:{env['POSTGRES_HOST_PORT']}/" \
           f"{env['POSTGRES_DB']}" in url
