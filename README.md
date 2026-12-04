<div align="center">

<img src="assets/wordmark.png" alt="Procedura" width="360">

<h1>Build editable 3D models</h1>

<p>
<a href="https://spatiaos.github.io/projects/procedura/"><img src="https://img.shields.io/badge/Project-Page-0071e3?style=flat-square" alt="Project page"></a>
&nbsp;
<a href="https://spatiaos.github.io/projects/procedura/assets/procedura.pdf"><img src="https://img.shields.io/badge/Paper-PDF-0071e3?style=flat-square" alt="Paper (PDF)"></a>
</p>

<img src="assets/teaser.jpg" alt="3D models made with Procedura, shown with their parts and colors">

</div>

**Procedura** turns text or a reference image into a 3D model you can edit.
It builds one part at a time, checks and improves the shape, adds materials,
and exports files for moving parts.

**Run it inside Codex or Claude Code through MCP.** It uses the model in your
current session. You do not need a separate model API key. Your agent's usual
usage limits and billing apply.

## Windows fork

> This is a fork of [SpatiaOS/Procedura](https://github.com/SpatiaOS/Procedura)
> that runs on **native Windows** (no WSL). The original project, paper and
> design belong to the Procedura authors. This fork adds the Windows port and a
> game-ready export on the `windows-port` branch.

### What changed

- **File locks:** `fcntl` locks fall back to `msvcrt` byte locks
  (`mcp/workflow.py`, `mcp/bridge.py`).
- **Process control:** the pipeline starts in its own process group
  (`CREATE_NEW_PROCESS_GROUP`) and stops with `taskkill /T /F`.
- **Text encoding:** every Python process runs in UTF-8 mode (`-X utf8`,
  `PYTHONUTF8=1`), so the default `cp949`/`cp1252` console codecs do not break.
- **Line endings:** `.gitattributes` keeps LF on every OS, because the engine lock
  hashes LF bytes. A plain `git clone` works on Windows.
- **Paths:** generated MCP and hook configs use forward-slash paths. Setup finds
  `bun.exe` and `python.exe`, and adds the `python3.exe` the engine starts.
- **Hook:** the PreToolUse hook accepts `python.exe` and `python3.exe`.
- **Installer:** `scripts/install-mcp.ps1` is the Windows counterpart of
  `install-mcp.sh`.
- **Blender 5:** the PBR preview's compositing (bloom, vignette) uses the
  Blender 5 compositor node group. Before, it was skipped on Blender 5.
- **Game export:** finished runs can be exported as a game-ready `.glb` (see
  below).
- **Tests:** `mcp/tests/native_smoke.py --full` also runs paint, motion and the
  game export with fixture answers. `mcp/tests/test_export_game.py` checks the
  game export. The POSIX installer steps are skipped on Windows.
- **Engine:** refine keeps covering layers solid, and paint keeps tonal colours
  under light (commit `b99553a`; `mcp/engine.lock.json` is regenerated).

### Windows setup

You need Git, Windows 10/11 and [winget](https://learn.microsoft.com/windows/package-manager/).

```powershell
git clone -b windows-port https://github.com/lsy041015/Procedura.git
cd Procedura
powershell -ExecutionPolicy Bypass -File scripts\install-mcp.ps1 -Agent claude
```

The installer finds or installs Bun, an OpenSCAD snapshot with the Manifold
backend, Blender and uv. It then makes the Python venv in `.procedura\venv`,
runs `bun install` and registers the MCP server and hooks.

- Use `-Agent codex` or `-Agent both` for Codex.
- `-DryRun` shows what it would do and changes nothing.
- `-NoDeps` installs nothing and uses the tools it finds.
- `-OpenScad <path>` and `-Blender <path>` pick specific builds.
- `-Check` only verifies the setup.

Run the workflow with `.procedura/venv/Scripts/python mcp/workflow.py ...`
instead of `python3 mcp/workflow.py ...`.

Checks that pass on Windows 11: the Python unit tests, the Bun tests, and
`mcp/tests/native_smoke.py --full` (OpenSCAD 2026.12.02 and Blender 5.2.1).
Joint export and Isaac Sim physics checks were not tested.

### Game-ready export

Pipeline meshes are about 100k+ triangles with no UVs. A game needs fewer.
`scripts/export_game_glb.py` turns a finished run into
`outputs/mcp/<name>/game/<name>.glb`. The Procedura skill runs it after every
run.

```powershell
blender --background --factory-startup --python scripts/export_game_glb.py -- --run outputs/mcp/<name>
```

- It recompiles `final_painted.scad` with coarser circles, so flat plates stay
  exact, then decimates to about 10,000 triangles (`--tris`).
- The output is in metres, +Y up, with the front along -Z (Godot forward). The
  origin is on the grip (`trigger_guard`/`pistol_grip`/`grip`/`handle` module)
  when there is one; otherwise use `--anchor X Y Z`.
- `game_export.json` reports the triangle count and the shape deviation from
  the full-resolution model, in mm.
- Options:
  - `--bake 1024`: one material with baked colour, metal/roughness and normal
    textures, so the preview's wear and dirt survive.
  - `--merge-materials 0.06`: merges near-identical materials.
  - `--collision convex|trimesh`: adds a node Godot imports as a collision shape.
  - `--suffix _baked`: writes a variant next to the default.
- Godot generates LODs on import, so the exporter builds none.
- `scripts/render_game_glb.py` renders the `.glb` with the pipeline's preview
  look.

<img src="docs/windows-port/game_glb_compare.jpg" alt="M416 and shotgun: pipeline output, the 10k-triangle game glb, and the baked game glb, all rendered with the same studio lighting">

### Models made on Windows

A steampunk M416 rifle from a text brief. 24 of 24 parts built, and the final
mesh is one connected body:

<img src="docs/windows-port/m416_steampunk.jpg" alt="Steampunk M416 rifle: painted isometric, right and front views, and an ambient-occlusion geometry view">

A steampunk double-barrel shotgun from a text brief. 21 of 21 parts built, and
the final mesh is one connected body:

<img src="docs/windows-port/shotgun_steampunk.jpg" alt="Steampunk double-barrel shotgun: painted isometric, right and front views, and an ambient-occlusion geometry view">

## News

- **2026-10-20 — MCP release.** Run Procedura inside Codex or Claude Code with
  the model in your current session. See the [setup guide](docs/mcp.md).

## Quick start

You need Git, curl, Python 3.11+ with `venv` support, and Codex or Claude Code.
Sign in to your agent before you start.

The setup script supports Linux x86_64. It installs Bun, OpenSCAD, Blender,
and the Python packages. See the [MCP guide](docs/mcp.md#quick-setup) for other
platforms and setup options.

### 1. Install

```bash
curl -fsSL https://raw.githubusercontent.com/SpatiaOS/Procedura/main/scripts/install-mcp.sh \
  | bash -s -- --agent both
```

This installs into `~/.local/share/Procedura` and sets up both agents.
Use `--agent codex` or `--agent claude` to set up just one.

For an existing clone, run this from its folder:

```bash
bash scripts/install-mcp.sh --agent both
```

### 2. Open your agent

```bash
cd ~/.local/share/Procedura
codex
```

Run `claude` instead of `codex` for Claude Code. If you used a clone, open the
agent from that folder instead.

Choose your model and reasoning effort in the agent. Follow its project and MCP
trust prompts. Restart the agent if it was open during setup.

### 3. Ask for a model

Describe what you want and give the path to a PNG image:

> Use Procedura to build the rover in `/absolute/path/rover.png`. Run the full
> pipeline. Show me the preview, output files, and any warnings or failed checks.

You can also use `$procedura` in Codex or `/procedura` in Claude Code.
Keep the session open until the run ends. Large models can take hours.

For a model without an image, ask for a text-only run. You can also ask the agent
to make a reference image if it has a built-in image tool.

## Output files

Find your files in `outputs/mcp/<run_name>/` inside the project folder.

| File | What it contains |
| --- | --- |
| `final.scad` | Source code you can edit in OpenSCAD |
| `final.obj` | The 3D mesh |
| `final_painted.*` | The model with materials |
| `preview_final/`, `preview_painted/` | Preview images |
| `motion/` | USD and URDF files for moving parts, plus motion test results |
| `.cx/completion.json` | Run result, warnings, and a list of output files |

The final report lists any failed or skipped steps. Check the previews and the
report to see what the run produced.

## Good to know

- **Best at hard-surface objects.** Procedura builds models from boolean
  primitives, so machines, tools and props come out well. Soft organic shapes
  such as people, animals and faces come out blocky.

- **Physics checks need Isaac Sim.** Install it separately. If it is missing,
  the report says that these checks did not run.
- **Use one case per project folder.** To run cases at once, use a separate clone
  and agent session for each case.
- **Keep files and settings unchanged during a run.** See the
  [recovery guide](docs/mcp.md#outputs-recovery-and-troubleshooting) if a run stops.

## Guides

- [MCP guide](docs/mcp.md): setup, text-only models, and help with failed runs.
- [API guide](docs/api.md): use a model API key, run batches, or repeat a stage.
- [Studio](web/README.md): run the web app. It uses the API setup.

## Credits

The code that connects to models uses design ideas from
[opencode](https://github.com/anomalyco/opencode) and
[openclaw](https://github.com/openclaw/openclaw). Both projects use the MIT license.

## License

MIT. See [LICENSE](LICENSE). OpenSCAD and Blender are separate tools with GPL
licenses.
