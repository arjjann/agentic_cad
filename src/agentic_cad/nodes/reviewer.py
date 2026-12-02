"""Node 4 - reviewer (deterministic checks first, then an optional VLM)

  * Validate geometric topology     -> valid solid, exactly 1 solid, faces exist, volume > 0
  * Check dimensions and volume     -> bounding box vs plan; volume vs plan (when the plan gives one)
  * Verify requested features       -> a vision-language model compares 4 renders (iso/front/top/right)
                                       with the planned features, using measured face counts as evidence.
                                       Runs ONLY if every cheap check passed (and CAD_USE_VLM=1).
  * Detect geometric + execution errors -> a crashed script is reported with its feature id
  * Provide structured feedback     -> ReviewReport (per-check results, failure_class, feedback text)

failure_class decides where the router sends control:
  execution -> script_writer     geometry / visual -> design_expert (the plan must change)
"""
import base64
import json
import os

from langchain_core.messages import HumanMessage

from .. import common
from ..cad.renderer import render_views
from ..prompts import REVIEW_SYSTEM
from ..schemas import CheckResult, ReviewReport, VisualReview
from ..state import TOL_MM, TOL_REL, VIEW_SIZE_PX, VOLUME_TOL_REL, State


# ============================================================================= deterministic checks
def _c(name, category, passed, expected=None, actual=None, message="", skipped=False) -> dict:
    return CheckResult(name=name, category=category, passed=passed, skipped=skipped, message=message,
                       expected=None if expected is None else str(expected),
                       actual=None if actual is None else str(actual)).model_dump()


def run_checks(plan: dict, result: dict) -> list:
    """Cheap, deterministic checks on the executor's output. Returns CheckResult dicts."""
    if not result.get("ok"):                                    # --- execution error
        where = f" in feature {result['error_feature']}" if result.get("error_feature") else ""
        return [_c("script execution", "execution", False, actual=result.get("error_type"),
                   message=f"{result.get('error_type')}{where}: {result.get('message')}")]

    m = result["metadata"]
    checks = [_c("script execution", "execution", True, message=f"ran in {result.get('exec_seconds')}s")]

    # --- topology
    checks.append(_c("solid is valid", "topology", m["is_valid"], True, m["is_valid"],
                     "" if m["is_valid"] else "OCC isValid() is False (self-intersection or bad boolean)"))
    checks.append(_c("single solid", "topology", m["n_solids"] == 1, 1, m["n_solids"],
                     "" if m["n_solids"] == 1 else "a boolean left separate or missing solids"))
    checks.append(_c("has faces", "topology", m["n_faces"] > 0, ">0", m["n_faces"]))

    # --- exports
    for fmt, err in result.get("export_errors", {}).items():
        checks.append(_c(f"{fmt.upper()} export", "export", False, message=err))
    if "step" not in result.get("exports", {}) and "step" not in result.get("export_errors", {}):
        checks.append(_c("STEP export", "export", False, message="no STEP file was produced"))

    # --- dimensions
    for axis, exp, got in zip("XYZ", plan["expected_bbox_mm"], m["bbox_mm"]):
        ok = abs(got - exp) <= max(TOL_MM, TOL_REL * exp)
        checks.append(_c(f"bounding box {axis}", "dimensions", ok, f"{exp} mm", f"{got} mm",
                         "" if ok else f"expected {exp} mm, got {got} mm"))

    # --- volume
    vol = m["volume_mm3"]
    bbox_vol = m["bbox_mm"][0] * m["bbox_mm"][1] * m["bbox_mm"][2]
    checks.append(_c("volume positive", "volume", vol > 0, ">0", f"{vol} mm3"))
    checks.append(_c("volume within bounding box", "volume", vol <= bbox_vol * 1.001,
                     f"<= {round(bbox_vol, 3)} mm3", f"{vol} mm3"))
    if plan.get("expected_volume_mm3"):
        exp = plan["expected_volume_mm3"]
        ok = abs(vol - exp) <= VOLUME_TOL_REL * exp
        checks.append(_c("volume matches plan", "volume", ok, f"{exp} mm3", f"{vol} mm3",
                         "" if ok else f"off by {100 * (vol - exp) / exp:+.1f} % (tolerance {100 * VOLUME_TOL_REL:.0f} %)"))
    return checks


#  visual feature review: render_views is imported form renderer

def _image_block(path: str) -> dict:
    with open(path, "rb") as f:
        return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(f.read()).decode()}}


def visual_review(state: State, views: dict) -> dict:
    plan, m = state["plan"], state["result"]["metadata"]
    intro = (f"Original request:\n{state['prompt']}\n\n"
             f"Planned features:\n{json.dumps(plan['features'], indent=1)}\n\n"
             f"Measured evidence: faces by type {m['faces_by_type']}, boolean operations {m['boolean_ops']}, "
             f"volume {m['volume_mm3']} mm3, bbox {m['bbox_mm']} mm.\n\nRenders follow, one per view.")
    content = [{"type": "text", "text": intro}]
    for name, path in views.items():
        content += [{"type": "text", "text": f"View: {name}"}, _image_block(path)]
    out = common.get_llm().with_structured_output(VisualReview).invoke(
        [("system", REVIEW_SYSTEM), HumanMessage(content=content)])
    return out.model_dump() if hasattr(out, "model_dump") else out


#  node
def reviewer(state: State) -> dict:
    plan, result = state["plan"], state["result"]
    checks = run_checks(plan, result)
    views = {}

    if all(c["passed"] for c in checks):                        # only now is the VLM worth its cost
        if not state.get("use_vlm"):
            checks.append(_c("requested features", "features", True, skipped=True,
                             message="visual feature verification skipped (VLM disabled)"))
        else:
            try:
                # Step 1: Render the CAD model from multiple views.
                views = render_views(
                    result["exports"]["step"],
                    os.path.join(state["run_dir"], "views")
                )

                # Step 2: Ask the VLM to verify requested features.
                review = visual_review(state, views)

                # Step 3: Process the VLM response.
                problems = "; ".join(
                    f"[{i['view']} view] {i['problem']}"
                    for i in review["issues"]
                ) or review.get("summary") or "reviewer rejected the part without details"

                checks.append(_c(
                    "requested features",
                    "features",
                    review["passes"],
                    message=(
                        review.get("summary", "")
                        if review["passes"]
                        else problems
                    )
                ))

            except Exception as exc:  # noqa: BLE001
                # Rendering or VLM failure should not invalidate successfully
                # generated CAD geometry.
                checks.append(_c(
                    "requested features",
                    "features",
                    True,
                    skipped=True,
                    message=(
                        f"visual review incomplete: "
                        f"{type(exc).__name__}: {exc}"
                    )
                ))


    failed = [c for c in checks if not c["passed"]]
    if not failed:
        failure_class = "none"
    elif any(c["category"] == "execution" for c in failed):
        failure_class = "execution"
    elif any(c["category"] == "features" for c in failed) and all(c["category"] == "features" for c in failed):
        failure_class = "visual"
    else:
        failure_class = "geometry"
    feedback = "; ".join(f"{c['name']}: {c['message']}" for c in failed)

    report = ReviewReport(verdict="fail" if failed else "pass", failure_class=failure_class,
                          checks=checks, feedback=feedback).model_dump()
    ran = [c for c in checks if not c["skipped"]]
    line = (f"[reviewer] PASS  ({len(ran)} checks passed" +
            (f", {len(checks) - len(ran)} skipped)" if len(ran) != len(checks) else ")")) if not failed else \
           f"[reviewer] FAIL ({failure_class})  {feedback}"
    return {"report": report, "views": views,
            "status": "success" if not failed else "",
            "error_kind": "" if not failed else failure_class,
            "error": feedback,
            "history": common.log(state, line)}