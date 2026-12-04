"""Turn a finished Procedura run into a game-ready .glb (run inside Blender).

blender --background --factory-startup --python scripts/export_game_glb.py -- \
    --run outputs/mcp/<name> [--tris 10000] [--anchor X Y Z] [--muzzle -Y|+Y] \
    [--merge-materials 0.06] [--collision none|convex|trimesh] [--bake 1024] [--suffix _baked]

Recompiles final_painted.scad at a coarser circle resolution ($fa/$fs) to a colour
3MF, so curves get fewer facets while flat plates stay exact; decimating the dense
painted OBJ instead collapsed thin plates (the M416's 4 mm lower-rail base). Each
colour maps to the nearest final_painted.mtl material (PBR factors, no UVs).
The origin goes on --anchor (assembly mm, e.g. the trigger guard centre), the
muzzle along Godot's forward (-Z), +Y up, metres. Any remaining excess is
collapse-decimated, and the shape deviation against the full-resolution source
is reported in <run>/game/game_export.json.

Options (all off by default, so the default output does not change):
  --merge-materials TOL  merge materials whose sRGB base colour distance and
                         roughness and metalness differences are all <= TOL.
  --collision KIND       add a node Godot 4 turns into a collision shape by its
                         name suffix: convex -> "<name>-convcolonly" (hull of at
                         most 255 vertices), trimesh -> "<name>-colonly".
  --bake SIZE            smart-UV the mesh, build each material with the PBR
                         preview shader (_render_pbr_blender.build_material, from
                         preview_painted/pbr_render_spec.json, MTL fallback), bake
                         base colour, roughness and metallic with Cycles in the
                         preview's normalised space, and ship ONE material with
                         embedded baseColor + metallicRoughness textures (plus a
                         tangent normal map of the shader's bump, scratches and
                         edge fillets unless --no-bake-normal), so the preview's
                         wear and dirt survive in the .glb.
  --suffix S             write <name>S.glb and game_exportS.json (keeps the default files).
No LODs are built here: Godot 4 generates mesh LODs itself on glTF import.
"""
import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import bmesh
import bpy
import bpy_extras.mesh_utils
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

ROOT = Path(__file__).resolve().parents[1]
NS = {"c": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
HULL_MAX_VERTS = 255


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


def read_spec(run):
    """pbr_render_spec.json parts by name ({} when the run has no PBR preview)."""
    path = run / "preview_painted/pbr_render_spec.json"
    if not path.exists():
        return {}
    return {p["name"]: p for p in json.loads(path.read_text()).get("parts", []) if "name" in p}


def material_spec(name, mtl, spec):
    """The preview's material entry for `name`, or one built from the MTL factors."""
    if name in spec:
        return spec[name]
    src = mtl[name]
    return {"name": name, "color": list(src["Kd"]), "roughness": src["Pr"], "metalness": src["Pm"]}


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


def merge_materials(mesh, mtl, spec, tol):
    """Greedy merge: each material joins the largest earlier one within `tol`.

    Compares sRGB base colour (Euclidean), roughness and metalness, from the PBR
    spec entry of the same name (MTL factors as fallback). Returns {kept: [merged]}.
    """
    counts = [0] * len(mesh.materials)
    for p in mesh.polygons:
        counts[p.material_index] += 1
    props = []
    for m in mesh.materials:
        s = material_spec(m.name, mtl, spec)
        props.append((tuple(s.get("color", (0.7, 0.7, 0.7))[:3]),
                      float(s.get("roughness", 0.5)), float(s.get("metalness", 0.0))))
    order = sorted((i for i in range(len(counts)) if counts[i]), key=lambda i: -counts[i])
    target, keep = {}, []
    for i in order:
        c, r, m = props[i]
        for k in keep:
            ck, rk, mk = props[k]
            if (math.dist(c, ck) <= tol and abs(r - rk) <= tol and abs(m - mk) <= tol):
                target[i] = k
                break
        else:
            target[i] = i
            keep.append(i)
    for p in mesh.polygons:
        p.material_index = target[p.material_index]
    groups = {}
    for i, k in target.items():
        if i != k:
            groups.setdefault(mesh.materials[k].name, []).append(mesh.materials[i].name)
    return groups


def link_source(nt, socket, value_kind):
    """The output socket feeding `socket`, or a constant node holding its default."""
    if socket.is_linked:
        return socket.links[0].from_socket
    if value_kind == "color":
        node = nt.nodes.new("ShaderNodeRGB")
        node.outputs[0].default_value = tuple(socket.default_value)
    else:
        node = nt.nodes.new("ShaderNodeValue")
        node.outputs[0].default_value = float(socket.default_value)
    return node.outputs[0]


def new_image(name, size, non_color):
    img = bpy.data.images.new(name, size, size, alpha=False, float_buffer=False)
    if non_color:
        img.colorspace_settings.name = "Non-Color"
    return img


def bake_textures(obj, run, mtl, spec, size, to_norm, samples, tmp, normal=True):
    """Bake the preview shaders of every slot into one textured material."""
    import numpy as np
    sys.path.insert(0, str(ROOT / "scripts"))
    import _render_pbr_blender as pbr  # engine-locked: imported, never edited
    from _blender_gpu import enable_gpu

    mesh = obj.data
    started = time.time()
    # Bake in the preview's own normalised space: object-space noise, AO and
    # bevel radii in build_material are tuned for a model spanning 2 units.
    mesh.transform(to_norm)

    mesh.uv_layers.new(name="UVMap")
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    # CSG game meshes unwrap into thousands of small islands (every bolt is one),
    # so the gap is kept at 2 px: 8 px left ~80% of a 1024 map empty.
    bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.0, area_weight=0.0)
    bpy.ops.uv.select_all(action="SELECT")
    bpy.ops.uv.pack_islands(margin=2.0 / size, margin_method="FRACTION", rotate=True)
    bpy.ops.object.mode_set(mode="OBJECT")
    islands = len(bpy_extras.mesh_utils.mesh_linked_uv_islands(mesh))
    coverage = 0.0
    uv = mesh.uv_layers.active.data
    for poly in mesh.polygons:
        a, *rest = [uv[i].uv for i in poly.loop_indices]
        coverage += sum(abs((b - a).cross(c - a)) / 2 for b, c in zip(rest, rest[1:]))

    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    gpu = enable_gpu(scene, True)
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    scene.render.bake.margin = 4
    scene.render.bake.use_clear = True
    scene.render.bake.target = "IMAGE_TEXTURES"

    images = {"color": new_image("bake_color", size, False),
              "rough": new_image("bake_rough", size, True),
              "metal": new_image("bake_metal", size, True)}
    if normal:
        images["normal"] = new_image("bake_normal", size, True)
    graphs = []
    for slot in obj.material_slots:
        name = slot.material.name
        mat = pbr.build_material(name + "__bake", material_spec(name, mtl, spec),
                                 edge_bevel=0.006, bevel_samples=4)
        nt = mat.node_tree
        bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
        out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
        sources = {"color": link_source(nt, bsdf.inputs["Base Color"], "color"),
                   "rough": link_source(nt, bsdf.inputs["Roughness"], "value"),
                   "metal": link_source(nt, bsdf.inputs["Metallic"], "value")}
        emit = nt.nodes.new("ShaderNodeEmission")
        emit.inputs["Strength"].default_value = 1.0
        nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
        target = nt.nodes.new("ShaderNodeTexImage")
        nt.nodes.active = target
        slot.material = mat
        graphs.append((nt, emit, target, sources, bsdf, out))

    # Colour, roughness and metallic go through an Emission shader (a DIFFUSE
    # colour bake reads black on metals); the normal pass reads the BSDF's
    # bump/scratch/bevel normal in tangent space.
    for key, img in images.items():
        for nt, emit, target, sources, bsdf, out in graphs:
            if key == "normal":
                nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
            else:
                nt.links.new(sources[key], emit.inputs["Color"])
            target.image = img
            nt.nodes.active = target
        if key == "normal":
            bpy.ops.object.bake(type="NORMAL", normal_space="TANGENT")
        else:
            bpy.ops.object.bake(type="EMIT")

    # Pack roughness (G) and metallic (B) into one glTF metallicRoughness image.
    n = size * size * 4
    rough, metal = np.empty(n, np.float32), np.empty(n, np.float32)
    images["rough"].pixels.foreach_get(rough)
    images["metal"].pixels.foreach_get(metal)
    packed = np.ones(n, np.float32)
    packed[1::4], packed[2::4] = rough[0::4], metal[0::4]
    mr = new_image(obj.name + "_metallicRoughness", size, True)
    mr.pixels.foreach_set(packed)
    color = images["color"]
    color.name = obj.name + "_baseColor"
    keep = [color, mr]
    if normal:
        images["normal"].name = obj.name + "_normal"
        keep.append(images["normal"])
    for img in keep:
        img.filepath_raw = str(Path(tmp) / (img.name + ".png"))
        img.file_format = "PNG"
        img.save()

    baked = bpy.data.materials.new(obj.name + "_baked")
    baked.use_nodes = True
    nt = baked.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    tex_c = nt.nodes.new("ShaderNodeTexImage")
    tex_c.image = color
    tex_mr = nt.nodes.new("ShaderNodeTexImage")
    tex_mr.image = mr
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(tex_c.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(tex_mr.outputs["Color"], sep.inputs["Color"])
    nt.links.new(sep.outputs["Green"], bsdf.inputs["Roughness"])
    nt.links.new(sep.outputs["Blue"], bsdf.inputs["Metallic"])
    if normal:
        tex_n = nt.nodes.new("ShaderNodeTexImage")
        tex_n.image = images["normal"]
        nmap = nt.nodes.new("ShaderNodeNormalMap")
        nmap.space = "TANGENT"
        nmap.uv_map = "UVMap"
        nt.links.new(tex_n.outputs["Color"], nmap.inputs["Color"])
        nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
    mesh.materials.clear()
    mesh.materials.append(baked)
    for p in mesh.polygons:
        p.material_index = 0

    mesh.transform(to_norm.inverted())
    for img in images.values():
        if img not in keep:
            bpy.data.images.remove(img)
    return {"size": size, "samples": samples, "device": "GPU" if gpu else "CPU",
            "seconds": round(time.time() - started, 1), "uv_islands": islands,
            "uv_coverage": round(coverage, 3),
            "textures": ["baseColor", "metallicRoughness"] + (["normal"] if normal else [])}


def add_collision(obj, kind):
    """A sibling node whose name suffix makes Godot 4 import a collision shape."""
    if kind == "trimesh":
        mesh = obj.data.copy()
        mesh.materials.clear()
        col = bpy.data.objects.new(obj.name + "-colonly", mesh)
        bpy.context.scene.collection.objects.link(col)
        return {"node": col.name, "shape": "trimesh", "verts": len(mesh.vertices),
                "tris": tri_count(col)}
    points = [v.co.copy() for v in obj.data.vertices]
    mesh = bpy.data.meshes.new(obj.name + "_hull")
    col = bpy.data.objects.new(obj.name + "-convcolonly", mesh)
    bpy.context.scene.collection.objects.link(col)
    for _ in range(12):
        bm = bmesh.new()
        for p in points:
            bm.verts.new(p)
        res = bmesh.ops.convex_hull(bm, input=bm.verts, use_existing_faces=False)
        bmesh.ops.delete(bm, geom=list(set(res["geom_interior"]) | set(res["geom_unused"])), context="VERTS")
        bmesh.ops.triangulate(bm, faces=bm.faces)
        bm.to_mesh(mesh)
        bm.free()
        if len(mesh.vertices) <= HULL_MAX_VERTS:
            break
        # Too many hull points: collapse-decimate the hull, then re-hull it.
        mod = col.modifiers.new("decimate", "DECIMATE")
        mod.ratio = (2 * HULL_MAX_VERTS - 20) / max(1, len(mesh.polygons))
        mod.use_collapse_triangulate = True
        for o in bpy.context.view_layer.objects:
            o.select_set(False)
        bpy.context.view_layer.objects.active = col
        col.select_set(True)
        bpy.ops.object.modifier_apply(modifier=mod.name)
        points = [v.co.copy() for v in mesh.vertices]
    bpy.context.view_layer.objects.active = obj
    return {"node": col.name, "shape": "convex", "verts": len(mesh.vertices), "tris": tri_count(col)}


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
    ap.add_argument("--merge-materials", type=float, default=0.0, metavar="TOL",
                    help="merge materials within TOL in sRGB colour, roughness and metalness (0 = off)")
    ap.add_argument("--collision", choices=("none", "convex", "trimesh"), default="none",
                    help="add a Godot collision node (-convcolonly hull or -colonly trimesh)")
    ap.add_argument("--bake", type=int, default=0, metavar="SIZE",
                    help="bake the preview PBR shaders into SIZE px textures on one material (0 = off)")
    ap.add_argument("--bake-samples", type=int, default=32)
    ap.add_argument("--no-bake-normal", action="store_true",
                    help="with --bake: skip the tangent-space normal map (scratches, pitting, edge fillets)")
    ap.add_argument("--suffix", default="", help="output name suffix, e.g. _baked")
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:])
    run = args.run.resolve()
    mtl = read_mtl(run / "final_painted.mtl")
    spec = read_spec(run) if (args.bake or args.merge_materials > 0) else {}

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

    # The preview renderer's normalisation (centre, span 2, sit on z=0), in mm.
    ref_lo = Vector([min(v[i] for v in ref_verts) for i in range(3)])
    ref_hi = Vector([max(v[i] for v in ref_verts) for i in range(3)])
    span = max(*(ref_hi - ref_lo), 1e-6)
    norm_from_mm = (Matrix.Translation((0, 0, (ref_hi.z - ref_lo.z) / span)) @ Matrix.Scale(2.0 / span, 4)
                    @ Matrix.Translation(-(ref_lo + ref_hi) / 2))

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

    merge = None
    if args.merge_materials > 0:
        before = len({p.material_index for p in mesh.polygons})
        groups = merge_materials(mesh, mtl, spec, args.merge_materials)
        merge = {"tol": args.merge_materials, "before": before,
                 "after": len({p.material_index for p in mesh.polygons}), "merged": groups}
        print("MERGE_MATERIALS", json.dumps(merge))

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
    lost = sorted(game.find_nearest(Vector(p))[3] * 1000 for p in ref_verts)
    moved = sorted(ref.find_nearest(v.co)[3] * 1000 for v in mesh.vertices)
    deviation = {"lost_max_mm": round(lost[-1], 2), "lost_p99_mm": round(lost[int(len(lost) * 0.99)], 2),
                 "moved_max_mm": round(moved[-1], 2)}
    materials_unbaked = len(mesh.materials)

    out = run / "game"
    out.mkdir(exist_ok=True)
    glb = out / (run.name + args.suffix + ".glb")
    with tempfile.TemporaryDirectory() as tmp:
        bake = None
        if args.bake:
            bake = bake_textures(obj, run, mtl, spec, args.bake, norm_from_mm @ to_game.inverted(),
                                 args.bake_samples, tmp, normal=not args.no_bake_normal)
            bake["materials_in"] = materials_unbaked
            print("BAKE", json.dumps(bake))
        collision = add_collision(obj, args.collision) if args.collision != "none" else None
        bpy.ops.export_scene.gltf(filepath=str(glb), export_format="GLB", export_yup=True,
                                  export_apply=True, export_texcoords=bool(args.bake),
                                  export_tangents=bool(args.bake) and not args.no_bake_normal)
    report = {"glb": glb.name, "source_tris": len(ref_tris), "compiled_tris": compiled,
              "tris": tri_count(obj), "fa": args.fa, "fs": args.fs,
              "size_m_blender_xyz": [round(d, 4) for d in obj.dimensions],
              "materials": len(mesh.materials), "deviation": deviation,
              "origin_mm": args.anchor, "origin_from": anchor_source, "assembly_front": args.muzzle,
              "forward": "front along -Z (Godot forward)", "up": "+Y"}
    if merge:
        report["merge_materials"] = merge
    if bake:
        report["bake"] = bake
    if collision:
        report["collision"] = collision
    (out / f"game_export{args.suffix}.json").write_text(json.dumps(report, indent=2) + "\n")
    print("GAME_EXPORT", json.dumps(report))


main()
