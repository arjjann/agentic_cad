"""Node 2 - script_writer (LLM + deterministic static checks)

  * Interpret the feature plan          -> the plan JSON is the only input
  * Select CAD operations               -> ScriptSpec.operations (one per feature)
  * Determine dependencies and order    -> operations are checked against plan.features[].depends_on
  * Generate CadQuery code              -> ScriptSpec.code
  * Check code structure and parameters -> static_check(): syntax, imports, forbidden names, `result`,
                                           every P["key"] exists in the plan, feature markers match the order

A static failure is reported as error_kind == "execution" (a script problem), so the router
sends it back here using the same retry budget as a runtime crash, before any CAD is run.
"""
import ast
import json
import re

from .. import common
from ..prompts import SCRIPT_SYSTEM
from ..schemas import ScriptSpec
from ..state import State

ALLOWED_IMPORTS = {"cadquery", "math"}
FORBIDDEN_NAMES = {"open", "exec", "eval", "compile", "__import__", "input", "globals", "locals",
                   "os", "sys", "subprocess", "importlib", "shutil", "socket"}
MARKER = re.compile(r"#\s*feature:\s*(\S+)")


def _strip_fences(code: str) -> str:
    m = re.search(r"```(?:python)?\s*\n(.*?)```", code, re.S)
    return (m.group(1) if m else code).strip()


def check_operations(plan: dict, spec: dict) -> list:
    """Operation list vs plan: full coverage, dependency order, markers in the code."""
    issues = []
    plan_ids = [f["id"] for f in plan["features"]]
    op_ids = [o["feature_id"] for o in spec["operations"]]
    missing, extra = set(plan_ids) - set(op_ids), set(op_ids) - set(plan_ids)
    if missing:
        issues.append(f"operations missing for features {sorted(missing)}")
    if extra or len(set(op_ids)) != len(op_ids):
        issues.append(f"operations name unknown or duplicate features {sorted(extra) or op_ids}")

    pos = {fid: i for i, fid in enumerate(op_ids)}
    for f in plan["features"]:
        for dep in f["depends_on"]:
            if dep in pos and f["id"] in pos and pos[dep] >= pos[f["id"]]:
                issues.append(f"operation order wrong: {f['id']} must come after {dep}")

    markers = MARKER.findall(spec["code"])
    if markers != op_ids:
        issues.append(f"`# feature: <id>` markers in the code are {markers} but operations are ordered {op_ids}")
    return issues


def static_check(plan: dict, spec: dict) -> tuple:
    """Returns (issues, warnings). Issues block execution; warnings are only logged."""
    code = spec["code"]
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"syntax error on line {exc.lineno}: {exc.msg}"], []

    issues, warnings = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bad = [a.name for a in node.names if a.name.split(".")[0] not in ALLOWED_IMPORTS]
            if bad:
                issues.append(f"import not allowed: {bad} (only cadquery and math)")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_IMPORTS:
                issues.append(f"import not allowed: from {node.module} (only cadquery and math)")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            issues.append(f"forbidden name used: {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            issues.append(f"dunder attribute access is not allowed: {node.attr}")

    assigns_result = any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "result"
                                                           for t in n.targets) for n in tree.body)
    if not assigns_result:
        issues.append("no module-level assignment to `result`")

    known = {p["name"] for p in plan["parameters"]}
    used = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "P"
                and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)):
            used.add(node.slice.value)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
              and isinstance(node.func.value, ast.Name) and node.func.value.id == "P"
              and node.args and isinstance(node.args[0], ast.Constant)):
            used.add(node.args[0].value)
    if used - known:
        issues.append(f"code uses parameters that are not in the plan: {sorted(used - known)}; "
                      f"available: {sorted(known)}")
    if known - used:
        warnings.append(f"plan parameters never used by the code: {sorted(known - used)}")

    issues += check_operations(plan, spec)
    return issues, warnings


# ----------------------------------------------------------------------------- node
def script_writer(state: State) -> dict:
    plan = state["plan"]
    human = (f"Feature plan (JSON):\n{json.dumps(plan, indent=1)}\n\n"
             f"Parameter keys available in P: {[p['name'] for p in plan['parameters']]}")
    code_retries = state.get("code_retries", 0)

    if state.get("error_kind") == "execution":               # re-entry: static check or runtime failure
        code_retries += 1
        human += (f"\n\nYour previous code:\n```python\n{state['code']}\n```\n"
                  f"It was rejected:\n{state['error']}\n"
                  "Fix the script. Do not change the plan.")

    spec = common.get_llm().with_structured_output(ScriptSpec).invoke(
        [("system", SCRIPT_SYSTEM), ("human", human)])
    spec = spec.model_dump() if hasattr(spec, "model_dump") else spec
    spec["code"] = _strip_fences(spec["code"])

    issues, warnings = static_check(plan, spec)
    out = {"code": spec["code"], "operations": spec["operations"], "warnings": warnings,
           "code_retries": code_retries, "error_kind": "", "error": ""}
    tag = f"[script_writer] attempt #{code_retries + 1}: {len(spec['operations'])} operations, " \
          f"{len(spec['code'].splitlines())} lines"
    if issues:
        msg = "static check failed: " + "; ".join(issues)
        return {**out, "error_kind": "execution", "error": msg,
                "history": common.log(state, f"{tag} -> REJECTED {msg}")}
    return {**out, "history": common.log(state, tag + (f" (warnings: {warnings})" if warnings else ""))}
