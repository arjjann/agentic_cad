
import json

from agentic_cad.nodes.design_expert import design_expert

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
    "error_kind": "",
    "error": "",
    "history": [],
}

print("\n--- Running design_expert ---\n")

result = design_expert(state)

print("\n--- NODE RESULT ---")
print("Status:", result.get("status"))

print("\n--- GENERATED PLAN ---")
print(json.dumps(result.get("plan"), indent=2))

print("\n--- ERROR ---")
print(result.get("error", "None"))

print("\n--- HISTORY ---")
for item in result.get("history", []):
    print(item)
