"""Node 1 - design_expert (LLM + deterministic plan validation)

  * Understand user requirements        -> requirements_summary (+ user clarifications, if any)
  * Identify geometric features         -> plan.features
  * Resolve dimensions and constraints  -> plan.parameters (user/derived/assumed) and plan.constraints,
                                           which are EVALUATED here before any CAD runs
  * Create a feature-based plan         -> ordered features with depends_on, validated as a DAG
  * Identify ambiguity, ask when needed -> plan.ambiguities; a blocking one stops the graph with
                                           status "needs_clarification" (graph.run asks the user)

Re-entered after a reviewer failure (error_kind "geometry" or "visual"): the failure report is
shown to the model so the PLAN itself is corrected.
"""
import ast
import json
import math

from .. import common
from ..prompts import DESIGN_SYSTEM
from ..schemas import Plan
from ..state import MAX_PLAN_SELF_REPAIRS, State

_FUNCS = {"abs": abs, "min": min, "max": max, "sqrt": math.sqrt}
_ALLOWED = (ast.Expression, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Compare, ast.Name, ast.Constant,
            ast.Load, ast.Call, ast.And, ast.Or, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow,
            ast.Mod, ast.FloorDiv, ast.USub, ast.UAdd, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
            ast.Eq, ast.NotEq)


# ----------------------------------------------------------------------------- validation
def eval_constraint(expression: str, values: dict) -> bool:
    """Evaluate a constraint with a whitelist of syntax: arithmetic, comparisons, abs/min/max/sqrt."""
    tree = ast.parse(expression, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED):
            raise ValueError(f"{type(node).__name__} is not allowed")
        if isinstance(node, ast.Name) and node.id not in values and node.id not in _FUNCS:
            raise ValueError(f"unknown name '{node.id}'")
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id in _FUNCS):
            raise ValueError("only abs, min, max and sqrt may be called")
    return bool(eval(compile(tree, "<constraint>", "eval"), {"__builtins__": {}}, {**_FUNCS, **values}))


def derive_expected_bbox(plan: dict) -> list:
    """Derive the bounding box for recognized simple geometry."""

    values = {
        p["name"]: p["value"]
        for p in plan["parameters"]
    }

    # Rectangular block or plate.
    height_key = (
        "height" if "height" in values
        else "thickness" if "thickness" in values
        else None
    )

    if all(name in values for name in ("length", "width")) and height_key:
        return [
            values["length"],
            values["width"],
            values[height_key],
        ]

    return plan.get("expected_bbox_mm", [])

def derive_expected_volume(plan: dict) -> float | None:
    """Calculate volume for a simple rectangular base solid."""

    values = {
        p["name"]: p["value"]
        for p in plan["parameters"]
    }

    if all(name in values for name in ("length", "width", "height")):
        has_only_base = (
            len(plan["features"]) == 1
            and plan["features"][0]["kind"] == "base_solid"
        )

        if has_only_base:
            return (
                values["length"]
                * values["width"]
                * values["height"]
            )

    return None

def validate_plan(plan: dict) -> list:
    """Deterministic plan checks. Returns readable issues (empty list = valid)."""
    issues = []
    names = [p["name"] for p in plan["parameters"]]
    values = {p["name"]: p["value"] for p in plan["parameters"]}
    if len(set(names)) != len(names):
        issues.append(f"duplicate parameter names: {sorted({n for n in names if names.count(n) > 1})}")

    ids = [f["id"] for f in plan["features"]]
    if not ids:
        issues.append("the plan has no features")
    if len(set(ids)) != len(ids):
        issues.append("duplicate feature ids")
    seen = set()
    for f in plan["features"]:
        unknown_deps = [d for d in f["depends_on"] if d not in seen]
        if unknown_deps:
            issues.append(f"feature {f['id']} depends on {unknown_deps}, which are not EARLIER features")
        unknown_params = [p for p in f["parameters"] if p not in values]
        if unknown_params:
            issues.append(f"feature {f['id']} uses unknown parameters {unknown_params}")
        seen.add(f["id"])

        # Required parameters for recognized feature types.
    required_feature_params = {
        "base_solid": {"length", "width", "height"},
        "fillet": {"fillet_radius"},
        "chamfer": {"chamfer_distance"},
        "hole": {"hole_diameter"},
        "hole_pattern": {"hole_diameter", "hole_count"},
    }

    for feature in plan["features"]:
        required = required_feature_params.get(feature["kind"], set())

        missing = required - set(feature["parameters"])

        if missing:
            issues.append(
                f"feature {feature['id']} ({feature['kind']}) "
                f"is missing required parameters: {sorted(missing)}"
            )
        if feature["count"] < 1 or feature["count"] > 10000:
            issues.append(
                f"feature {feature['id']} has invalid count: {feature['count']}"
            )

            summary = plan["requirements_summary"].lower()

            if "rectangular block" in summary:
                if len(plan["features"]) != 1:
                    issues.append(
                        "A simple rectangular block must have exactly one feature. "
                        "Do not add unrequested fillets, chamfers, or other features."
                    )

                elif plan["features"][0]["kind"] != "base_solid":
                    issues.append(
                        "A simple rectangular block must use one base_solid feature."
                    )

                else:
                    feature = plan["features"][0]
                    required = {"length", "width", "height"}
                    missing = required - set(feature["parameters"])

                    if missing:
                        issues.append(
                            f"Rectangular block feature is missing parameters: "
                            f"{sorted(missing)}"
                        )

                    if feature["count"] != 1:
                        issues.append(
                            "A simple rectangular block must have count = 1."
                        )

    for c in plan["constraints"]:
        try:
            if not eval_constraint(c["expression"], values):
                shown = {k: v for k, v in values.items() if k in c["expression"]}
                issues.append(f"constraint violated: {c['expression']}  ({c['description']}) with {shown}")
        except (ValueError, SyntaxError, ZeroDivisionError, TypeError) as exc:
            issues.append(f"constraint cannot be evaluated: {c['expression']} -> {exc}")

    bbox = plan["expected_bbox_mm"]

    if len(bbox) != 3:
        issues.append(
            f"expected_bbox_mm must contain exactly 3 dimensions, got {bbox}"
        )
    elif any(v <= 0 for v in bbox):
        issues.append(
            f"expected_bbox_mm must be positive, got {bbox}"
    )


# ----------------------------------------------------------------------------- node
def design_expert(state: State) -> dict:
    human = f"Request:\n{state['prompt']}"
    clar = state.get("clarifications") or []
    if clar:
        human += "\n\nAnswers to your earlier questions:\n" + "\n".join(
            f"- Q: {c['question']}\n  A: {c['answer']}" for c in clar)

    plan_retries = state.get("plan_retries", 0)
    kind = state.get("error_kind")
    if kind in ("geometry", "visual"):                       # re-entry after a failed review
        plan_retries += 1
        source = ("the code built from it ran, but numeric verification failed" if kind == "geometry"
                  else "the part was measured correctly, but the visual feature review rejected it")
        human += (f"\n\nYour previous plan:\n{json.dumps(state['plan'], indent=1)}\n\n"
                  f"Result: {source}:\n{state['error']}\n"
                  "Revise the plan so every check can pass (dimensions, features, orientation, expected_bbox_mm).")

    can_ask = bool(state.get("can_ask"))
    human += ("\n\nYou MAY ask the user: mark an ambiguity blocking=true only if a wrong guess would make "
              "the part useless." if can_ask else
              "\n\nYou CANNOT ask the user: make sensible assumptions and set blocking=false on every ambiguity.")

    structured = common.get_llm().with_structured_output(Plan)
    issues, plan = [], None
    for _ in range(MAX_PLAN_SELF_REPAIRS + 1):               # draft -> validate -> re-draft (no CAD involved)
        prompt = human if not issues else (
            human + "\n\nYour draft plan was rejected by validation:\n- " + "\n- ".join(issues)
            + "\nFix every issue and return the complete plan again.")
        plan = structured.invoke([("system", DESIGN_SYSTEM), ("human", prompt)])
        plan = plan.model_dump() if hasattr(plan, "model_dump") else plan
        derived_bbox = derive_expected_bbox(plan)

        if derived_bbox:
            plan["expected_bbox_mm"] = derived_bbox
                
        issues = validate_plan(plan)
        if not issues:
            break

        derived_volume = derive_expected_volume(plan)
        if derived_volume is not None:
            plan["expected_volume_mm3"] = derived_volume

    base = {"plan": plan, "plan_retries": plan_retries, "code_retries": 0,
        "error_kind": "", "error": "", "status": "planned"}

    if issues:                                               # could not produce a valid plan
        msg = "plan failed validation: " + "; ".join(issues)
        return {**base, "status": "needs_human_review", "error": msg,
                "history": common.log(state, f"[design_expert] {msg}")}

    blocking = [a for a in plan["ambiguities"] if a["blocking"]] if can_ask else []
    if blocking:                                             # stop and ask the user
        return {**base, "status": "needs_clarification", "questions": blocking,
                "history": common.log(state, f"[design_expert] needs clarification: "
                                             f"{[a['question'] for a in blocking]}")}

    assumed = [p["name"] for p in plan["parameters"] if p["source"] == "assumed"]
    return {**base, "history": common.log(
        state, f"[design_expert] plan #{plan_retries + 1}: {plan['part_name']}, "
               f"{len(plan['features'])} features, {len(plan['constraints'])} constraints, "
               f"expected bbox {plan['expected_bbox_mm']}" + (f", assumed: {assumed}" if assumed else ""))}


