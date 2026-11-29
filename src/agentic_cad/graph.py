"""LangGraph wiring for the agentic CAD loop.

  START -> design_expert -> script_writer -> executor -> reviewer -> END
              |   ^              |  ^                       |
              |   |              +--+ static check fails    |
              |   +--- geometry or visual failure ----------+
              |                  ^--- execution error ------+
              +--> END when it needs a clarification from the user (run() asks, then re-runs)

Retry budget: 2 code retries per plan, 2 re-plans, 6 executor runs in total.
Any limit hit -> END with status "needs_human_review".

Usage:
    export ANTHROPIC_API_KEY=...
    python -m agentic_cad.graph "flange, 60 mm OD, 8 mm thick, 4x 6.6 mm holes on a 45 mm PCD"
    CAD_USE_VLM=0 python -m agentic_cad.graph "..."       # skip the visual feature review
"""
import json
import sys
import time
from pathlib import Path
from typing import Callable, Optional

from langgraph.graph import END, START, StateGraph

from .nodes import design_expert, executor, reviewer, script_writer
from .state import (MAX_CLARIFY_ROUNDS, MAX_CODE_RETRIES, MAX_PLAN_RETRIES, MAX_RUNS,
                    PROMPT_VERSION, USE_VLM, EXPORT_FORMATS, State)


# ----------------------------------------------------------------------------- routers (plain code)
def after_design(state: State) -> str:
    if state.get("status") in ("needs_clarification", "needs_human_review"):
        return "end"
    return "script_writer"


def after_script(state: State) -> str:
    if state.get("error_kind") == "execution":                  # static check failed, nothing was run
        return "script_writer" if state.get("code_retries", 0) < MAX_CODE_RETRIES else "end"
    return "executor"


def after_review(state: State) -> str:
    if state.get("status") == "success" or state.get("runs", 0) >= MAX_RUNS:
        return "end"
    kind = state.get("error_kind")
    if kind == "execution":
        return "script_writer" if state.get("code_retries", 0) < MAX_CODE_RETRIES else "end"
    if kind in ("geometry", "visual"):
        return "design_expert" if state.get("plan_retries", 0) < MAX_PLAN_RETRIES else "end"
    return "end"


def build_graph():
    g = StateGraph(State)
    g.add_node("design_expert", design_expert)
    g.add_node("script_writer", script_writer)
    g.add_node("executor", executor)
    g.add_node("reviewer", reviewer)

    g.add_edge(START, "design_expert")
    g.add_conditional_edges("design_expert", after_design,
                            {"script_writer": "script_writer", "end": END})
    g.add_conditional_edges("script_writer", after_script,
                            {"script_writer": "script_writer", "executor": "executor", "end": END})
    g.add_edge("executor", "reviewer")                          # the executor never judges; the reviewer does
    g.add_conditional_edges("reviewer", after_review,
                            {"script_writer": "script_writer", "design_expert": "design_expert", "end": END})
    return g.compile()


# ----------------------------------------------------------------------------- run
def run(prompt: str, out_root: str = "runs", use_vlm: bool = USE_VLM,
        ask: Optional[Callable[[str, str], str]] = None,export_formats=EXPORT_FORMATS,) -> State:
    """Run the full loop. `ask(question, assumption) -> answer` lets design_expert query the user;
    without it, ambiguities are resolved by stated assumptions."""
    run_dir = Path(out_root) / time.strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    app = build_graph()

    clarifications: list = []
    for round_no in range(MAX_CLARIFY_ROUNDS + 1):
        final = app.invoke({
            "prompt": prompt, 
            "run_dir": str(run_dir), 
            "use_vlm": use_vlm,
            "export_formats": list(export_formats),
            "can_ask": ask is not None and round_no < MAX_CLARIFY_ROUNDS,
            "clarifications": clarifications, 
            "history": [],
            "runs": 0, 
            "code_retries": 0, 
            "plan_retries": 0, 
            "status": ""})
        if final.get("status") != "needs_clarification":
            break
        for q in final["questions"]:
            answer = ask(q["question"], q["assumption"]).strip() or f"Use your assumption: {q['assumption']}"
            clarifications.append({"question": q["question"], "answer": answer})

    if final.get("status") != "success":
        final["status"] = "needs_human_review"                  # hard stop: a person looks at it

    (run_dir / "final.py").write_text(final.get("code", ""))
    (run_dir / "run.json").write_text(json.dumps({"prompt_version": PROMPT_VERSION, **final},
                                                 indent=2, default=str))
    print(f"\nRESULT: {final['status']}  |  runs={final.get('runs')}  re-plans={final.get('plan_retries')}"
          f"  |  outputs: {run_dir}")
    return final


def _ask_on_terminal(question: str, assumption: str) -> str:
    return input(f"\n? {question}\n  [Enter = assume: {assumption}] > ")


if __name__ == "__main__":
    text = " ".join(sys.argv[1:]) or "a 60 x 40 x 10 mm plate with two 6 mm through holes 20 mm either side of centre"
    run(text, ask=_ask_on_terminal if sys.stdin.isatty() else None)