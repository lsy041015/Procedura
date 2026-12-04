"""Render a game .glb with Procedura's own PBR preview look (run inside Blender).

blender --background --factory-startup --python scripts/render_game_glb.py -- --run outputs/mcp/<name>

Splits <run>/game/<name>.glb per material back into assembly-mm STLs, reuses the
run's preview_painted/pbr_render_spec.json materials (wear, dirt, clearcoat...),
and calls scripts/_render_pbr_blender.py with the pipeline's preview settings.
Writes <run>/game/preview/glb-<view>.png.
"""
import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--views", default="isometric")
    ap.add_argument("--samples", type=int, default=350)
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:])
    run = args.run.resolve()
    game = run / "game"
    info = json.loads((game / "game_export.json").read_text())
    spec = json.loads((run / "preview_painted/pbr_render_spec.json").read_text())
    by_name = {p["name"]: p for p in spec["parts"]}

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(game / info["glb"]))
    obj = next(o for o in bpy.context.scene.objects if o.type == "MESH")
    # Undo export_game_glb's frame: back to assembly millimetres.
    spin = Matrix.Rotation(math.pi, 4, "Z") if info["assembly_front"] == "-Y" else Matrix.Identity(4)
    back = Matrix.Translation(Vector(info["origin_mm"])) @ Matrix.Scale(1000, 4) @ spin.inverted()
    obj.data.transform(back @ obj.matrix_world)
    obj.matrix_world = Matrix.Identity(4)

    parts_dir = game / "preview" / "_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    parts = []
    for index, slot in enumerate(obj.material_slots):
        name = slot.material.name.split(".")[0]
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")
        obj.active_material_index = index
        bpy.ops.object.material_slot_select()
        bpy.ops.mesh.separate(type="SELECTED")
        bpy.ops.object.mode_set(mode="OBJECT")
        piece = next(o for o in bpy.context.selected_objects if o != obj)
        bpy.ops.object.select_all(action="DESELECT")
        piece.select_set(True)
        stl = parts_dir / f"{index:02d}_{name}.stl"
        bpy.ops.wm.stl_export(filepath=str(stl), export_selected_objects=True, apply_modifiers=True)
        bpy.data.objects.remove(piece)
        entry = dict(by_name.get(name, {"name": name, "color": list(slot.material.diffuse_color[:3])}))
        entry["stl"] = str(stl)
        parts.append(entry)
    spec_path = game / "preview" / "glb_render_spec.json"
    spec_path.write_text(json.dumps({"parts": parts}, indent=1))

    blender = bpy.app.binary_path
    hdri = next(Path(blender).parent.glob("*/datafiles/studiolights/world/studio.exr"), None)
    cmd = [blender, "--background", "--python", str(ROOT / "scripts/_render_pbr_blender.py"), "--",
           "--spec", str(spec_path), "--out", str(game / "preview"), "--out-prefix", "glb",
           "--views", args.views, "--samples", str(args.samples), "--size", "1280", "--z-up", "--gpu"]
    if hdri:
        cmd += ["--hdri", str(hdri)]
    subprocess.run(cmd, check=True)


main()
