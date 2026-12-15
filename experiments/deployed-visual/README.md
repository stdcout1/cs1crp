# Deployed coach flank check — no `Cities2.exe` invocation

**Follow-up:** [GO family coverage and post-reimport recipe](FAMILY.md) — four pinned members, nine declared LOD states, two flanks per state. The measurements are not desired goldens.

**Pre-repair result** (for the subsequent correction see [cold-load evidence](../../docs/LOGO-ACCEPTANCE.md#6-cold-load-evidence)): a copy of `ImportedData/gomp36ph_coach` produces the **O disc on the left** on both sides of the LOD0 coach; the separately rendered `ProjectFiles/GOMP36PHCoach` at `e593b86` puts it on the **right**. The difference is in the imported UVs, not an atlas substituted from source. Open **[the three-way comparison](evidence/compare.png)**: columns are eyes at +X / −X, rows are deployed, authored control, and a disposable deployed-UV mutation. [Full right](evidence/lod0/right.png) · [full left](evidence/lod0/left.png). For independent visual context, the *prior*, not newly captured, `out/live/logo-crop.png` and `logo-crop-other.png` show the O disc on the left too. They were **not** rasterizer inputs, camera ground truth, or same-run engine validation.

**Cost and use:** one fresh Python process produced **both** 1200×288 PNGs in **0.4194 s wall** (LOD0) or **0.3909 s** (explicit LOD1), zero game time. Repeat from another directory: **0.4550 s**, both raw RGB hashes unchanged. These are individual observations with a warm file cache, not a launch-time forecast. [`evidence/probe.json:3–14`](evidence/probe.json) records process wall time; [`evidence/lod0/receipt.json:69–95`](evidence/lod0/receipt.json) records in-process time including both PNG writes (0.2617 s), decoded pixel counts and versions. Use the check after import, before spending a session on a question only the engine can answer. **The committed reference records the defect.** A flip to the intended orientation *should* fail this reference; review it before replacing anything.

## Rerun (Git Bash, from this worktree's root)

Requires Python (recorded: 3.11.9), numpy 2.4.6, Pillow 10.1.0 with BC7 decoder, zstandard 0.26.0, and a compatible meshoptimizer decoder (`--meshopt PATH`; default is Blender 5.3's installed DLL; SHA-256 in each receipt). No Blender process, Steam, mod, bridge, save, start/stop command or writes to ImportedData. New output folders are required; put them under `local/` in this experiment. The seed isn't shipped here.

```bash
E=experiments/deployed-visual
mkdir -p "$E/local"; W=$(mktemp -d "$E/local/run.XXXXXX")
SRC="$(cygpath "$CSII_USERDATAPATH")/ImportedData/gomp36ph_coach"
cp -r "$SRC" "$W/seed" && diff -qr "$SRC" "$W/seed"  # read-only original
(
  mkdir -p "$W/user"
  export CSII_INSTALLATIONPATH="$(cygpath -aw "$W/not-installed")" CSII_USERDATAPATH="$(cygpath -aw "$W/user")" CS2_BRIDGE_BASE=http://127.0.0.1:9
  python -B "$E/deployed.py" --root "$W/seed" --out "$W/zero" --against "$E/evidence/lod0/receipt.json"
  python -B "$E/deployed.py" --root "$W/seed" --lod 1 --out "$W/one" --against "$E/evidence/lod1/receipt.json"
  # Real parser + controls on independent temporary copies; optional source comparison explicitly separate:
  python -B "$E/probe.py" --root "$W/seed" --out "$W/controls" --authored-control ProjectFiles/GOMP36PHCoach
  python -B "$E/tests_offline.py"      # isolated unittest; mocks boot, Popen, HTTP and socket connect
)
```

`deployed.py`: exit **0** = rendered (or same-state raw RGB pair equal, if `--against` given); **1** = unsupported/unresolved input, state mismatch, or invalid output path; **2** = valid same-state pair but the picture changed. An equal pixel hash is **not** an assertion that *all fields or inputs* match, nor that the livery is correct. Input changes are listed separately. `probe.py` expects the negative cases to refuse/change. It exits nonzero if a control misbehaves. Don't compare LOD1 at a synthetic close camera to an in-game camera's automatic LOD selection.

## What was actually sampled?

- **Identity and provenance:** `deployed.py` (`Seed.get`, `load`) starts from the pinned *vehicle* CID and active class/name, checks one identity-transform base mesh, resolves its `m_Mesh` render prefab, optionally follows its `m_LodMeshes`, then `m_GeometryAsset` and `m_SurfaceAssets`. It indexes **unique sidecars inside the specified seed**; the hex suffix in the *filename* is not the CID. Each positive receipt lists the relative path, CID, byte count, data and sidecar SHA-256 of **every sampled input**. LOD0: vehicle `e7f302ba…` → render `fdf9a966…` → geometry `3eccf354…`, surface `abe75a94…`; **1,754 vertices / 1,226 triangles**. LOD1: secondary render `7cb6f7f4…`, geometry `78f43c9e…`, surface `22bca976…`; **763 / 513** ([LOD0 receipt](evidence/lod0/receipt.json), [LOD1 receipt](evidence/lod1/receipt.json)).
- **Geometry:** v1, one mesh/submesh, file flags 3. Read submesh/index counts; zstd-decompress then meshopt-decode the actual index stream and attributes (position float3 and `TexCoord0` half2, **slot 4**), require valid indices and bounds within 1 mm of that render prefab. See `deployed.py` (`decode_geometry`). This uses the earlier `cs1crp-logo-in-game/scratch_devgeo.py` decoding observation; it does not depend on that worktree.
- **Base colour:** parse the named texture table of the bound v1 non-VT `.Surface` (`deployed.py`, `surface_slots`). For `_BaseColorMap`, stored bytes `0d ff 4b 3b 69 94 85 b5 e5 69 3c 43 c6 85 d8 36` give sidecar `d0ffb4b39649585b5e96c3346c588d63` (low nibble first in each byte). Both LODs bind it, even though their surface slot **orders differ**. Read the v5 texture header **and** the four-byte `-1` uncompressed marker: mip 0 starts at byte **18**, size **1,048,576**, 1024² BC7-sRGB (`108`), 11 mip lengths validated; alpha minimum 254. Decode to RGB with Pillow (`deployed.py`, `decode_base`). The renderer doesn't open, search for, or fall back to an authored atlas. Other named slots are reported, not shaded.
- **Projection:** unlit, two-sided, orthographic, nearest depth, nearest clamped mip 0 (`deployed.py`, `flank`); +Y up, eye at +X with +Z screen-right or eye at −X with −Z screen-right. Map native texture row 0 to V=0. Frontmost triangles win, not draw order. The synthetic asymmetric two-flank test in `tests_offline.py` checks camera handedness, V and depth independently of the coach.
- **Separate frame/atlas calibration:** source-only FBX+PNG through the *same* camera (`probe.py:82–120`). Convert cm→m and reflect FBX X before projection, **not** the output pixels. Out of 1,754 deployed `(X,Y,Z,U,V)` tuples rounded to 3 decimals, 1,402 match a source tuple with X reflected, only 8 with no reflection, 0 with either Z reflection. At +X the deployed emblem U moves `.660645 → .181519` with increasing Z; on the corresponding authored side it moves `.18151 → .66077`. At −X the directions swap again. Native BC7 mip-0 vs authored atlas mean absolute difference is **0.04363** RGB levels (out of 255) with native rows reversed to PNG order, **62.0501** without. This agreement calibrates orientation; it is *not* how deployed pixels are produced. Exact source hashes and both flank measurements: [probe.json:78–111](evidence/probe.json).

The version-specific parsing was cross-checked offline with `ilspycmd -t Colossal.IO.AssetDatabase.GeometryAsset "$CSII_MANAGEDPATH/Colossal.IO.AssetDatabase.dll"` (`MeshInfoHeader`, `SubMeshInfo`, `DecompressIndexData`, `DecompressAttributeData`); same command for `Colossal.IO.AssetDatabase.TextureAsset` (`LoadData`: read `Int32`, only decompress when it is not `-1`); and `ilspycmd -t UnityEngine.Experimental.Rendering.GraphicsFormat "$CSII_MANAGEDPATH/UnityEngine.CoreModule.dll"` (`RGBA_BC7_SRGB = 108`, `RGBA_BC7_UNorm = 109`). No assembled/decompiled game code or source asset is checked in.

## Falsifications, not just successful pictures

| Change (temporary copies, genuine loaders, fresh CLI processes) | Observed result |
|---|---|
| Same bound bytes, moved to another directory | Same RGB both sides; exit 0 |
| Same pinned sidecar but vehicle content says a different name | Wrong vehicle identity; exit 1, no picture |
| Rebind `_BaseColorMap` to the actual available `_MaskMap` CID, leave the valid base texture present | Refuses linear format (109 instead of 108), not filename fallback; exit 1 |
| Keep geometry CID but give it zero bytes / replace it with LOD1 | Empty / render count mismatch `763 vertices, 1539 indices`; exit 1 |
| Declare LOD2 / use LOD0 reference for LOD1 | Not declared / state mismatch; exit 1 |
| Negate U about the **isolated emblem island's center** in a disposable LOD0 `.Geometry`, then re-encode the slot-4 stream/length, keep sidecars and every other sampled file | **8** vertices on four faces; reread yields identical positions, indices and native texture, exactly requested UVs. Both RGB checks **fail, exit 2**; **1,331** changed pixels per flank, inclusive bbox `[565,122]–[634,154]`, only at the logo. The O is now on the right. |

Controls: `probe.py:123–183`; [status, error text and timings](evidence/probe.json), [mutated file hash and `changed_inputs`](evidence/mirror/receipt.json). The temporary mutation is neither a deployment nor a proposed fix. The original seed's selected files and sidecars match before/after hashes (`all_root_inputs_byte_identical_after`).

**Scope:** these are surrogate pixels of **deployed on-disk**, single-mesh, static bind-pose geometry and its bound base colour. Not proof the running engine registered this snapshot, chose this LOD, assembled or animated a train, applied material masks/shaders, displayed text at distance, or even loaded a city. Beyond the four [measured GO members](FAMILY.md), no support is claimed for other vehicles, multi-material meshes, transparent/VT assets or other blob versions. This lane does not change the GO asset, deploy anything, or test a playset. A warm engine screenshot from the supervisor's already-authorized session is the place to check actual shading and in-sim state, not a prerequisite for this regression probe.
