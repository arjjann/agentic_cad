"""CAD engine: everything that touches geometry, independent of LangGraph and of any LLM.

  operations  tested CadQuery helper library + the catalog script_writer selects from
  harness     the subprocess script that executes generated code (restricted namespace)
  runner      run_cadquery(): starts the harness, returns plain dicts (future MCP tool body)
  validator   deterministic checks: topology, exports, dimensions, volume
  renderer    headless multi-view renders for the visual review
"""
from .operations import CATALOG, OperationError, catalog_text, is_known_operation
from .renderer import render_contact_sheet, render_views
from .runner import feature_at_line, run_cadquery
from .validator import check_result, classify, feedback_text, run_checks, step_roundtrip

__all__ = ["CATALOG", "OperationError", "catalog_text", "is_known_operation", "render_views",
           "render_contact_sheet", "run_cadquery", "feature_at_line", "check_result", "classify",
           "feedback_text", "run_checks", "step_roundtrip"]