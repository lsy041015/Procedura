"""Render a game .glb with Procedura's own PBR preview look (run inside Blender).

blender --background --factory-startup --python scripts/render_game_glb.py -- --run outputs/mcp/<name> \
    [--suffix _baked] [--views isometric] [--samples 350] [--keep-parts]

Per-material .glb: splits <run>/game/<name>.glb per material back into assembly-mm
STLs (deleted after rendering unless --keep-parts), reuses the run's
preview_painted/pbr_render_spec.json materials (wear, dirt, clearcoat...), and
calls scripts/_render_pbr_blender.py with the pipeline's preview settings.
Baked .glb (export_game_glb.py --bake): renders in this process with the imported
glTF material (its baked textures) and the renderer's own world, studio lights,
floor, render settings, compositing and camera framing.
Writes <run>/game/preview/glb<suffix>-<view>.png.
"""
import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

ROOT = Path(__file__).resolve().parents[1]
VIEWS = {"front": (0, -1, 0), "back": (0, 1, 0), "left": (-1, 0, 0), "right": (1, 0, 0),
         "top": (0, 0, 1), "bottom": (0, 0, -1), "isometric": (1, -1, 1),
         "iso-FL-top": (-1, -1, 1), "iso-BR-top": (1, 1, 1), "iso-BL-top": (-1, 1, 1),
         "front-right": (1, -1, 0), "front-left": (-1, -1, 0)}
ORTHO = {"front", "back", "left", "right", "top", "bottom"}


def studio_hdri():
    blender = bpy.app.binary_path
    return next(Path(blender).parent.glob("*/datafiles/studiolights/world/studio.exr"), None)


def has_baked_texture(obj):
    return any(n.type == "TEX_IMAGE" and n.image
               for slot in obj.material_slots if slot.material and slot.material.node_tree
               for n in slot.material.node_tree.nodes)


def render_baked(obj, out_dir, prefix, views, samples):
    """The preview renderer's scene around the imported, textured mesh."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import _render_pbr_blender as pbr  # engine-locked: imported, never edited

    # Same normalisation as _render_pbr_blender.main(): centre, span 2, on z=0.
    bpy.context.view_layer.update()  # bound_box is stale after a mesh transform
    lo, hi = pbr.compute_bbox([obj])
    span = max(*(hi - lo), 1e-6)
    norm = (Matrix.Translation((0, 0, (hi.z - lo.z) / span)) @ Matrix.Scale(2.0 / span, 4)
            @ Matrix.Translation(-(lo + hi) / 2))
    obj.data.transform(norm)
    obj.data.update()
    bpy.context.view_layer.update()
    lo, hi = pbr.compute_bbox([obj])
    hdri = studio_hdri()
    pbr.setup_world(str(hdri) if hdri else "", 0.55, 0.9)
    pbr.setup_studio_lights(lo, hi, 0.4)
    pbr.add_floor(lo, hi)
    pbr.setup_render(1280, samples, True, 0.0, "AgX")
    pbr.setup_compositing(bpy.context.scene, enable=True)
    scene = bpy.context.scene
    for name in views:
        cam = pbr.place_camera(VIEWS[name], [obj], ortho=(name in ORTHO))
        scene.camera = cam
        scene.render.filepath = str(out_dir / f"{prefix}-{name}.png")
        bpy.ops.render.render(write_still=True)
        bpy.data.objects.remove(cam, do_unlink=True)
        print(f"[glb] {name}: {scene.render.filepath}", flush=True)


def render_split(obj, run, game, out_dir, prefix, args):
    """Per-material STLs + the run's PBR spec, through the preview renderer."""
    spec = json.loads((run / "preview_painted/pbr_render_spec.json").read_text())
    by_name = {p["name"]: p for p in spec["parts"]}
    parts_dir = out_dir / "_parts"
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
    spec_path = out_dir / f"{prefix}_render_spec.json"
    spec_path.write_text(json.dumps({"parts": parts}, indent=1))

    hdri = studio_hdri()
    cmd = [bpy.app.binary_path, "--background", "--factory-startup",
           "--python", str(ROOT / "scripts/_render_pbr_blender.py"), "--",
           "--spec", str(spec_path), "--out", str(out_dir), "--out-prefix", prefix,
           "--views", args.views, "--samples", str(args.samples), "--size", "1280", "--z-up", "--gpu"]
    if hdri:
        cmd += ["--hdri", str(hdri)]
    try:
        subprocess.run(cmd, check=True)
    finally:
        if not args.keep_parts:
            shutil.rmtree(parts_dir, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--suffix", default="", help="export suffix: reads game_export<suffix>.json")
    ap.add_argument("--views", default="isometric")
    ap.add_argument("--samples", type=int, default=350)
    ap.add_argument("--keep-parts", action="store_true",
                    help="keep the temporary per-material STLs in game/preview/_parts")
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:])
    run = args.run.resolve()
    game = run / "game"
    info = json.loads((game / f"game_export{args.suffix}.json").read_text())
    out_dir = game / "preview"
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = "glb" + args.suffix
    views = [v.strip() for v in args.views.split(",") if v.strip()]
    unknown = [v for v in views if v not in VIEWS]
    if unknown:
        raise SystemExit(f"Unknown view names: {unknown}")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(game / info["glb"]))
    # Collision nodes (-colonly / -convcolonly) are not part of the look.
    for o in list(bpy.context.scene.objects):
        if o.type == "MESH" and o.name.endswith("colonly"):
            bpy.data.objects.remove(o, do_unlink=True)
    obj = next(o for o in bpy.context.scene.objects if o.type == "MESH")
    # Undo export_game_glb's frame: back to assembly millimetres.
    spin = Matrix.Rotation(math.pi, 4, "Z") if info["assembly_front"] == "-Y" else Matrix.Identity(4)
    back = Matrix.Translation(Vector(info["origin_mm"])) @ Matrix.Scale(1000, 4) @ spin.inverted()
    obj.data.transform(back @ obj.matrix_world)
    obj.matrix_world = Matrix.Identity(4)

    if has_baked_texture(obj):
        render_baked(obj, out_dir, prefix, views, args.samples)
    else:
        render_split(obj, run, game, out_dir, prefix, args)


main()
