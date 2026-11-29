"""Deterministic validation of an executor result: topology, exports, dimensions, volume.

Pure functions over plain dicts (no LangGraph, no LLM), so they are easy to test and to reuse
in an MCP tool. Each check is a CheckResult dict (see schemas.py).
"""
from ..schemas import CheckResult
from ..state import STEP_ROUNDTRIP, TOL_MM, TOL_REL, VOLUME_TOL_REL


def check_result(name, category, passed, expected=None, actual=None, message="", skipped=False) -> dict:
    return CheckResult(name=name, category=category, passed=passed, skipped=skipped, message=message,
                       expected=None if expected is None else str(expected),
                       actual=None if actual is None else str(actual)).model_dump()


def step_roundtrip(step_path: str, expected_volume: float) -> tuple:
    """Re-import the exported STEP and re-measure it: proves the FILE is good, not just the in-memory shape."""
    try:
        import cadquery as cq
        shapes = [v for v in cq.importers.importStep(step_path).vals() if isinstance(v, cq.Shape)]
        if not shapes:
            return False, "the STEP file contains no shapes"
        shape = shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes)
        volume, valid, solids = shape.Volume(), shape.isValid(), len(shape.Solids())
    except Exception as exc:                                   # noqa: BLE001 - any import failure = bad file
        return False, f"STEP could not be re-imported: {type(exc).__name__}: {exc}"
    if not valid or solids < 1:
        return False, f"re-imported STEP is invalid (valid={valid}, solids={solids})"
    if abs(volume - expected_volume) > 1e-3 * max(expected_volume, 1.0):
        return False, f"re-imported volume {volume:.3f} differs from built volume {expected_volume:.3f}"
    return True, f"re-imported: valid, {solids} solid(s), volume {volume:.3f} mm3"


def run_checks(plan: dict, result: dict, roundtrip: bool = STEP_ROUNDTRIP) -> list:
    """All cheap checks, in order. Returns CheckResult dicts (failed ones have passed=False)."""
    if not result.get("ok"):                                    # --- execution error
        where = f" in feature {result['error_feature']}" if result.get("error_feature") else ""
        return [check_result("script execution", "execution", False, actual=result.get("error_type"),
                             message=f"{result.get('error_type')}{where}: {result.get('message')}")]

    m = result["metadata"]
    checks = [check_result("script execution", "execution", True, message=f"ran in {result.get('exec_seconds')}s")]

    # --- topology
    checks.append(check_result("solid is valid", "topology", m["is_valid"], True, m["is_valid"],
                               "" if m["is_valid"] else "OCC isValid() is False (self-intersection or bad boolean)"))
    checks.append(check_result("single solid", "topology", m["n_solids"] == 1, 1, m["n_solids"],
                               "" if m["n_solids"] == 1 else "a boolean left separate or missing solids"))
    checks.append(check_result("has faces", "topology", m["n_faces"] > 0, ">0", m["n_faces"]))

    # --- exports
    for fmt, err in result.get("export_errors", {}).items():
        checks.append(check_result(f"{fmt.upper()} export", "export", False, message=err))
    step = result.get("exports", {}).get("step")
    if step is None and "step" not in result.get("export_errors", {}):
        checks.append(check_result("STEP export", "export", False, message="no STEP file was produced"))
    if step and roundtrip:
        ok, msg = step_roundtrip(step, m["volume_mm3"])
        checks.append(check_result("STEP round-trip", "export", ok, message=msg))

    # --- dimensions
    for axis, exp, got in zip("XYZ", plan["expected_bbox_mm"], m["bbox_mm"]):
        ok = abs(got - exp) <= max(TOL_MM, TOL_REL * exp)
        checks.append(check_result(f"bounding box {axis}", "dimensions", ok, f"{exp} mm", f"{got} mm",
                                   "" if ok else f"expected {exp} mm, got {got} mm"))

    # --- volume
    vol = m["volume_mm3"]
    bbox_vol = m["bbox_mm"][0] * m["bbox_mm"][1] * m["bbox_mm"][2]
    checks.append(check_result("volume positive", "volume", vol > 0, ">0", f"{vol} mm3"))
    checks.append(check_result("volume within bounding box", "volume", vol <= bbox_vol * 1.001,
                               f"<= {round(bbox_vol, 3)} mm3", f"{vol} mm3"))
    if plan.get("expected_volume_mm3"):
        exp = plan["expected_volume_mm3"]
        ok = abs(vol - exp) <= VOLUME_TOL_REL * exp
        checks.append(check_result(
            "volume matches plan", "volume", ok, f"{exp} mm3", f"{vol} mm3",
            "" if ok else f"off by {100 * (vol - exp) / exp:+.1f} % (tolerance {100 * VOLUME_TOL_REL:.0f} %)"))
    return checks


def classify(checks: list) -> str:
    """Failure class: none | execution | geometry | visual. It decides where the router sends control."""
    failed = [c for c in checks if not c["passed"]]
    if not failed:
        return "none"
    if any(c["category"] == "execution" for c in failed):
        return "execution"
    if all(c["category"] == "features" for c in failed):
        return "visual"
    return "geometry"


def feedback_text(checks: list) -> str:
    """One line the next node can read: every failed check with its message."""
    return "; ".join(f"{c['name']}: {c['message']}" for c in checks if not c["passed"])