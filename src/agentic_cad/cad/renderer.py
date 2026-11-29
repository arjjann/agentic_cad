"""Headless multi-view renders of a STEP file (no GPU, no display).

Why several views: a single isometric view hides features on the far or bottom faces.
Method: tessellate with CadQuery, drop back-facing triangles, shade by angle to the camera,
draw with matplotlib's orthographic 3D projection. Imports are lazy so importing the package stays light.
"""
import os

from ..state import VIEW_SIZE_PX

# name -> (elevation, azimuth) in matplotlib's convention
VIEWS = {
    "iso":   (28, -55),     # three-quarter view
    "front": (0, -90),      # looks along +Y: X right, Z up
    "top":   (90, -90),     # looks down -Z:  X right, Y up
    "right": (0, 0),        # looks along -X: Y right, Z up
}


def render_views(step_path: str, out_dir: str, size_px: int = VIEW_SIZE_PX, sheet: bool = True) -> dict:
    # Load Python's XML extension before CadQuery's native dependencies.

    import matplotlib
    matplotlib.use("Agg")
    import cadquery as cq
    import matplotlib.pyplot as plt
    import numpy as np
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    shapes = [v for v in cq.importers.importStep(step_path).vals() if isinstance(v, cq.Shape)]
    if not shapes:
        raise ValueError(f"no shape found in {step_path}")
    shape = shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes)
    verts, tris = shape.tessellate(max(shape.BoundingBox().DiagonalLength * 0.002, 0.01), 0.2)
    V = np.array([(v.x, v.y, v.z) for v in verts], dtype=float)
    tri = V[np.array(tris, dtype=int)]
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    length = np.linalg.norm(normals, axis=1)
    keep = length > 1e-12
    tri, normals = tri[keep], normals[keep] / length[keep, None]
    centre, half = (V.min(0) + V.max(0)) / 2, (V.max(0) - V.min(0)).max() / 2 * 1.08

    os.makedirs(out_dir, exist_ok=True)
    paths = {}
    for name, (elev, azim) in VIEWS.items():
        e, a = np.radians(elev), np.radians(azim)
        cam = np.array([np.cos(e) * np.cos(a), np.cos(e) * np.sin(a), np.sin(e)])   # towards the camera
        facing = normals @ cam > 1e-6                                                # back-face culling
        shade = 0.28 + 0.72 * np.clip(normals[facing] @ cam, 0, 1)
        colors = np.stack([0.50 * shade, 0.62 * shade, 0.82 * shade, np.ones_like(shade)], axis=1)

        fig = plt.figure(figsize=(size_px / 100, size_px / 100), dpi=100)
        ax = fig.add_subplot(111, projection="3d")
        ax.set_proj_type("ortho")
        ax.view_init(elev=elev, azim=azim)
        ax.add_collection3d(Poly3DCollection(tri[facing], facecolors=colors, edgecolors=colors, linewidths=0.3))
        for setter, k in ((ax.set_xlim, 0), (ax.set_ylim, 1), (ax.set_zlim, 2)):
            setter(centre[k] - half, centre[k] + half)
        ax.set_box_aspect((1, 1, 1))
        ax.set_axis_off()
        ax.set_title(f"{name} view", fontsize=11)
        paths[name] = os.path.join(out_dir, f"{name}.png")
        fig.savefig(paths[name], facecolor="white", bbox_inches="tight", pad_inches=0.05)
        plt.close(fig)

    if sheet:
        render_contact_sheet(paths, os.path.join(out_dir, "sheet.png"))
    return paths


def render_contact_sheet(paths: dict, out_path: str) -> str:
    """Stitch the views into one image for humans (logs, reports). The VLM gets the separate views."""
    from PIL import Image
    images = [Image.open(p).convert("RGB") for p in paths.values()]
    w, h = max(i.width for i in images), max(i.height for i in images)
    sheet = Image.new("RGB", (w * 2, h * ((len(images) + 1) // 2)), "white")
    for k, im in enumerate(images):
        sheet.paste(im, ((k % 2) * w, (k // 2) * h))
    sheet.save(out_path)
    return out_path