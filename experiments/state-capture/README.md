# One placed vehicle, two isolated game renders

This experiment captures **two parked/static exterior views** in the *loaded* `CS1CRP Test City`. The verifier can check their **silhouettes**, not certify their colour, livery or rig. It exports offscreen pixels of one exact placed entity, not a monitor crop, preview icon, moving consist, numerical LOD sweep, or a `-nographics` renderer. The **mod** does not place or select anything and has no HTTP service, save, settings persistence, or launch command. The optional `parked.py` driver handles placement and cleanup through the existing local bridge. Use a normal unattended GPU session. The mod does not register its system unless explicitly opted in.

## One command from a running fixture (lock owner only)

Run from the shell/process that owns the existing game lease (or a descendant). The only `Cities2.exe` must already be in the pinned `CS1CRP Test City`, with the capture mod opted in for **this** PID and the bridge listening on `127.0.0.1:8787`. No launch, save, lock acquisition, import or deployment is part of the command. For example, if the held lane is `wave-vehicle-proof`:

```powershell
python experiments/state-capture/parked.py --pid (Get-Process Cities2).Id --lane wave-vehicle-proof --prefab GOMP36PHCoach
```

Repeat `--prefab` for each requested fixture vehicle. `--preset detail-2048` selects the native letter-inspection pair; omit it for `default-512`. Add `--stale-negative` to first request the exact index with `version+10000` for **each** subject; the control needs the specific stale-entity refusal and zero PNGs. Default helpers: this repo's `tools/`. Use `python tools/testcity.py boot --wait --state-capture` for the single-launch opt-in before this step. Run from a trusted checkout only.

The driver compares the caller's live lease, game PID/start time, current opt-in marker and loaded `SaveGameMetadata:c51c00000000000000000000000000a1` before and after placement, queue and removal. It places one vehicle at **(158,600,204), yaw 0, `snapToTerrain=false`**; it checks the returned exact `entity:version` with `/object/list` and removes only that pair. This is a suspended model stage, not rail, movement or rig evidence.

The command prints the path to `manifest.json` under a fresh `out/state-capture/parked-<UUID>/`, or use `--out <new-directory>`; an existing directory is refused. `plan.json` declares all subjects and both state IDs up front. `events.jsonl` records the guards, requests, replies and failed operations. For each subject, `positive` in the manifest points to its timestamp-preserving run archive (four PNGs, intent, claim and receipt); `NN/positive-verify.json` records the verifier result. Failed/partial archives are **not** positives. Exit codes:

* **0** — every requested subject has both states, verified against its independent **silhouette** reference, and cleanup was confirmed. Never a livery verdict.
* **2** — the batch is complete and cleaned, but at least one pair needs human review (including every `detail-2048` pair).
* **1** — failure, not review: e.g. missing subject/state, failed isolation, lost lease/world, timeout, bad negative or unconfirmed cleanup. A lost guard suppresses **all** further mutations, even cleanup. If placement has an ambiguous reply or cleanup is unconfirmed, inspect the journal before retrying; never remove by prefab name. Do not change city or permit another writer while running.

## Manual warm run for an already-placed entity (supervisor/game-lock holder only)

1. Build `experiments/state-capture/Cs1crpStateCapture.csproj` with `cs2_build`; check the deployed DLL. Boot the **pinned** save with the existing test-city harness, adding `-cs1crpStateCapture` to that launch only (or set `CS1CRP_STATE_CAPTURE=1` in that process's inherited environment). No permanent launch options. `Game.SceneFlow/GameManager.cs:476-485` consumes `runOnce.txt` and merges its tokens into `GameManager.instance.cmdLine`. `Logs/Cs1crpStateCapture.log`: `Opted in; awaiting a fresh PID-bound request ...`.
2. After **world ready**, use the existing placement workflow once. Keep the returned `prefab` string, `entity` index, **`version`**, and game PID. Leave the parked subject still. No name-only lookup, guessing an index, or reusing an index from a previous load. Commands from this worktree:

   ```powershell
   $tool = 'experiments/state-capture/capture.py'
   # $placed = unwrapped successful placement result (prefab / entity / version); NOT the request.
   $run = python $tool queue --prefab $placed.prefab --entity "$($placed.entity):$($placed.version)" --pid (Get-Process Cities2).Id
   if ($LASTEXITCODE -ne 0) { throw 'queue failed' }
   python $tool verify "$run" --wait 55
   ```

   `queue` publishes the complete request exactly once using a hard link (same NTFS volume); a pending `request.json` is **not** replaced. The CLI prints `%CSII_USERDATAPATH%/Mods/Cs1crpStateCapture/runs/<new uuid>`. The caller owns the intent; only the mod can claim it and issue the game receipt in this protocol. Inspect `receipt.json` even on failure. If there's no receipt, treat it as **failed** (not “no changes”); inspect the opt-in log, PID and path. Cancel a never-claimed pending request by removing **only your own matching request.json**, on a stopped/disarmed test session. No automatic replay.
3. Archive the whole run preserving timestamps (`shutil.copytree`), plus the placement response. `capture: verified-pixels` means the four PNGs decode and agree with the receipt, **not** that they isolate the subject. Only `status: verified-silhouette` exits 0: both masks must match an independent, supervisor-reviewed reference for this prefab/profile. Unknown prefab or checking the reference's own run exits 2 (`review-required`); failed capture, malformed evidence or detected contamination exits 1. `appearance: not-judged` is deliberate even on exit 0. Inspect the two colour images separately if you need a livery verdict. Compare `finishedUtcMs-startedUtcMs` or `captureMs` to warm screenshot time, separately from cold boot/import. The 45 s deadline and 55 s verifier wait are bounds, not measured times.
4. **Live negative**: repeat `queue` with the same successful placement and PID but `--entity "$($placed.entity):$($placed.version + 1)"`. Require `receipt.status == 'failed'`, errors naming a stale entity/version, *zero PNG files*, and verifier exit 1. No need to load any other city to test refusal. The fully synthetic wrong-GUID control below tests the reader; it is not a live identity check.

## Native 2048 letter inspection (opt-in; supervisor only)

Queue a **second** request on the same parked placement after the 512 run has finished. Omit `--preset` for the existing `default-512` silhouette gate. Use the new DLL from the project in step 1 for detail:

```powershell
$tool = 'experiments/state-capture/capture.py'
$run = python $tool queue --preset detail-2048 --prefab $placed.prefab --entity "$($placed.entity):$($placed.version)" --pid (Get-Process Cities2).Id
if ($LASTEXITCODE -ne 0) { throw 'detail request not queued' }
$result = python $tool verify "$run" --wait 55
if ($LASTEXITCODE -ne 2) { throw "Expected unreviewed detail evidence, got: $result" }
$r = $result | ConvertFrom-Json
if ($r.status -ne 'review-required' -or $r.profile -ne 'stock-spike-2048-pitch12-fov10-ev14-singleLod' -or $r.width -ne 2048 -or $r.height -ne 2048) { throw 'Wrong detail capture' }
$result
```

Inspect `$run/parked-yaw-minus90.png` and `$run/parked-yaw-plus90.png` at native scale, with the corresponding `-mask.png` files. Same two views and light as 512, **not resized**: the rig allocates 2048 depth, renders colour at 2048, suppresses camera dynamic resolution for each detail render, and checks HDRP's actual dimensions for both the visible and hidden pass. `receipt.json` (schema 2) names the preset/profile; each view records output `width`/`height`, `hdrpGridWith` and `hdrpGridWithout`. Both HDRP grids must read `[2048,2048]` for detail. A stale 512 DLL cannot satisfy a detail intent. The 512 reference and its original schema-1 receipts remain valid only on their original grid.

A valid detail capture exits **2**, never 0: no reviewed 2048 reference, no automatic claim about the GO letters. Invalid evidence (including a grid mismatch) exits **1**, not 2. The [recorded cold runs](../../docs/LOGO-ACCEPTANCE.md#6-cold-load-evidence) resolved the coach badge at about 47 pixels, versus 11 in the small image. Reassess new artwork independently.

## Clean-pair review (offline, no rebuild)

The supervisor inspected the colour **and** mask for both sides of `GOMP36PHCoach` run `89e8a4f99f3b4c87b6c9bf64c4f60088`. Both ends and the full coach outline were visible with no trees. The subject was **suspended at (158,600,204)** (`snapToTerrain=false`), not standing on track. Each 512×512 matte contains 7,500 foreground pixels. `references/index.json` records that judgement and the source receipt digest; the receipt pins two raw mask PNGs. We keep **no RGB reference**. The mirrored, 11-pixel logo was **not** accepted. There is no automatic blessing or candidate-selectable reference.

PowerShell from this worktree; `$second` is the **exact, independently issued** coach run directory printed by `queue` or its timestamp-preserving archive. `verify` never queues anything:

```powershell
$tool = 'experiments/state-capture/capture.py'
$lab = 'out/asset-lab/20261214-171511'
$tree = "$lab/live-GOMP36PHCoach-1797289285313288600/positive/0ac2866e0798417a90c0ea0b60193f5f"
$source = "$lab/live-GOMP36PHCoach-1797290434451347100/positive/89e8a4f99f3b4c87b6c9bf64c4f60088"
$second = "$lab/live-GOMP36PHCoach-1797290463694241100/positive/ed07a9672e7a4c80b3b514f2dd0e0389"  # or your new run
python $tool verify "$tree"     # 1, failed-isolation (not a regression baseline)
python $tool verify "$source"   # 2, review-required (can't verify itself)
$result = python $tool verify "$second"
if ($LASTEXITCODE -ne 0) { throw "Silhouette NOT verified: $result" }
$r = $result | ConvertFrom-Json
if ($r.status -ne 'verified-silhouette' -or $r.appearance -ne 'not-judged' -or $r.visibility.sourceRunId -ne '89e8a4f99f3b4c87b6c9bf64c4f60088') { throw 'Unexpected verdict or reference' }
$result
```

* The first depth-difference run (`$tree`) took 1,657 ms according to its receipt, and passed pixel integrity, but had tree needles and cutouts. Its archived masks have 17.511% / 8.217% detached pixels and mirrored overlap (IoU) 0.5555. `fixtures/tree-occluded` keeps both **negative** masks. As a quick rejection for this enclosed coach only, require ≤2% detached from the body in each view and mirrored IoU ≥0.92; these are not general vehicle rules or positive evidence on their own.
* The decisive test is per-state against an **independent** reviewed mask on the same grid: no rescaling, shifting, or cropping. Count stray pixels outside a 1-pixel dilation of the reviewed mask and missing pixels inside a 1-pixel erosion. Require ≥0.99 precision and recall after that edge allowance for **each** view. Counts/scores are in `visibility.views`. This checks a bounded silhouette difference, not exact identity of every pixel. Damage inside an otherwise matching RGB foreground, tiny edge defects, passengers, running gear, placement and motion are not certified.

## Which pixels, LOD and light?

* Fixed two views: subject world yaw + 180° + `{-90°, +90°}`, pitch 12°, FOV 10°. Per-view `cameraYaw`, `cameraPitch`, `fov`, actual frame IDs and receipt dimensions are read back, not inferred from the requested names. A changed subject pose or camera drift between the two depth captures is an error.
* 512×512 (default) or 2048×2048 (detail) RGBA offscreen camera render. The game's `ThumbnailMaskPass` reads linear depth with/without the entity; the stock `BuildMask` requires depth delta >0.25 m **and** a depth in the subject's bounding sphere. We keep the colour and binary mask on exactly the same grid, no independent crop/recenter. No desktop capture/fallback. Accepting four distinct filenames alone would accept all-transparent renders; verifier decodes PNGs, re-counts foreground, rejects empty/tiny/edge/full-frame masks and blank foreground, compares alpha pixel-for-pixel, and requires distinct opposite colour/mask pixels. A perfectly symmetric subject can be refused as ambiguous by this deliberately conservative first test.
* `RenderingSystem.disableLodModels=true`, **not “measured LOD 0.”** `Game.Rendering/BatchDataSystem.cs:1511-1522,2550` selects `SingleLod` instead of `MultiLod`. The exact mesh/draw index is not observed. Fixed thumbnail environment: time 14.5, normalized date 0.5, sun elevation 45°, sun yaw 45° around the view, clear weather, fixed exposure EV14. `sunDirection` is the planetary override vector; `fixedExposure` is read from the HDRP camera's exposure stack. These are controlled conditions, not the city's free-running day/night. `frameWith`/`frameWithout` are distinct rendered-frame numbers, not movement states.
* The matting target is **the root vehicle only**. No assertion about independent child entities, every moving part, headlights, track adhesion, or dispatch. This is not the existing test-city rail/consist harness.

## Why not call `ThumbnailCaptureSpike.Capture(Entity)` verbatim?

Read-only evidence: installed Game.dll, 13,093,376 bytes, SHA-256 `7e90cbafeccca140f70e91fd7f57c5c4bda5c1a7797187eb01bc05f6593b2760`, devkit corpus `corpus-bc470a5dea6ca917`:

* `Game.Rendering.Thumbnails/ThumbnailCaptureSpike.cs:282-311`: exact-entity overload checks `Transform`, `PrefabRef` and prefab `ObjectGeometryData`, not “building only.” `:329-431,473-481`: waits multiple frames plus outstanding meshes without a cancellation/world token while temporarily changing tools/visibility/camera. `:389-392,440-442`: a missing mask breaks the loop and **still reaches Save**. `:717-764` crops/resizes the thumbnail, not the debug mask. `:767-775` overwrites **three** files under the user's `Thumbnails`, based on prefab name. Backing up before those awaits doesn't make an interrupted overwrite atomic.
* `Rig.cs` borrows only the synchronous framing/environment/render/depth/mask and snapshot helpers by exact name; it **never calls** `Capture`, `Compose`, or `Save`. Unknown private API fails rather than substituting a desktop frame. All local attachment names are constant; run-directory names are checked round-trip lowercase UUIDs. Paths selected by a request/prefab are not accepted. `Game.Rendering.Thumbnails/ThumbnailCaptureSpike.cs:482-519` allocates the colour target at `renderSize`, reads its pixels and builds the matte directly from the two depth buffers. `Game.Rendering.Thumbnails/ThumbnailMaskPass.cs:48-52` samples the camera's actual HDRP grid. `Game.UI/ScreenCaptureHelper.cs:93-152`: same-size camera/RenderTexture with UI/overlay suppressed; the stock helper resets some flags to defaults. We snapshot the previous UI, culling, HDRP, tool, environment and camera state. `Game.Rendering.Thumbnails/ThumbnailCaptureSpike.cs:596-704` supplies the clear-weather/volume setup.
* `Game.SceneFlow/GameManager.cs:1234-1248` passes `saveGameMetadata.id`, **not** `SaveGameData`'s GUID or the previous save's name; `:1159-1160,1073-1079` assigns the resulting context to `LoadGameSystem` *after* preload and before deserialization. `Game.Serialization/LoadGameSystem.cs:22-33` exposes that live context. Every capture update checks default world, completed `Purpose.LoadGame` in `GameMode.Game`, no load in progress, and live `context.instigatorGuid == c51c00000000000000000000000000a1`. Preload aborts/restores before replacing the world; old-PID, pre-load or >60 s old requests are refused. A request in another save cannot set up the rig. Never test this by opening an operator city.

## Offline falsification (zero game or bridge)

```bash
# Git Bash; point the child at an empty temporary sandbox, never the game's directories.
mkdir -p out/state-capture
sandbox=$(mktemp -d out/state-capture/offline-XXXXXX)
export CSII_USERDATAPATH="$(cygpath -am "$sandbox")" CSII_INSTALLATIONPATH="$(cygpath -am "$sandbox/no-install")"
export CS2_BRIDGE_BASE=http://127.0.0.1:9 CS2_BRIDGE_URL=http://127.0.0.1:9
# Standalone file-only unittest module; never discover the project's boot/integration tests.
python experiments/state-capture/test_capture.py -v
python experiments/state-capture/test_parked.py -v  # fake process, lock, world, bridge and renderer; no live calls
# Optional: retain a synthetic pass and deliberately broken runs at a fresh path.
python experiments/state-capture/test_capture.py --write-controls "$sandbox/controls"
```

The synthetic positive compares distinct generated runs with 875 and 1,125 matte pixels per pair, **not** game output. Repainting without changing a mask can pass silhouette and never proves livery. In these controls subprocess launch, HTTP requests and socket connects are patched to raise. Tests also deliberately reject stale/failed/incorrect entity receipts, wrong GUID, missing states and files, misdeclared yaw/LOD/light, empty/full-screen/edge masks, and tampered hashes. Receipts attest the mod's read-backs, not unforgeability against someone manually fabricating the entire directory.
