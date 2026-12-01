
import json

from agentic_cad.nodes.design_expert import design_expert
from agentic_cad.nodes.script_writer import script_writer

state = {
    "prompt": (
        "Create a solid rectangular block measuring "
        "20 mm x 30 mm x 10 mm. "
        "The origin must be at the base center, "
        "with the Z-axis pointing upward."
    ),
    "can_ask": False,
    "clarifications": [],
    "plan_retries": 0,
    "code_retries": 0,
    "error_kind": "",
    "error": "",
    "history": [],
}

print("\n--- Running design_expert ---")
design_result = design_expert(state)

state.update(design_result)

if state.get("status") != "planned":
    raise RuntimeError(
        f"design_expert failed: {state.get('error')}"
    )

print("\n--- GENERATED PLAN ---")
print(json.dumps(state["plan"], indent=2))

print("\n--- Running script_writer ---")
script_result = script_writer(state)

state.update(script_result)

print("\n--- SCRIPT WRITER RESULT ---")
print("Error kind:", state.get("error_kind"))
print("Error:", state.get("error"))

print("\n--- OPERATIONS ---")
print(json.dumps(state.get("operations"), indent=2))

print("\n--- GENERATED CADQUERY CODE ---")
print(state.get("code"))

print("\n--- WARNINGS ---")
print(json.dumps(state.get("warnings"), indent=2))

print("\n--- HISTORY ---")
for item in state.get("history", []):
    print(item)

# Assertions
assert state.get("error_kind") == "", state.get("error")
assert state.get("code"), "No code generated"

code = state["code"]

assert 'P["length"]' in code or "P['length']" in code
assert 'P["width"]' in code or "P['width']" in code
assert 'P["height"]' in code or "P['height']" in code

assert "P =" not in code
assert "# feature: f1" in code

assert "chamfer(" not in code
assert "fillet(" not in code

print("\nAll script_writer assertions passed.")
