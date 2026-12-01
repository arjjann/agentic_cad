
"""
Node 2 - script_writer (LLM + deterministic static checks)

Responsibilities:
  1. Interpret the feature plan. The plan JSON is the only design input.
  2. Select CAD operations: one operation per planned feature.
  3. Determine dependencies and operation order.
  4. Generate CadQuery code.
  5. Validate code structure, parameters, and feature markers.

A static failure is reported as error_kind == "execution".
The LangGraph router should send the state back to this node
using the shared code retry budget before any CAD execution.
"""

import ast
import json
import re

from .. import common
from ..prompts import SCRIPT_SYSTEM
from ..schemas import ScriptSpec
from ..state import State


# Security and validation configuration


ALLOWED_IMPORTS = {"cadquery", "math"}

FORBIDDEN_NAMES = {
    "open",
    "exec",
    "eval",
    "compile",
    "__import__",
    "input",
    "globals",
    "locals",
    "os",
    "sys",
    "subprocess",
    "importlib",
    "shutil",
    "socket",
}

# Matches comments such as:
# feature: f1
# feature: f2
MARKER = re.compile(
    r"^\s*#\s*feature:\s*(\S+)\s*$",
    re.MULTILINE,
)



# Code utilities

def _strip_fences(code: str) -> str:
    """Remove Markdown code fences if the LLM returns them."""

    match = re.search(
        r"```(?:python)?\s*\n(.*?)```",
        code,
        re.DOTALL,
    )

    return (match.group(1) if match else code).strip()


def _get_feature_ids(plan: dict) -> list:
    """Return feature IDs in the exact order defined by the plan."""

    return [
        feature["id"]
        for feature in plan["features"]
    ]



# Operation validation


def check_operations(plan: dict, spec: dict) -> list:
    """
    Validate:
      - Every planned feature has exactly one operation.
      - No unknown or duplicate operations exist.
      - Dependencies are respected.
      - Feature markers match operation order.
    """

    issues = []

    plan_ids = _get_feature_ids(plan)

    operations = spec.get("operations", [])

    op_ids = [
        operation["feature_id"]
        for operation in operations
    ]

    # Check missing operations.
    missing = set(plan_ids) - set(op_ids)

    if missing:
        issues.append(
            f"operations missing for features {sorted(missing)}"
        )

    # Check unknown and duplicate operations.
    extra = set(op_ids) - set(plan_ids)

    if extra:
        issues.append(
            f"operations reference unknown features {sorted(extra)}"
        )

    if len(op_ids) != len(set(op_ids)):
        issues.append(
            f"duplicate feature operations found: {op_ids}"
        )

    # Check dependency order.
    positions = {
        feature_id: index
        for index, feature_id in enumerate(op_ids)
    }

    for feature in plan["features"]:

        feature_id = feature["id"]

        for dependency in feature.get("depends_on", []):

            if dependency in positions and feature_id in positions:

                if positions[dependency] >= positions[feature_id]:

                    issues.append(
                        f"operation order wrong: {feature_id} "
                        f"must come after {dependency}"
                    )

    # Check feature markers in generated code.
    markers = MARKER.findall(spec.get("code", ""))

    if markers != op_ids:

        issues.append(
            "`# feature: <id>` markers in the code are "
            f"{markers} but operations are ordered {op_ids}"
        )

    return issues



# Static code validation


def static_check(plan: dict, spec: dict) -> tuple:
    """
    Returns:
        issues: Blocking validation errors.
        warnings: Non-blocking observations.

    The CAD executor should only run if issues is empty.
    """

    code = spec["code"]

    # 1. Python syntax validation.
    try:
        tree = ast.parse(code)

    except SyntaxError as exc:

        return [
            f"syntax error on line {exc.lineno}: {exc.msg}"
        ], []

    issues = []
    warnings = []

    # 2. Import and restricted-name validation.
    for node in ast.walk(tree):

        if isinstance(node, ast.Import):

            bad_imports = [
                alias.name
                for alias in node.names
                if alias.name.split(".")[0] not in ALLOWED_IMPORTS
            ]

            if bad_imports:

                issues.append(
                    f"import not allowed: {bad_imports} "
                    "(only cadquery and math)"
                )

        elif isinstance(node, ast.ImportFrom):

            module = (node.module or "").split(".")[0]

            if module not in ALLOWED_IMPORTS:

                issues.append(
                    f"import not allowed: from {node.module} "
                    "(only cadquery and math)"
                )

        elif isinstance(node, ast.Name):

            if node.id in FORBIDDEN_NAMES:

                issues.append(
                    f"forbidden name used: {node.id}"
                )

        elif isinstance(node, ast.Attribute):

            if node.attr.startswith("__"):

                issues.append(
                    f"dunder attribute access is not allowed: "
                    f"{node.attr}"
                )

    # 3. Ensure result is assigned at module level.
    assigns_result = any(
        isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name)
            and target.id == "result"
            for target in node.targets
        )
        for node in tree.body
    )

    if not assigns_result:

        issues.append(
            "no module-level assignment to `result`"
        )

    # 4. Validate parameter references.
    known_parameters = {
        parameter["name"]
        for parameter in plan["parameters"]
    }

    used_parameters = set()

    for node in ast.walk(tree):

        # P["length"]
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "P"
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):

            used_parameters.add(node.slice.value)

        # P.get("length")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "P"
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):

            used_parameters.add(node.args[0].value)

    unknown_parameters = used_parameters - known_parameters

    if unknown_parameters:

        issues.append(
            "code uses parameters that are not in the plan: "
            f"{sorted(unknown_parameters)}; "
            f"available: {sorted(known_parameters)}"
        )

    unused_parameters = known_parameters - used_parameters

    if unused_parameters:

        warnings.append(
            "plan parameters never used by the code: "
            f"{sorted(unused_parameters)}"
        )

    # 5. Validate feature operations and markers.
    issues.extend(
        check_operations(plan, spec)
    )

    return issues, warnings



# Script writer node

def script_writer(state: State) -> dict:
    """
    Generate and validate CadQuery code.

    On re-entry after an execution error:
      - Increment the retry counter.
      - Include the previous code and error in the repair prompt.
      - Ask the LLM to correct the code without changing the plan.

    The node itself does not call itself recursively.
    LangGraph controls the retry loop.
    """

    plan = state["plan"]

    code_retries = state.get("code_retries", 0)

  
    # Construct the prompt
   

    human = (
        "Feature plan (JSON):\n"
        f"{json.dumps(plan, indent=1)}\n\n"
        "Parameter keys available in P:\n"
        f"{[parameter['name'] for parameter in plan['parameters']]}\n\n"
        "Generate one CadQuery operation for every planned feature.\n"
        "Return both ScriptSpec.operations and ScriptSpec.code.\n"
        "Do not redefine P; it is supplied by the executor."
    )

   
    # Re-entry after a previous failure
  
    if state.get("error_kind") == "execution":

        code_retries += 1

        human += (
            "\n\nYour previous code was rejected.\n\n"
            "Previous code:\n"
            f"```python\n{state.get('code', '')}\n```\n\n"
            "Validation/runtime error:\n"
            f"{state.get('error', '')}\n\n"
            "Repair the code and return a complete corrected ScriptSpec.\n"
            "Do not change the feature plan or invent new features.\n"
            "Make sure every feature marker is present and correctly ordered."
        )

    # LLM generation
    try:

        spec = (
            common.get_llm()
            .with_structured_output(ScriptSpec)
            .invoke([
                ("system", SCRIPT_SYSTEM),
                ("human", human),
            ])
        )

        spec = (
            spec.model_dump()
            if hasattr(spec, "model_dump")
            else spec
        )

        spec["code"] = _strip_fences(spec["code"])

    except Exception as exc:

        message = (
            f"script generation failed: "
            f"{type(exc).__name__}: {exc}"
        )

        return {
            "code_retries": code_retries,
            "error_kind": "execution",
            "error": message,
            "history": common.log(
                state,
                f"[script_writer] generation failed: {message}",
            ),
        }

    # Static validation
  
    issues, warnings = static_check(plan, spec)


    # Prepare output 

    out = {
        "code": spec["code"],
        "operations": spec["operations"],
        "warnings": warnings,
        "code_retries": code_retries,
        "error_kind": "",
        "error": "",
    }

    attempt_number = code_retries + 1

    tag = (
        f"[script_writer] attempt #{attempt_number}: "
        f"{len(spec['operations'])} operations, "
        f"{len(spec['code'].splitlines())} lines"
    )

   
    # Rejected script
   
    if issues:

        message = (
            "static check failed: "
            + "; ".join(issues)
        )

        return {
            **out,
            "error_kind": "execution",
            "error": message,
            "history": common.log(
                state,
                f"{tag} -> REJECTED {message}",
            ),
        }

   
    # Accepted script
   

    return {
        **out,
        "history": common.log(
            state,
            tag + (
                f" (warnings: {warnings})"
                if warnings
                else ""
            ),
        ),
    }
