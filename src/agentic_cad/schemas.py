# from typing import Literal
# from pydantic import BaseModel, Field

# class HoleSpec(BaseModel):
#     diameter: float= Field(gt=0)
#     positions: list[tuple[float, float]]
#     depth: float | Literal["through"]="through"

# class CADPlan(BaseModel):
#     part_name: str

#     operation: Literal[
#         "box",
#         "plate",
#         "bracket",
#         "shaft",
#         "custom"
#     ]

#     units: Literal["mm"]="mm"
#     dimensions: dict[str, float]
#     features: list[str]=[]
#     holes: list[HoleSpec]=[]
#     fillets: list[float]=[]
#     chamfers: list[float]=[]
#     expected_volume: float | None=None
#     design_notes: list[str]=[]
    
###############--------------------------------------------------------------------------------###############
"""Pydantic schemas: what each node produces."""
from typing import Literal, Optional

from pydantic import BaseModel, Field


#design_expert
class Param(BaseModel):
    name: str = Field(description="snake_case name, e.g. outer_dia")
    value: float
    unit: Literal["mm", "deg", "count"] = "mm"
    source: Literal["user", "derived", "assumed"] = Field(
        description="user = stated in the request; derived = computed from other values; assumed = you chose it")
    note: str = ""


class Constraint(BaseModel):
    expression: str = Field(description=(
        "Python boolean expression over parameter names, e.g. 'pcd/2 + hole_dia/2 < od/2'. "
        "Allowed: + - * / ** comparisons, and/or, abs, min, max, sqrt."))
    description: str = Field(description="Why the part needs this to hold")


class Feature(BaseModel):
    id: str = Field(description="f1, f2, ... in build order")
    kind: Literal["base_solid", "extrude", "revolve", "hole", "hole_pattern", "pocket", "boss",
                  "fillet", "chamfer", "shell", "boolean_union", "boolean_cut",
                  "boolean_intersect", "other"]
    description: str
    parameters: list[str] = Field(default_factory=list, description="Names of the parameters this feature uses")
    depends_on: list[str] = Field(default_factory=list, description="Ids of EARLIER features it builds on")
    count: int = Field(default=1, description="How many instances (e.g. 4 holes)")


class Ambiguity(BaseModel):
    question: str
    assumption: str = Field(description="What you will assume if the user does not answer")
    blocking: bool = Field(description="True only if a wrong guess would make the part useless")


class Plan(BaseModel):
    """Single source of truth. The code reads these numbers; it never invents its own."""
    part_name: str
    requirements_summary: str = Field(description="The request restated as a short list of requirements")
    datums: str = Field(description="Origin and axes, e.g. 'origin at base centre, Z up, X along length'")
    parameters: list[Param]
    constraints: list[Constraint] = Field(default_factory=list)
    features: list[Feature] = Field(description="The construction plan, in build order")
    expected_bbox_mm: list[float] = Field(min_length=3, max_length=3,
                                          description="[x, y, z] bounding-box size in the datum orientation")
    expected_volume_mm3: Optional[float] = Field(
        default=None, description="Only if exactly computable from simple primitives; otherwise null")
    ambiguities: list[Ambiguity] = Field(default_factory=list)


#script_writer
class Operation(BaseModel):
    feature_id: str
    cad_operation: str = Field(description="CadQuery operation chosen, e.g. 'Workplane.box', 'Workplane.hole'")
    depends_on: list[str] = Field(default_factory=list)


class ScriptSpec(BaseModel):
    operations: list[Operation] = Field(description="One per plan feature, in build order")
    code: str = Field(description="The complete CadQuery script")


# reviewer
class CheckResult(BaseModel):
    name: str
    category: Literal["execution", "topology", "dimensions", "volume", "export", "features"]
    passed: bool
    expected: Optional[str] = None
    actual: Optional[str] = None
    message: str = ""
    skipped: bool = False


class ReviewReport(BaseModel):
    """Structured feedback: what was checked, what failed, who should fix it."""
    verdict: Literal["pass", "fail"]
    failure_class: Literal["none", "execution", "geometry", "visual"]
    checks: list[CheckResult]
    feedback: str = ""


class ViewIssue(BaseModel):
    view: Literal["iso", "front", "top", "right"]
    problem: str


class VisualReview(BaseModel):
    passes: bool = Field(description="True only if every requested feature is clearly present")
    issues: list[ViewIssue] = Field(default_factory=list)
    summary: str = ""