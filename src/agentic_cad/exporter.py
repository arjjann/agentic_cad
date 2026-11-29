
"""Package a completed agentic CAD run into a user-facing deliverable folder."""

import json
import re
import shutil
from pathlib import Path


def _safe_name(name: str) -> str:
    """Convert a part name into a filesystem-safe filename."""
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(name).strip())
    return name.strip("_") or "part"


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, default=str))


def export_bundle(final: dict, out_root, formats, name=None) -> dict:
    """Collect CAD outputs and diagnostics into one deliverable folder."""

    plan = final.get("plan") or {}
    report = final.get("report") or {}
    result = final.get("result") or {}
    metadata = result.get("metadata") or {}

    part_name = name or plan.get("part_name") or "part"
    stem = _safe_name(part_name)

    ok = (
        final.get("status") == "success"
        and report.get("verdict") == "pass"
        and result.get("ok", False)
    )

    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)

    # A separate directory for each generated part.
    out_dir = out_root / stem
    counter = 2
    while out_dir.exists():
        out_dir = out_root / f"{stem}_{counter}"
        counter += 1
    out_dir.mkdir(parents=True)

    files = {}

    # Copy validated CAD exports only.
    if ok:
        for fmt in formats:
            source = (result.get("exports") or {}).get(fmt)
            if not source:
                continue

            source = Path(source)
            if source.is_file():
                destination = out_dir / f"{stem}.{fmt}"
                shutil.copy2(source, destination)
                files[destination.name] = destination

    # Save the generated script, including failed attempts for diagnosis.
    script_source = final.get("run_dir")
    if script_source:
        script_source = Path(script_source) / "final.py"
        if script_source.is_file():
            destination = out_dir / "final.py"
            shutil.copy2(script_source, destination)
            files[destination.name] = destination

    # Save the plan and review report.
    plan_path = out_dir / "plan.json"
    _write_json(plan_path, plan)
    files[plan_path.name] = plan_path

    report_path = out_dir / "report.json"
    _write_json(report_path, report)
    files[report_path.name] = report_path

    # Preserve rendered views when available.
    for view_name, source in (final.get("views") or {}).items():
        source = Path(source)
        if source.is_file():
            destination = out_dir / f"view_{_safe_name(view_name)}{source.suffix}"
            shutil.copy2(source, destination)
            files[destination.name] = destination

    checks = report.get("checks", [])
    passed = sum(1 for c in checks if c.get("passed") and not c.get("skipped"))
    skipped = sum(1 for c in checks if c.get("skipped"))

    validation = {
        "verdict": report.get("verdict", "fail"),
        "passed": passed,
        "skipped": skipped,
        "failed": sum(1 for c in checks if not c.get("passed")),
        "feedback": report.get("feedback", ""),
        "checks": checks,
    }

    attempts = {
        "executor_runs": final.get("runs", 0),
        "code_retries": final.get("code_retries", 0),
        "plan_retries": final.get("plan_retries", 0),
    }

    manifest = {
        "part_name": part_name,
        "status": "success" if ok else "needs_human_review",
        "metadata": metadata,
        "validation": validation,
        "attempts": attempts,
        "files": list(files.keys()),
    }

    manifest_path = out_dir / "manifest.json"
    _write_json(manifest_path, manifest)
    files[manifest_path.name] = manifest_path

    # Human-readable summary.
    if ok:
        bbox = metadata.get("bbox_mm", [])
        dimensions = " x ".join(str(v) for v in bbox)
        summary = (
            f"# {part_name}\n\n"
            f"**Status:** Validated successfully\n\n"
            f"**Bounding box:** {dimensions} mm\n\n"
            f"**Volume:** {metadata.get('volume_mm3')} mm³\n\n"
            f"**Validation:** {passed} checks passed, {skipped} skipped\n\n"
            f"**Executor runs:** {attempts['executor_runs']}\n"
        )
    else:
        summary = (
            f"# {part_name}\n\n"
            f"**Status:** Needs human review\n\n"
            f"**Problem:** {validation['feedback'] or 'The design did not pass validation.'}\n\n"
            f"**Executor runs:** {attempts['executor_runs']}\n"
        )

    summary_path = out_dir / "summary.md"
    summary_path.write_text(summary)
    files[summary_path.name] = summary_path

    return {
        "ok": ok,
        "out_dir": out_dir,
        "files": files,
        "manifest": manifest,
    }
