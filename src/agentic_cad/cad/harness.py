"""Sandbox harness: executes one generated CadQuery script inside a subprocess.

Run by runner.py as `python harness.py`. Standalone on purpose: no package imports, so it
works from any working directory.

stdin  (JSON): {"code", "params", "base_path", "formats", "memory_mb", "cpu_seconds"}
stdout (last line): @@RESULT@@{json}

Defence in depth for LLM-written code (this is NOT a security boundary; use a container for that):
  * restricted builtins: no open/exec/eval/getattr/type/globals, and `import` only allows cadquery and math
  * pre-loaded names only: cq, math, ops (operations.py, loaded by path), P (the plan's parameters)
  * CPU-time and address-space limits where the OS supports them (POSIX)
  * stdout of the script is swallowed so it cannot corrupt the result line
"""
import ast
import builtins
import collections
import contextlib
import importlib.util
import io
import json
import math
import pathlib
import sys
import time
import traceback

MARK = "@@RESULT@@"
ALLOWED_IMPORTS = {"cadquery", "math"}
BOOLEAN_NAMES = {"cut", "union", "intersect", "cutBlind", "cutThruAll", "hole", "cboreHole", "cskHole"}
SAFE_BUILTINS = [
    "abs", "all", "any", "bool", "dict", "divmod", "enumerate", "filter", "float", "int", "isinstance",
    "len", "list", "map", "max", "min", "pow", "print", "range", "repr", "reversed", "round", "set",
    "slice", "sorted", "str", "sum", "tuple", "zip",
    "Exception", "ValueError", "TypeError", "ArithmeticError", "ZeroDivisionError", "KeyError",
    "IndexError", "AttributeError", "NameError", "RuntimeError", "StopIteration", "NotImplementedError",
]


def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name.split(".")[0] not in ALLOWED_IMPORTS:
        raise ImportError(f"import of '{name}' is not allowed (only cadquery and math)")
    return builtins.__import__(name, globals, locals, fromlist, level)


def _safe_builtins() -> dict:
    safe = {n: getattr(builtins, n) for n in SAFE_BUILTINS}
    safe["__import__"] = _guarded_import
    return safe


def _load_ops():
    spec = importlib.util.spec_from_file_location("cad_ops", pathlib.Path(__file__).with_name("operations.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _limit_resources(memory_mb, cpu_seconds):
    """Applied after cadquery is imported, so the limits only constrain the generated script."""
    try:
        import resource
    except ImportError:                                   # e.g. Windows
        return
    try:
        if cpu_seconds:
            resource.setrlimit(resource.RLIMIT_CPU, (int(cpu_seconds) + 2, int(cpu_seconds) + 5))
        if memory_mb:
            with open("/proc/self/statm") as f:           # current virtual size; Linux only
                current = int(f.read().split()[0]) * resource.getpagesize()
            limit = current + int(memory_mb) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (OSError, ValueError):
        pass


def _count_booleans(code: str) -> dict:
    counts = collections.Counter()
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Attribute) and node.attr in BOOLEAN_NAMES:
            counts[node.attr] += 1
    return dict(counts)


def _metadata(cq, shape, code) -> dict:
    bb, c = shape.BoundingBox(), shape.Center()
    return {
        "bbox_mm": [round(bb.xlen, 4), round(bb.ylen, 4), round(bb.zlen, 4)],
        "volume_mm3": round(shape.Volume(), 3),
        "area_mm2": round(shape.Area(), 3),
        "center_of_mass_mm": [round(c.x, 4), round(c.y, 4), round(c.z, 4)],
        "is_valid": bool(shape.isValid()),
        "n_solids": len(shape.Solids()), "n_shells": len(shape.Shells()),
        "n_faces": len(shape.Faces()), "n_edges": len(shape.Edges()), "n_vertices": len(shape.Vertices()),
        "faces_by_type": dict(collections.Counter(f.geomType() for f in shape.Faces())),
        "boolean_ops": _count_booleans(code),
        "cadquery_version": cq.__version__,
    }


def main():
    req = json.loads(sys.stdin.read())
    t0 = time.time()
    try:
        import cadquery as cq
        ops = _load_ops()
        _limit_resources(req.get("memory_mb"), req.get("cpu_seconds"))

        ns = {"__builtins__": _safe_builtins(), "__name__": "cad_script",
              "cq": cq, "math": math, "ops": ops, "P": req["params"]}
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

        # Measure BEFORE exporting: STL export attaches a triangulation to the shape, and a bounding
        # box taken afterwards includes that mesh (it came out ~0.02 mm too large).
        metadata = _metadata(cq, shape, req["code"])

        exports, export_errors = {}, {}
        for fmt in req["formats"]:
            path = req["base_path"] + "." + fmt
            try:
                cq.exporters.export(shape, path)
                exports[fmt] = path
            except Exception as exc:                      # noqa: BLE001
                export_errors[fmt] = type(exc).__name__ + ": " + str(exc)
        out = {"ok": True, "metadata": metadata, "exports": exports, "export_errors": export_errors}
    except BaseException as exc:                          # noqa: BLE001 - includes MemoryError
        line = None
        for frame in traceback.extract_tb(exc.__traceback__):
            if frame.filename == "<generated>":
                line = frame.lineno
        src = req["code"].splitlines()
        where = f"  (generated code line {line}: {src[line - 1].strip()})" if line and line <= len(src) else ""
        out = {"ok": False, "error_type": type(exc).__name__, "error_line": line,
               "message": f"{type(exc).__name__}: {str(exc)[:600]}{where}"}
    out["exec_seconds"] = round(time.time() - t0, 3)
    sys.stdout.write("\n" + MARK + json.dumps(out) + "\n")


if __name__ == "__main__":
    main()