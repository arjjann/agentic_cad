import os
import tempfile

import cadquery as cq
from agentic_cad.cad.renderer import render_views

# Create a simple test solid
shape = cq.Workplane("XY").box(60, 40, 10)
step_path = "/tmp/renderer_test.step"

cq.exporters.export(shape, step_path)

# Render the STEP file
output_dir = tempfile.mkdtemp(prefix="cad_render_")
views = render_views(step_path, output_dir)

print("\nRendered views:")
for name, path in views.items():
    print(name, path, os.path.exists(path))