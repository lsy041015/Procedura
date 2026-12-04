"""Turn a finished Procedura run into a game-ready .glb (run inside Blender).

blender --background --factory-startup --python scripts/export_game_glb.py -- \
    --run outputs/mcp/<name> [--tris 10000] [--anchor X Y Z] [--muzzle -Y|+Y]

Recompiles final_painted.scad at a coarser circle resolution ($fa/$fs) to a colour
3MF, so curves get fewer facets while flat plates stay exact; decimating the dense
painted OBJ instead collapsed thin plates (the M416's 4 mm lower-rail base). Each
colour maps to the nearest final_painted.mtl material (PBR factors, no UVs).
The origin goes on --anchor (assembly mm, e.g. the trigger guard centre), the
muzzle along Godot's forward (-Z), +Y up, metres. Any remaining excess is
collapse-decimated, and the shape deviation against the full-resolution source
is reported in <run>/game/game_export.json.
"""
import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

ROOT = Path(__file__).resolve().parents[1]
NS = {"c": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}


def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def read_mtl(path):
    mats, cur = {}, None
    for line in path.read_text().splitlines():
        p = line.split()
        if not p:
            continue
        if p[0] == "newmtl":
            cur = mats.setdefault(p[1], {"Kd": (0.8, 0.8, 0.8), "Pr": 0.5, "Pm": 0.0})
        elif cur is not None and p[0] == "Kd":
            cur["Kd"] = tuple(float(v) for v in p[1:4])
        elif cur is not None and p[0] in ("Pr", "Pm"):
            cur[p[0]] = float(p[1])
    return mats


def compile_3mf(scad, fa, fs, out):
    openscad = json.loads((ROOT / ".procedura/toolchain.local.json").read_text())["openscad"]
    subprocess.run([openscad, "--backend", "Manifold", "-D", f"$fa={fa}", "-D", f"$fs={fs}",
                    "-o", str(out), str(scad)], check=True, capture_output=True)


def read_3mf(path):
    """Vertices (mm), triangles and one sRGB colour per triangle."""
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("3D/3dmodel.model"))
    colours = {}
    for group in root.iter("{%s}basematerials" % NS["c"]):
        for i, base in enumerate(group):
            h = base.get("displaycolor").lstrip("#")
            colours[(group.get("id"), i)] = tuple(int(h[k:k + 2], 16) / 255 for k in (0, 2, 4))
    verts, tris, cols = [], [], []
    for obj in root.iter("{%s}object" % NS["c"]):
        base = len(verts)
        default = (obj.get("pid"), int(obj.get("pindex", 0)))
        verts += [(float(v.get("x")), float(v.get("y")), float(v.get("z")))
                  for v in obj.iter("{%s}vertex" % NS["c"])]
        for t in obj.iter("{%s}triangle" % NS["c"]):
            tris.append((base + int(t.get("v1")), base + int(t.get("v2")), base + int(t.get("v3"))))
            key = (t.get("pid"), int(t.get("p1"))) if t.get("pid") else default
            cols.append(colours[key])
    return verts, tris, cols


GRIP_MODULES = ("trigger_guard", "pistol_grip", "grip", "handle")


def module_bbox(scad, module, tmp):
    """Compile one top-level module alone; None if the source has no such module."""
    text = scad.read_text()
    if not re.search(r"^module %s\s*\(" % module, text, re.M):
        return None
    cut = re.search(r"^// =+ assembly", text, re.M) or re.search(r"^union\(\)\s*\{", text, re.M)
    probe = Path(tmp) / f"probe_{module}.scad"
    probe.write_text(text[:cut.start()] + f"\n{module}();\n" if cut else text + f"\n{module}();\n")
    try:
        compile_3mf(probe, 24, 4, Path(tmp) / f"probe_{module}.3mf")
    except subprocess.CalledProcessError:
        return None
    pts, _, _ = read_3mf(Path(tmp) / f"probe_{module}.3mf")
    if not pts:
        return None
    lo = Vector([min(p[i] for p in pts) for i in range(3)])
    hi = Vector([max(p[i] for p in pts) for i in range(3)])
    return lo, hi


def auto_frame(run, verts, tmp):
    """Grip anchor (mm) and muzzle side, from the part modules when they exist."""
    lo = Vector([min(v[i] for v in verts) for i in range(3)])
    hi = Vector([max(v[i] for v in verts) for i in range(3)])
    scad = run / "final.scad"
    anchor, source = (lo + hi) / 2, "bounding box centre"
    for name in GRIP_MODULES:
        box = module_bbox(scad, name, tmp)
        if box:
            anchor, source = (box[0] + box[1]) / 2, name + " centre"
            break
    muzzle = "-Y"
    stock = module_bbox(scad, "stock", tmp)
    if stock and (stock[0].y + stock[1].y) / 2 < (lo.y + hi.y) / 2:
        muzzle = "+Y"  # the stock sits on -Y, so the muzzle points +Y
    return anchor, source, muzzle


def tri_count(obj):
    return sum(len(p.vertices) - 2 for p in obj.data.polygons)


def bvh(mesh_verts, faces):
    return BVHTree.FromPolygons([Vector(v) for v in mesh_verts], faces)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--anchor", nargs=3, type=float,
                    help="origin in assembly mm; default: centre of trigger_guard/pistol_grip/grip/handle")
    ap.add_argument("--muzzle", choices=("-Y", "+Y"),
                    help="assembly direction the front points; default: away from the stock module")
    ap.add_argument("--tris", type=int, default=10000)
    ap.add_argument("--fa", type=float, default=24, help="OpenSCAD $fa for the game mesh")
    ap.add_argument("--fs", type=float, default=4, help="OpenSCAD $fs for the game mesh")
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:])
    run = args.run.resolve()
    mtl = read_mtl(run / "final_painted.mtl")

    with tempfile.TemporaryDirectory() as tmp:
        compile_3mf(run / "final_painted.scad", args.fa, args.fs, Path(tmp) / "game.3mf")
        verts, tris, cols = read_3mf(Path(tmp) / "game.3mf")
        # Reference at the run's own resolution, for the deviation check.
        compile_3mf(run / "final_painted.scad", 6, 1, Path(tmp) / "ref.3mf")
        ref_verts, ref_tris, _ = read_3mf(Path(tmp) / "ref.3mf")
        anchor, anchor_source, muzzle = auto_frame(run, verts, tmp)
    if args.anchor:
        anchor, anchor_source = Vector(args.anchor), "--anchor"
    args.anchor = [round(a, 2) for a in anchor]
    args.muzzle = args.muzzle or muzzle

    spin = Matrix.Rotation(math.pi, 4, "Z") if args.muzzle == "-Y" else Matrix.Identity(4)
    to_game = spin @ Matrix.Scale(0.001, 4) @ Matrix.Translation(-Vector(args.anchor))
    verts = [to_game @ Vector(v) for v in verts]
    ref_verts = [to_game @ Vector(v) for v in ref_verts]

    bpy.ops.wm.read_factory_settings(use_empty=True)
    mesh = bpy.data.meshes.new(run.name)
    mesh.from_pydata(verts, [], tris)
    obj = bpy.data.objects.new(run.name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    # Each 3MF colour -> nearest painted material (the paint pass wrote both).
    names = list(mtl)
    def nearest(c):
        return min(names, key=lambda n: sum((a - b) ** 2 for a, b in zip(mtl[n]["Kd"], c)))
    slot_of = {}
    for name in names:
        src = mtl[name]
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        bsdf.inputs["Base Color"].default_value = (*[srgb_to_linear(c) for c in src["Kd"]], 1.0)
        bsdf.inputs["Roughness"].default_value = src["Pr"]
        bsdf.inputs["Metallic"].default_value = src["Pm"]
        slot_of[name] = len(mesh.materials)
        mesh.materials.append(mat)
    cache = {}
    for poly, c in zip(mesh.polygons, cols):
        if c not in cache:
            cache[c] = slot_of[nearest(c)]
        poly.material_index = cache[c]

    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.00005)
    bm.to_mesh(mesh)
    bm.free()
    compiled = tri_count(obj)
    if compiled > args.tris:
        mod = obj.modifiers.new("decimate", "DECIMATE")
        mod.ratio = args.tris / compiled
        mod.use_collapse_triangulate = True
        bpy.ops.object.modifier_apply(modifier=mod.name)
    # Drop materials no triangle uses (glTF would still ship them).
    used = {p.material_index for p in mesh.polygons}
    for i in reversed(range(len(mesh.materials))):
        if i not in used:
            mesh.materials.pop(index=i)
    mesh.shade_smooth()
    mesh.set_sharp_from_angle(angle=math.radians(35))

    # Shape check both ways, in mm: source -> game catches lost plates,
    # game -> source catches moved pieces.
    ref = bvh(ref_verts, ref_tris)
    game = bvh([v.co for v in mesh.vertices], [tuple(p.vertices) for p in mesh.polygons])
    lost = sorted(game.find_nearest(Vector(p))[3] * 1000 for p in ref_verts[::2])
    moved = sorted(ref.find_nearest(v.co)[3] * 1000 for v in mesh.vertices)
    deviation = {"lost_max_mm": round(lost[-1], 2), "lost_p99_mm": round(lost[int(len(lost) * 0.99)], 2),
                 "moved_max_mm": round(moved[-1], 2)}

    out = run / "game"
    out.mkdir(exist_ok=True)
    glb = out / (run.name + ".glb")
    bpy.ops.export_scene.gltf(filepath=str(glb), export_format="GLB", export_yup=True,
                              export_apply=True, export_texcoords=False)
    report = {"glb": glb.name, "source_tris": len(ref_tris), "compiled_tris": compiled,
              "tris": tri_count(obj), "fa": args.fa, "fs": args.fs,
              "size_m_blender_xyz": [round(d, 4) for d in obj.dimensions],
              "materials": len(mesh.materials), "deviation": deviation,
              "origin_mm": args.anchor, "origin_from": anchor_source, "assembly_front": args.muzzle,
              "forward": "front along -Z (Godot forward)", "up": "+Y"}
    (out / "game_export.json").write_text(json.dumps(report, indent=2) + "\n")
    print("GAME_EXPORT", json.dumps(report))


main()
