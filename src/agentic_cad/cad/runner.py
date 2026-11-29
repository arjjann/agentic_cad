"""Runs a generated script in a subprocess (via harness.py) and returns plain dicts.

This is the body of a future `execute_cadquery` MCP tool: nothing here knows about LangGraph.

SAFETY: restricted builtins, resource limits and a scrubbed environment make accidents unlikely,
but a subprocess is NOT a security sandbox. For untrusted use, run it in a container.
"""
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

from ..state import EXPORT_FORMATS, MEMORY_LIMIT_MB, TIMEOUT_S

HARNESS = Path(__file__).with_name("harness.py")
MARK = "@@RESULT@@"
_SECRET_WORDS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")


def _clean_env() -> dict:
    """The script's process must never see API keys or tokens from the parent environment."""
    env = {k: v for k, v in os.environ.items() if not any(w in k.upper() for w in _SECRET_WORDS)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_cadquery(code: str, params: dict, base_path: str, formats=EXPORT_FORMATS,
                 timeout: int = TIMEOUT_S, memory_mb: int = MEMORY_LIMIT_MB) -> dict:
    """Execute `code` with parameters `P`; exports go to `<base_path>.<format>`.
    Returns {"ok": True, metadata, exports, export_errors, exec_seconds}
         or {"ok": False, error_type, error_line, message}."""
    request = json.dumps({"code": code, "params": params, "base_path": base_path,
                          "formats": list(formats), "memory_mb": memory_mb, "cpu_seconds": timeout})
    try:
        proc = subprocess.run([sys.executable, str(HARNESS)], input=request, capture_output=True, text=True,
                              timeout=timeout, env=_clean_env(), cwd=os.path.dirname(os.path.abspath(base_path)))
    except subprocess.TimeoutExpired:
        return {"ok": False, "error_type": "Timeout", "error_line": None,
                "message": f"script ran longer than {timeout}s (infinite loop or very heavy geometry)"}

    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(MARK):
            return json.loads(line[len(MARK):])
    if proc.returncode == -signal.SIGXCPU:
        return {"ok": False, "error_type": "Timeout", "error_line": None,
                "message": f"script exceeded the {timeout}s CPU limit"}
    if proc.returncode == -signal.SIGKILL:
        return {"ok": False, "error_type": "Killed", "error_line": None,
                "message": "process was killed (probably out of memory)"}
    return {"ok": False, "error_type": "HarnessCrash", "error_line": None,
            "message": "\n".join((proc.stderr or proc.stdout).splitlines()[-10:])}


def feature_at_line(code: str, lineno) -> str:
    """The last `# feature: <id>` marker at or above `lineno` = the feature that failed."""
    if not lineno:
        return ""
    found = ""
    for i, text in enumerate(code.splitlines(), start=1):
        if i > lineno:
            break
        m = re.search(r"#\s*feature:\s*(\S+)", text)
        if m:
            found = m.group(1)
    return found