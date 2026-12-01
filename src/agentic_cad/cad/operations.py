"""CAD operation library: tested, validated helpers on top of CadQuery.

Why it exists
  * "Select CAD operations": script_writer chooses from this CATALOG (shown in its prompt)
    instead of improvising raw CadQuery for common features.
  * Every helper checks its inputs and fails with a short message the LLM can act on
    ("bolt circle exceeds the face"), instead of a kernel traceback.
  * The sandbox harness pre-loads this module as `ops`, so generated scripts call
    e.g. ops.bolt_circle_holes(...) without importing anything.

Conventions
  * Millimetres. The first argument of a feature helper is the body (a cq.Workplane).
  * Datums: box and cylinder are centred on the origin in X, Y and Z; faces are selected
    with CadQuery selectors (">Z" = top face). Hole positions are measured from the origin.
  * This file must stay self-contained (cadquery + stdlib only): the harness loads it by path.
"""
import inspect

import cadquery as cq


class OperationError(ValueError):
    """Raised with a short, LLM-readable message when an operation's inputs make no sense."""


CATALOG: dict = {}


def operation(*kinds):
    """Register a helper in the catalog. `kinds` = the plan feature kinds it implements."""
    def wrap(fn):
        doc = (fn.__doc__ or "").strip().splitlines()
        CATALOG[f"ops.{fn.__name__}"] = {
            "fn": fn, "kinds": list(kinds), "signature": str(inspect.signature(fn)),
            "doc": doc[0] if doc else ""}
        return fn
    return wrap


# ----------------------------------------------------------------------------- input checks
def _positive(**values):
    for name, value in values.items():
        if not value > 0:
            raise OperationError(f"{name} must be > 0, got {value}")


def _points(points):
    pts = [(float(x), float(y)) for x, y in points]
    if not pts:
        raise OperationError("points is empty")
    return pts


def _face_box(body, face):
    try:
        return body.faces(face).val().BoundingBox()
    except Exception as exc:                       # noqa: BLE001
        raise OperationError(f"face selector '{face}' matched nothing usable: {exc}") from None


def _check_holes_fit(body, face, points, diameter, who):
    """Z-facing faces only: local X/Y equal global X/Y there, so the check is exact enough."""
    if face not in (">Z", "<Z"):
        return
    bb, r = _face_box(body, face), diameter / 2
    for x, y in points:
        if x - r < bb.xmin - 1e-6 or x + r > bb.xmax + 1e-6 or y - r < bb.ymin - 1e-6 or y + r > bb.ymax + 1e-6:
            raise OperationError(
                f"{who}: hole d={diameter:g} at ({x:g}, {y:g}) does not fit on the {face} face "
                f"(x {bb.xmin:g}..{bb.xmax:g}, y {bb.ymin:g}..{bb.ymax:g})")

def circular_through_holes(
    shape,
    pcd,
    hole_diameter,
    hole_count
):
    return (
        shape.faces(">Z")
        .workplane()
        .polarArray(
            pcd / 2,
            0,
            360,
            hole_count
        )
        .hole(hole_diameter)
    )
# ----------------------------------------------------------------------------- base solids
@operation("base_solid")
def box(length, width, height, centered=True):
    """Rectangular block, centred on the origin (centered=False puts one corner at the origin)."""
    _positive(length=length, width=width, height=height)
    return cq.Workplane("XY").box(length, width, height, centered=centered)


@operation("base_solid")
def cylinder(diameter, height, centered=True):
    """Cylinder along Z, centred on the origin in X, Y and Z (centered=False: base on the XY plane)."""
    _positive(diameter=diameter, height=height)
    body = cq.Workplane("XY").circle(diameter / 2).extrude(height)
    return body.translate((0, 0, -height / 2)) if centered else body


@operation("base_solid", "extrude")
def extrude_polygon(points, height, centered=True):
    """Closed polygon profile (list of (x, y)) extruded along Z."""
    _positive(height=height)
    pts = _points(points)
    if len(pts) < 3:
        raise OperationError("a polygon needs at least 3 points")
    body = cq.Workplane("XY").polyline(pts).close().extrude(height)
    return body.translate((0, 0, -height / 2)) if centered else body


# ----------------------------------------------------------------------------- holes and pockets
@operation("hole", "hole_pattern")
def through_holes(body, points, diameter, face=">Z"):
    """Through holes at (x, y) positions measured from the origin, drilled into `face`."""
    _positive(diameter=diameter)
    pts = _points(points)
    _check_holes_fit(body, face, pts, diameter, "through_holes")
    return body.faces(face).workplane().pushPoints(pts).hole(diameter)


@operation("hole_pattern")
def bolt_circle_holes(body, pcd, diameter, count, start_angle=0, face=">Z"):
    """`count` through holes evenly spaced on a bolt circle of diameter `pcd`, centred on the origin."""
    _positive(pcd=pcd, diameter=diameter)
    if int(count) < 1:
        raise OperationError(f"count must be >= 1, got {count}")
    if face in (">Z", "<Z"):
        bb = _face_box(body, face)
        limit = min(bb.xlen, bb.ylen) / 2
        if pcd / 2 + diameter / 2 > limit + 1e-6:
            raise OperationError(
                f"bolt_circle_holes: pcd/2 + hole/2 = {pcd / 2 + diameter / 2:g} exceeds the face half-size {limit:g}")
    return body.faces(face).workplane().polarArray(pcd / 2, start_angle, 360, int(count)).hole(diameter)


@operation("hole", "hole_pattern")
def counterbore_holes(body, points, diameter, cbore_diameter, cbore_depth, face=">Z"):
    """Counterbored holes (through hole + wider shallow bore) at (x, y) positions."""
    _positive(diameter=diameter, cbore_diameter=cbore_diameter, cbore_depth=cbore_depth)
    if cbore_diameter <= diameter:
        raise OperationError(f"cbore_diameter ({cbore_diameter:g}) must exceed diameter ({diameter:g})")
    pts = _points(points)
    _check_holes_fit(body, face, pts, cbore_diameter, "counterbore_holes")
    return body.faces(face).workplane().pushPoints(pts).cboreHole(diameter, cbore_diameter, cbore_depth)


@operation("pocket")
def rect_pocket(body, length, width, depth, center=(0, 0), face=">Z"):
    """Rectangular pocket `depth` deep, cut into `face`, centred at `center` (x, y from the origin)."""
    _positive(length=length, width=width, depth=depth)
    return body.faces(face).workplane().center(*center).rect(length, width).cutBlind(-depth)


# ----------------------------------------------------------------------------- edge treatments
def _edge_op(body, selector, size, what, apply):
    _positive(**{what + "_size": size})
    try:
        return apply(body.edges(selector), size)
    except Exception as exc:                       # noqa: BLE001 - kernel errors are not helpful as they are
        raise OperationError(f"{what} of {size:g} mm on edges '{selector}' failed ({exc}); "
                             "try a smaller size or a different edge selector") from None


@operation("fillet")
def fillet_edges(body, radius, selector="|Z"):
    """Fillet the edges chosen by a CadQuery selector (default: edges parallel to Z)."""
    return _edge_op(body, selector, radius, "fillet", lambda edges, s: edges.fillet(s))


@operation("chamfer")
def chamfer_edges(body, length, selector=">Z"):
    """Chamfer the edges chosen by a CadQuery selector (default: edges of the top face)."""
    return _edge_op(body, selector, length, "chamfer", lambda edges, s: edges.chamfer(s))


# ----------------------------------------------------------------------------- booleans
def _boolean(name, a, b):
    for label, shape in (("first", a), ("second", b)):
        if not isinstance(shape, cq.Workplane):
            raise OperationError(f"{name}: the {label} argument must be a cq.Workplane, got {type(shape).__name__}")
    result = getattr(a, name)(b)
    # An empty boolean is NOT an empty list in CadQuery: it is a Compound with zero solids.
    if not any(solid for shape in result.vals() for solid in shape.Solids()):
        raise OperationError(f"{name} produced an empty result (the bodies may not overlap)")
    return result


@operation("boolean_union")
def union(a, b):
    """Boolean union of two bodies."""
    return _boolean("union", a, b)


@operation("boolean_cut")
def cut(a, b):
    """Boolean difference: remove body b from body a."""
    return _boolean("cut", a, b)


@operation("boolean_intersect")
def intersect(a, b):
    """Boolean intersection of two bodies."""
    return _boolean("intersect", a, b)


# ----------------------------------------------------------------------------- catalog access
def catalog_text() -> str:
    """The menu shown to script_writer."""
    lines = ["Helper library `ops` is pre-loaded (do not import it). Prefer it when a helper fits:"]
    for name, e in CATALOG.items():
        lines.append(f"- {name}{e['signature']}  [{', '.join(e['kinds'])}]  {e['doc']}")
    lines.append("Raw CadQuery is also allowed; name those operations 'Workplane.<method>' in `operations`.")
    return "\n".join(lines)


def is_known_operation(name: str) -> bool:
    """True for catalog helpers ('ops.x') and for real CadQuery methods ('Workplane.x', 'Sketch.x').
    'Workplane.circle+extrude' is accepted: every part must exist."""
    prefix = None
    for part in (p.strip() for p in name.split("+")):
        if "." in part:
            prefix = part.split(".")[0]
        elif prefix:
            part = f"{prefix}.{part}"
        if part in CATALOG:
            continue
        owner, _, method = part.partition(".")
        cls = {"Workplane": cq.Workplane, "Sketch": cq.Sketch}.get(owner)
        if cls is None or not method or not hasattr(cls, method):
            return False
    return True