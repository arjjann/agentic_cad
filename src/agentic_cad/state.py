
# from typing import TypedDict, NotRequired, Any


# class CADState(TypedDict):
#     # Original user request
#     prompt: str

#     # Structured design plan
#     plan: NotRequired[dict[str, Any]]

#     # Generated CadQuery Python script
#     code: NotRequired[str]

#     # Execution status and result
#     execution_result: NotRequired[dict[str, Any]]

#     # Geometry review
#     review_result: NotRequired[dict[str, Any]]

#     # Error history
#     error_log: NotRequired[list[str]]

#     # Retry counters
#     script_retries: int
#     design_retries: int

#     # Final status
#     status: str


"""Config and the shared graph state."""
import os
from typing import Optional, TypedDict

from dotenv import load_dotenv

load_dotenv()

#config

MODEL = os.environ.get("CAD_AGENT_MODEL", "qwen2.5:7b")
PROMPT_VERSION = "v3"                 # bump when prompts.py changes, so runs stay comparable
USE_VLM = os.environ.get("CAD_USE_VLM", "1") == "1"

ALLOWED_FORMATS = ("step", "stl")
EXPORT_FORMATS = ("step", "stl")  # formats the executor writes (STEP is required by the reviewer)

MAX_CODE_RETRIES = 2                  # script problems          -> script_writer (per plan)
MAX_PLAN_RETRIES = 2                  # geometry/visual failures -> design_expert
MAX_PLAN_SELF_REPAIRS = 2             # design_expert re-drafts a plan that fails its own validation
MAX_CLARIFY_ROUNDS = 2                # rounds of questions to the user
MAX_RUNS = 6                          # hard cap on executor runs

TOL_MM = 0.1                          # bounding-box tolerance: absolute...
TOL_REL = 0.002                       # ...or relative, whichever is larger
VOLUME_TOL_REL = 0.03                 # used only when the plan gives an expected volume

TIMEOUT_S = 60                        # per CadQuery script
MEMORY_LIMIT_MB = 2048                # Maximum memory for a CadQuery execution subprocess
STEP_ROUNDTRIP = True
VIEW_SIZE_PX = 512                    # size of each review render


# ----------------------------------------------------------------------------- state
class State(TypedDict, total=False):
    prompt: str
    run_dir: str
    use_vlm: bool
    can_ask: bool               # may design_expert ask the user questions?
    clarifications: list        # [{"question", "answer"}]
    questions: list             # open questions when status == "needs_clarification"
    plan: dict                  # design_expert output
    code: str                   # script_writer output
    operations: list            # CAD operations chosen by script_writer, in build order
    warnings: list              # non-fatal static-check notes
    result: dict                # executor output: ok / metadata / exports / error info
    exports: dict               # {"step": path, "stl": path}
    report: dict                # reviewer output (structured)
    views: dict                 # view name -> PNG path
    error_kind: str             # "" | "execution" | "geometry" | "visual"
    error: str                  # the report the next node reads
    code_retries: int
    plan_retries: int
    runs: int
    status: str                 # "" | "success" | "needs_clarification" | "needs_human_review"
    history: list
    export_formats: list

