"""Node 3 - executor (NO LLM, NO judgement)

  * Execute CAD operations               -> runs the script in a subprocess with a timeout
  * Create and modify geometry           -> whatever the script builds
  * Perform Boolean operations           -> run by the OCC kernel (.cut/.union/.intersect/.hole...);
                                            the harness counts them and checks the final shape
  * Generate STEP and other formats      -> EXPORT_FORMATS in state.py (STEP + STL by default)
  * Return geometry + execution metadata -> bbox, volume, area, centre of mass, topology counts,
                                            face types, boolean-op counts, timing, CadQuery version

The executor never decides pass/fail. It reports facts; the reviewer judges them. On a crash it
also maps the failing line back to the plan feature via the `# feature: <id>` markers.

`run_cadquery` is the body of a future `execute_cadquery` MCP tool.

SAFETY: a subprocess + timeout is NOT a security sandbox. It runs LLM-written code with your
user's permissions. For anything beyond local experiments, run it inside a container.
"""
import json
import re
import subprocess
import sys

from .. import common
from ..state import EXPORT_FORMATS, TIMEOUT_S, State

MARK = "@@RESULT@@"

# Runs INSIDE the subprocess. stdin: {"code", "params", "base_path", "formats"}
HARNESS = r'''
import ast, collections, contextlib, io, json, sys, time, traceback

BOOLEAN_NAMES = {"cut", "union", "intersect", "cutBlind", "cutThruAll", "hole", "cboreHole", "cskHole"}

def count_booleans(code):
    counts = collections.Counter()
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Attribute) and node.attr in BOOLEAN_NAMES:
            counts[node.attr] += 1
    return dict(counts)

def main():
    req = json.loads(sys.stdin.read())
    t0 = time.time()
    try:
        import cadquery as cq
        ns = {"cq": cq, "P": req["params"], "__name__": "cad_script"}
        with contextlib.redirect_stdout(io.StringIO()):
            exec(compile(req["code"], "<generated>", "exec"), ns)
        if "result" not in ns:
            raise NameError("the script must assign the final geometry to a variable named `result`")
        res = ns["result"]
        vals = res.vals() if isinstance(res, cq.Workplane) else [res]
        shapes = [v for v in vals if isinstance(v, cq.Shape)]
        if not shapes:
            raise TypeError("`result` holds no CadQuery shape (got " + type(res).__name__ + ")")
        shape = shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes)

        bb, c = shape.BoundingBox(), shape.Center()
        metadata = {
            "bbox_mm": [round(bb.xlen, 4), round(bb.ylen, 4), round(bb.zlen, 4)],
            "volume_mm3": round(shape.Volume(), 3),
            "area_mm2": round(shape.Area(), 3),
            "center_of_mass_mm": [round(c.x, 4), round(c.y, 4), round(c.z, 4)],
            "is_valid": bool(shape.isValid()),
            "n_solids": len(shape.Solids()), "n_shells": len(shape.Shells()),
            "n_faces": len(shape.Faces()), "n_edges": len(shape.Edges()),
            "n_vertices": len(shape.Vertices()),
            "faces_by_type": dict(collections.Counter(f.geomType() for f in shape.Faces())),
            "boolean_ops": count_booleans(req["code"]),
            "cadquery_version": cq.__version__,
        }
        exports, export_errors = {}, {}
        for fmt in req["formats"]:
            path = req["base_path"] + "." + fmt
            try:
                cq.exporters.export(shape, path)
                exports[fmt] = path
            except Exception as exc:
                export_errors[fmt] = type(exc).__name__ + ": " + str(exc)
        out = {"ok": True, "metadata": metadata, "exports": exports, "export_errors": export_errors}
    except Exception as exc:
        line = None
        for frame in traceback.extract_tb(exc.__traceback__):
            if frame.filename == "<generated>":
                line = frame.lineno
        src = req["code"].splitlines()
        where = ("  (generated code line " + str(line) + ": " + src[line - 1].strip() + ")") if line and line <= len(src) else ""
        out = {"ok": False, "error_type": type(exc).__name__, "error_line": line,
               "message": (type(exc).__name__ + ": " + str(exc))[:600] + where}
    out["exec_seconds"] = round(time.time() - t0, 3)
    sys.stdout.write("\n@@RESULT@@" + json.dumps(out) + "\n")

main()
'''


def run_cadquery(code: str, params: dict, base_path: str, formats=EXPORT_FORMATS,
                 timeout: int = TIMEOUT_S) -> dict:
    """Execute a script in a subprocess; return metadata, export paths or error info."""
    request = json.dumps({"code": code, "params": params, "base_path": base_path, "formats": list(formats)})
    try:
        proc = subprocess.run([sys.executable, "-c", HARNESS], input=request,
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error_type": "Timeout", "error_line": None,
                "message": f"script ran longer than {timeout}s (infinite loop or very heavy geometry)"}
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(MARK):
            return json.loads(line[len(MARK):])
    return {"ok": False, "error_type": "HarnessCrash", "error_line": None,
            "message": "\n".join((proc.stderr or proc.stdout).splitlines()[-10:])}


def feature_at_line(code: str, lineno) -> str:
    """Last `# feature: <id>` marker at or above the given line = the feature that failed."""
    if not lineno:
        return ""
    found = ""
    for i, text in enumerate(code.splitlines(), start=1):
        if i > lineno:
            break
        m = re.search(r"#\s*feature:\s*(\S+)", text)
        if m:
            found = m.group(1)
    return found


# ----------------------------------------------------------------------------- node
def executor(state: State) -> dict:
    plan = state["plan"]
    params = {p["name"]: p["value"] for p in plan["parameters"]}
    runs = state.get("runs", 0) + 1
    result = run_cadquery(
    state["code"],
    params,
    f"{state['run_dir']}/part",
    formats=state.get("export_formats", EXPORT_FORMATS),
)

    if not result["ok"]:
        result["error_feature"] = feature_at_line(state["code"], result.get("error_line"))
        where = f" in feature {result['error_feature']}" if result["error_feature"] else ""
        return {"result": result, "runs": runs, "exports": {}, "step_path": None,
                "history": common.log(state, f"[executor] run {runs}: {result['error_type']}{where}")}

    exports = result["exports"]
    m = result["metadata"]
    return {"result": result, "runs": runs, "exports": exports, "step_path": exports.get("step"),
            "history": common.log(
                state, f"[executor] run {runs}: built in {result['exec_seconds']}s  bbox={m['bbox_mm']} "
                       f"volume={m['volume_mm3']} faces={m['faces_by_type']} booleans={m['boolean_ops']} "
                       f"exports={sorted(exports)}")}