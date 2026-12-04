#!/usr/bin/env python3
"""Optional native integration fixture: real MCP, pipeline, OpenSCAD and Blender; no model/API."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
# Windows: UTF-8 mode for every Python child (the launcher re-execs itself anyway).
PY = [sys.executable, "-X", "utf8"] if os.name == "nt" else [sys.executable]
PLAN = [{"name": "block", "level": "L0", "description": "One solid rectangular block, 80 mm X by 60 mm Y by 20 mm Z, centered in X/Y with its bottom on z=0."}]
SCAD = "```openscad\n// PARAMS\n// HELPERS\n// PART\nmodule block() { translate([-40,-30,0]) cube([80,60,20]); }\n// PLACE\nblock();\n```"


def full_answer(system, packet):
    """Fixed answers for the paint and motion stages, keyed by their system prompts."""
    material = {"color": "#c83c28", "material": "painted", "roughness": 0.5, "metalness": 0.0,
                "clearcoat": 0.1, "wear": 0.1, "dirt": 0.05, "emission": 0.0}
    if "extract a complete, detailed material library" in system:
        return fenced({"materials": [{"id": "m1", "name": "red painted block", **material, "where": "whole block"}]})
    if "material assignment" in system:
        return fenced({"parts": [{"name": "block", "materialId": "m1"}]})
    if "sub-part colour pass" in system:
        return fenced({"modules": []})
    if "paint-alignment pass" in system:
        return fenced({"parts": [{"name": "block", **material, "note": "matches the reference"}]})
    if any(k in system for k in ("mechanical-articulation planner", "articulation author", "motion-plan repair pass")):
        # One rigid static block: exercises the USD/URDF exporters without joints.
        return json.dumps({"version": 1, "name": "smoke_block", "rootLink": "block_link", "fixedBase": True,
                           "metersPerUnit": 0.001, "defaultCollision": "convexHull", "selfCollision": False,
                           "links": [{"name": "block_link", "parts": ["block"], "rigidBody": "dynamic", "mass": 0.5}],
                           "joints": []})
    return None


def fenced(value):
    return "```json\n" + json.dumps(value) + "\n```"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openscad", required=True)
    parser.add_argument("--blender", required=True)
    parser.add_argument("--full", action="store_true", help="Also run paint and motion (with a reference PNG)")
    parser.add_argument("--keep-going", type=Path, help="Dump unknown requests here instead of failing at once")
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="procedura-native-smoke-")) / "project with spaces"
    root.mkdir()
    for name in ("mcp", "src", "prompts", "lib", "vendor", "scripts", "node_modules", ".agents"):
        shutil.copytree(ROOT / name, root / name, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("AGENTS.md", "CLAUDE.md", "README.md", "package.json", "bun.lock", "bunfig.toml", "tsconfig.json"):
        shutil.copy2(ROOT / name, root / name)
    print("Smoke checkout:", root, flush=True)
    subprocess.run([*PY, "mcp/setup.py", "--agent", "both", "--openscad", args.openscad, "--blender", args.blender], cwd=root, check=True)
    # Simulate a downloaded installer read from stdin, without downloads.
    if os.name != "nt":  # the bash installer is POSIX-only
        installer = (ROOT / "scripts/install-mcp.sh").read_text()
        for _ in range(2):
            subprocess.run(["bash", "-s", "--", "--dir", str(root), "--agent", "both", "--no-deps"],
                           cwd=root.parent, input=installer, text=True, check=True)
        subprocess.run(["bash", "scripts/install-mcp.sh", "--agent", "both", "--check"], cwd=root, check=True)
    if args.full:
        from PIL import Image, ImageDraw
        ref = root / "ref.png"
        image = Image.new("RGB", (512, 512), "white")
        ImageDraw.Draw(image).polygon([(100, 300), (300, 380), (420, 300), (220, 230)], fill=(200, 60, 40))
        image.save(ref)
        mode = ["--ref", str(ref), "--no-assembly"]
    else:
        mode = ["--text-only", "--no-motion", "--no-paint", "--no-assembly"]
    subprocess.run([*PY, "mcp/workflow.py", "new", "smoke_block", "--brief", PLAN[0]["description"], *mode], cwd=root, check=True)
    run = root / "outputs/mcp/smoke_block"
    # A normal client may save an approval after new() freezes the run. That
    # must not invalidate the pipeline; edits to MCP/hooks remain frozen.
    settings = root / ".claude/settings.local.json"
    approved = json.loads(settings.read_text())
    approved["permissions"] = {"allow": ["Bash(python3 mcp/workflow.py run)"]}
    settings.write_text(json.dumps(approved, indent=2) + "\n")
    server = subprocess.Popen([*PY, "mcp/server.py"], cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    sequence = 0

    def rpc(method, params):
        nonlocal sequence
        sequence += 1
        server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": sequence, "method": method, "params": params}) + "\n")
        server.stdin.flush()
        response = json.loads(server.stdout.readline())
        if "error" in response:
            raise RuntimeError(response["error"])
        result = response["result"]
        if result.get("isError"):
            raise RuntimeError(result)
        return result

    rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "native-fixture", "version": "1"}})
    log = (root / "worker-operator.log").open("w")
    worker = subprocess.Popen([*PY, "mcp/workflow.py", "run"], cwd=root, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.time() + 600
    answered = set()
    image_count = 0
    try:
        while worker.poll() is None and time.time() < deadline:
            if not (run / ".cx/worker.json").exists():
                time.sleep(0.1)
                continue
            result = rpc("tools/call", {"name": "next_request", "arguments": {"wait_seconds": 1}})
            metadata = json.loads(result["content"][0]["text"])
            if metadata.get("status") != "generation_requested":
                time.sleep(0.1)
                continue
            request_id = metadata["request_id"]
            if request_id in answered:
                raise RuntimeError("Fixture saw a duplicate pending response")
            image_count += sum(p["type"] == "image" for p in result["content"])
            while metadata["next_cursor"] is not None:
                time.sleep(3.1)
                result = rpc("tools/call", {"name": "next_request", "arguments": {"request_id": request_id, "cursor": metadata["next_cursor"], "wait_seconds": 0}})
                metadata = json.loads(result["content"][0]["text"])
                image_count += sum(p["type"] == "image" for p in result["content"])
            packet = json.loads((run / ".cx/calls" / request_id / "request.json").read_text())
            system = "\n".join(p["text"] for p in packet["system"])
            if "build-plan reviewer" in system:
                answer = json.dumps({"ok": True, "notes": "Fixture is one rectangular block; plan is complete.", "plan": PLAN})
            elif "// PARAMS" in system and "// PART" in system:
                answer = SCAD
            elif "structured diagnosis" in system:
                answer = "SUMMARY: The fixture matches the specified rectangular block.\n\nISSUES: (none — current build matches the text within tolerance)"
            elif "build plan" in system or "build-plan" in system:
                answer = json.dumps(PLAN)
            else:
                answer = full_answer(system, packet) if args.full else None
                if answer is None:
                    if args.keep_going:
                        args.keep_going.mkdir(parents=True, exist_ok=True)
                        (args.keep_going / (request_id + ".json")).write_text(json.dumps(packet, indent=2))
                    raise RuntimeError("Unexpected fixture request: " + system[:300])
            rpc("tools/call", {"name": "submit_artifact", "arguments": {"request_id": request_id, "artifact_text": answer}})
            answered.add(request_id)
            print("Fixture submitted", request_id, flush=True)
        if worker.poll() is None:
            raise RuntimeError("Native fixture exceeded 600 seconds")
        if worker.returncode:
            raise RuntimeError((run / ".cx/pipeline.log").read_text()[-6000:] + (root / "worker-operator.log").read_text()[-2000:])
        finished = subprocess.run([*PY, "mcp/workflow.py", "finish"], cwd=root, capture_output=True, text=True, check=True)
        summary = json.loads(finished.stdout)
        assert summary["parts_generated"] == summary["parts_planned"] == 1, summary
        assert summary["refine_verdict"] == "ok", summary
        if args.full:
            assert summary["paint_ok"] is True and summary["motion_export_ok"] is True, summary
        assert summary["verified"] is True, summary
        if args.full:
            # Game export of the painted run: one block, no grip module, so the
            # origin falls back to the bounding box centre.
            subprocess.run([args.blender, "--background", "--factory-startup", "--python",
                            "scripts/export_game_glb.py", "--", "--run", str(run)],
                           cwd=root, check=True, timeout=600)
            game = json.loads((run / "game/game_export.json").read_text())
            assert (run / "game" / game["glb"]).exists(), game
            assert game["origin_from"] == "bounding box centre" and game["tris"] > 0, game
        assert len(answered) >= 4 and image_count >= (1 if args.full else 7), (len(answered), image_count)
        evidence = {"checkout": str(root), "requests": len(answered), "images": image_count, "completion": summary}
        (root / "smoke-report.json").write_text(json.dumps(evidence, indent=2) + "\n")
        print(json.dumps(evidence, indent=2), flush=True)
    finally:
        if worker.poll() is None:
            # Let the Python launcher stop its separate Bun process group too.
            worker.send_signal(signal.SIGINT) if os.name != "nt" else worker.terminate()
            worker.wait(timeout=15)
        server.terminate()
        server.wait(timeout=10)
        log.close()


if __name__ == "__main__":
    main()
