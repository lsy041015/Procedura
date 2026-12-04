"""scripts/export_game_glb.py on a tiny painted fixture run (real OpenSCAD + Blender, headless)."""
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
TOOLCHAIN = ROOT / ".procedura/toolchain.local.json"


def toolchain():
    """(blender, openscad) paths, or a skip reason."""
    if not TOOLCHAIN.exists():
        return None, f"{TOOLCHAIN} is missing (run mcp/setup.py)"
    tools = json.loads(TOOLCHAIN.read_text())
    missing = [k for k in ("blender", "openscad") if not tools.get(k) or not Path(tools[k]).exists()]
    if missing:
        return None, f"{TOOLCHAIN.name} has no usable {' / '.join(missing)}"
    return tools["blender"], None


BLENDER, SKIP = toolchain()

# Block 40x20x20, a 3 mm plate joined to its side, a brass post on top. The plate
# colour is within 0.06 of the block's, so --merge-materials 0.06 joins them.
MATERIALS = {
    "steel_block": {"color": [0.502, 0.502, 0.4980], "roughness": 0.50, "metalness": 1.0, "wear": 0.3, "dirt": 0.2},
    "steel_plate": {"color": [0.5216, 0.5216, 0.5294], "roughness": 0.52, "metalness": 1.0, "wear": 0.3, "dirt": 0.2},
    "brass_post": {"color": [0.7216, 0.5686, 0.2902], "roughness": 0.25, "metalness": 1.0, "wear": 0.2, "dirt": 0.1},
}
GEOMETRY = {
    "steel_block": "cube([40, 20, 20]);",
    "steel_plate": "translate([40, 0, 0]) cube([50, 20, 3]);",
    "brass_post": "translate([20, 10, 20]) cylinder(r = 6, h = 25);",
}


def write_fixture(run):
    run.mkdir(parents=True)
    painted = "$fa = 6;\n$fs = 1;\n" + "".join(
        f"color([{', '.join(str(c) for c in m['color'])}]) {GEOMETRY[n]}\n" for n, m in MATERIALS.items())
    (run / "final_painted.scad").write_text(painted)
    (run / "final.scad").write_text("$fa = 6;\n$fs = 1;\n" + "".join(g + "\n" for g in GEOMETRY.values()))
    (run / "final_painted.mtl").write_text("".join(
        f"newmtl {n}\nKd {m['color'][0]:.5f} {m['color'][1]:.5f} {m['color'][2]:.5f}\n"
        f"Pr {m['roughness']:.5f}\nPm {m['metalness']:.5f}\n\n" for n, m in MATERIALS.items()))
    (run / "preview_painted").mkdir()
    (run / "preview_painted/pbr_render_spec.json").write_text(json.dumps({"parts": [
        {"stl": "", "name": n, "material": "metal", "clearcoat": 0, "emission": 0, **m}
        for n, m in MATERIALS.items()]}))


def read_glb(path):
    """The glTF JSON chunk of a .glb."""
    data = path.read_bytes()
    magic, _, _ = struct.unpack_from("<4sII", data, 0)
    length, kind = struct.unpack_from("<I4s", data, 12)
    assert magic == b"glTF" and kind == b"JSON", (magic, kind)
    return json.loads(data[20:20 + length])


@unittest.skipIf(SKIP, SKIP)
class ExportGameGlbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="procedura-game-export-")
        cls.run_dir = Path(cls.tmp.name) / "fixture_run"
        write_fixture(cls.run_dir)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def export(self, *flags, suffix=""):
        cmd = [BLENDER, "--background", "--factory-startup", "--python",
               str(ROOT / "scripts/export_game_glb.py"), "--", "--run", str(self.run_dir), *flags]
        if suffix:
            cmd += ["--suffix", suffix]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=300)
        report_path = self.run_dir / "game" / f"game_export{suffix}.json"
        self.assertEqual(proc.returncode, 0, proc.stdout[-3000:] + proc.stderr[-3000:])
        self.assertTrue(report_path.exists(), proc.stdout[-3000:])
        report = json.loads(report_path.read_text())
        glb = self.run_dir / "game" / report["glb"]
        self.assertTrue(glb.exists())
        return report, read_glb(glb)

    def test_default_export_keeps_shape_and_materials(self):
        report, gltf = self.export("--tris", "400")
        self.assertLessEqual(report["tris"], 400)
        for key in ("lost_max_mm", "lost_p99_mm", "moved_max_mm"):
            self.assertIn(key, report["deviation"])
        # A collapsed or detached 3 mm plate shows up as millimetres lost.
        self.assertLess(report["deviation"]["lost_max_mm"], 1.0, report)
        self.assertLess(report["deviation"]["moved_max_mm"], 1.0, report)
        # The plate still spans the full 90 mm (block 40 + plate 50).
        self.assertAlmostEqual(max(report["size_m_blender_xyz"]), 0.090, delta=0.001)
        self.assertEqual(report["origin_from"], "bounding box centre")
        self.assertEqual(report["materials"], 3)
        self.assertEqual(len(gltf["materials"]), 3)
        self.assertNotIn("collision", report)
        self.assertNotIn("images", gltf)

    def test_merge_materials_and_convex_collision(self):
        report, gltf = self.export("--merge-materials", "0.06", "--collision", "convex", suffix="_merged")
        merge = report["merge_materials"]
        self.assertEqual((merge["before"], merge["after"]), (3, 2), merge)
        self.assertEqual(report["materials"], 2)
        self.assertEqual(len(gltf["materials"]), 2)
        names = [n.get("name", "") for n in gltf["nodes"]]
        self.assertIn("fixture_run-convcolonly", names)
        self.assertLessEqual(report["collision"]["verts"], 255)

    def test_bake_gives_one_textured_material_and_trimesh_collision(self):
        report, gltf = self.export("--bake", "128", "--bake-samples", "4", "--collision", "trimesh",
                                   suffix="_baked")
        self.assertEqual(report["materials"], 1)
        self.assertEqual(report["bake"]["materials_in"], 3)
        self.assertEqual(len(gltf["materials"]), 1)
        pbr = gltf["materials"][0]["pbrMetallicRoughness"]
        self.assertIn("baseColorTexture", pbr)
        self.assertIn("metallicRoughnessTexture", pbr)
        self.assertGreaterEqual(len(gltf["images"]), 2)
        self.assertTrue(all("bufferView" in image for image in gltf["images"]))  # embedded
        self.assertIn("fixture_run-colonly", [n.get("name", "") for n in gltf["nodes"]])


if __name__ == "__main__":
    unittest.main()
