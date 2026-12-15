# cs1crp

Read **Cities: Skylines** `.crp` packages and prepare vehicles for **Cities: Skylines II**.
Extract meshes, materials and textures, check a rig in Blender, then compare the
export with what CS2 actually imported.

[Extract a package](#extract-a-package) · [Port a vehicle](#port-a-vehicle) · [Results and limitations](docs/results/README.md) · [Format reference](CRP_FORMAT.md)

| Toronto T1 | Orion VII and MCI D4505 | Nova LFS and Enviro500 |
|:---:|:---:|:---:|
| [![T1 car and front, both sides](docs/results/cold-port-review-0.png)](docs/results/cold-port-review-0.png) | [![Both sides of the TTC Orion and GO MCI](docs/results/cold-port-review-2.png)](docs/results/cold-port-review-2.png) | [![Both sides of the TTC Nova and GO double-decker](docs/results/cold-port-review-4.png)](docs/results/cold-port-review-4.png) |

These are **parked captures from CS2**, not download links. The public repository
contains tools, port recipes, tests and review images. Bring your own package
and make sure you have permission to use it. Extracted models, Workshop textures,
game assemblies, decompiled game sources and saves are not part of the release.
The [example settings](docs/examples/ProjectFiles/) show texture sharing. Paths such as
`C:\Users\dev01` in the records are placeholders; use your own directories.

## Try it without either game

Use Python 3.10 or newer. From PowerShell:

```powershell
git clone https://github.com/stdcout1/cs1crp.git
cd cs1crp
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install pillow numpy xxhash pytest
python tools/dump.py --help
python -m pytest tests/test_tocs2_emissive.py tests/test_consist_verdict.py -q
```

Those tests use generated textures and recorded simulation samples. They check
that a neutral illumination channel does not light an entire bus and that a
stationary train cannot pass the movement check. The full integration suite
also needs local assets, exports and the pinned test fixture.

## Extract a package

For decoding, install the **.NET 9 SDK** and locate the first game's
`Cities_Data\Managed` folder. Build a local type index once per game version.
The indexer reads assembly metadata; it does not launch the game.

```powershell
$managed = 'C:\Program Files (x86)\Steam\steamapps\common\Cities_Skylines\Cities_Data\Managed'
dotnet run --project tools/typeindex -- "$managed" cs1types.json
python tools/dump.py "D:\Assets\MyVehicle.crp" --out out --json
```

Replace both paths with your own. Open `manifest.json` in the output folder
reported by the command. It ties the OBJ meshes, PNG textures and material
records to their package entries. Use those references rather than guessing
which similarly named texture belongs to a mesh. Exit code `2` means the
index was missing or at least one package failed.

See the [dump guide](docs/HOW-TO-DUMP-CS1.md) for verification, texture channels
and unsupported payloads. If you only need the index and checksums,
[`CrpPackage.from_file()` and `verify()`](tools/crp.py) use the Python standard
library and need no game install.

## Port a vehicle

A dump is **not** an importable vehicle. Wheel positions, rig roles, livery
orientation and the destination template depend on the model.

1. **Prepare the art.** Convert the material maps with [`tocs2.py`](tools/tocs2.py).
   Use the [Blender scripts](tools/blender/) and [rig manifests](ports/) as
   examples. Export each vehicle body into its own folder under `ProjectFiles/`.
2. **Inspect every level of detail.** Check both flanks and ends for mirrored
   text and missing panels. Set `BLENDER` to the executable if it is not
   detected. For an export named `MyBus`:

   ```powershell
   python tools/preflight.py ProjectFiles/MyBus
   python tools/render.py ProjectFiles/MyBus --lod 0 --views right,left,nose,tail
   python tools/render.py ProjectFiles/MyBus --lod 1 --views right,left,nose,tail
   ```

3. **Import and verify separately.** The companion
   [cs2-devkit](https://github.com/stdcout1/cs2-devkit) provides the offline
   vehicle validator, in-game bridge and Pi porting skill. Clone the right
   vehicle class, apply mesh roles before root settings, then check the
   [loaded vehicle state](docs/VEHICLE-STATE.md) after a restart. A successful
   mesh import alone cannot tell you whether a bus will serve a transport line.

> **Live test safety:** The automation is restricted to **CS1CRP Test City**.
> It requires the exact local fixture, an owned game lock and the checks in the
> [test-city guide](docs/TEST-CITY.md). If the fixture is absent, stay offline.
> Never substitute a personal save or use a last-save fallback.

## What we verified

On CS2 1.7.0f1, five ports produced six vehicle prefabs: four buses and the T1
front and car. All six were read back after a cold load. A separate GO train
test measured **40.6 m and 42.2 m** of movement over nine simulation seconds
in two runs. That was controlled movement on a test loop, not passenger service.
The Nova's bellows are rigid.

- [Screenshots, receipts and limits](docs/results/README.md) — what each check proves
- [Porting workflows](WORKFLOWS.md) — from export to state replay
- [Offline checks](docs/FAST-LOOP.md) — when to render instead of launching
- [Lessons from the five ports](OPTIMIZE.md) — the defects behind the checks
