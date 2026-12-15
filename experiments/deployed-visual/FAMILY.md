# GO family: what can be checked after reimport?

**All nine declared member/LOD pairs rendered from copied ImportedData: 18 full-size flank PNGs, zero Cities2 launches.** This is coverage of the four pinned GO train members, not a test of every installed asset. [Capture index, timing and four refusals](evidence/family/family.json). Each row below links to the receipts and **both** PNGs; counts are vertices / triangles.

| Pinned member | LOD0 | LOD1 | LOD2 | First refusal (no PNG) |
|---|---:|---:|---:|---|
| GOMP36PH (front engine) | [2378 / 1770](evidence/family/GOMP36PH/lod0) | [1197 / 619](evidence/family/GOMP36PH/lod1) | [580 / 300](evidence/family/GOMP36PH/lod2) | LOD3 not declared |
| GOMP36PHCoach | [1754 / 1226](evidence/family/GOMP36PHCoach/lod0) | [763 / 513](evidence/family/GOMP36PHCoach/lod1) | — | LOD2 not declared |
| GOMP36PHCab | [1754 / 1226](evidence/family/GOMP36PHCab/lod0) | [763 / 513](evidence/family/GOMP36PHCab/lod1) | — | LOD2 not declared |
| GOMP36PHBikeCoach | [1754 / 1226](evidence/family/GOMP36PHBikeCoach/lod0) | [763 / 513](evidence/family/GOMP36PHBikeCoach/lod1) | — | LOD2 not declared |

The capture took **2.6223 s** inside one Python process, including both PNG writes per state and four undeclared-LOD probes (`evidence/family/family.json`). There was no change to geometry decoding, texture decoding, sampling or camera. `deployed.py` now selects the vehicle by an explicit name → (CID, class) pin, checks the vehicle and render prefabs, and records the ordered render CIDs from the base prefab's active LOD declaration. `family.py` renders that chain, not a glob of geometry files. The receipt for each state contains the file/CID/hashes actually sampled. Ordinary and bike coach geometry bytes are **identical at each corresponding LOD**, yet their geometry CIDs, bound base textures and rendered RGB differ. Vertex counts, filenames and geometry hashes alone do not identify a livery (`tests_offline.py`, `FamilyChecks`).

## Recheck a new snapshot (Git Bash from this checkout)

Take the copy **after** the import is finished. The engine's prefabs are in `ImportedData/GOMP36PH/` but its blobs are loose in `ImportedData/`; copying just the prefab directory cannot resolve them. Each other member is a self-contained directory. The following writes only under this experiment's ignored `local/`. `diff`/`cmp` verify that the copy matches its sources; nothing starts or connects to the game. Requires the same Python packages and meshoptimizer DLL as [the coach probe](README.md#rerun-git-bash-from-this-worktrees-root).

```bash
(
  set -eu
  E=experiments/deployed-visual
  I="$(cygpath "$CSII_USERDATAPATH")/ImportedData"
  mkdir -p "$E/local"; W=$(mktemp -d "$E/local/go.XXXXXX")
  S="$W/snapshot"; mkdir -p "$S/engine" "$W/user"
  cp -r -- "$I/GOMP36PH" "$S/engine/"; diff -qr -- "$I/GOMP36PH" "$S/engine/GOMP36PH"
  for f in "$I"/GOMP36PH_*.{Geometry,Geometry.cid,Surface,Surface.cid,Texture,Texture.cid}; do
    [ -f "$f" ] || continue
    cp -- "$f" "$S/engine/"; cmp -- "$f" "$S/engine/$(basename "$f")"
  done
  for name in gomp36ph_coach gomp36ph_cab gomp36ph_bikecoach; do
    cp -r -- "$I/$name" "$S/"; diff -qr -- "$I/$name" "$S/$name"
  done
  export CSII_INSTALLATIONPATH="$(cygpath -aw "$W/not-installed")"
  export CSII_USERDATAPATH="$(cygpath -aw "$W/user")" CS2_BRIDGE_BASE=http://127.0.0.1:9
  echo "Results: $W/check/family.json"
  python -B "$E/family.py" --snapshot "$S" --out "$W/check" --against "$E/evidence/family"
)
```

- **0:** both raw RGB hashes match for every declared state (or a capture only, if `--against` was omitted). Read the separate `changed_inputs` list even on 0. Identical pixels do **not** establish a successful reimport. The old coach's two LODs still reproduce the original receipts; its measured LOD0 is the known mirrored case, **not the desired golden**.
- **2:** same-state pixels changed. Compare the new and prior `<member>/lodN/{right,left}.png` and the two receipts. A change to the intended orientation should trigger this exit; it still needs visual judgment. For a single pair, e.g. `python -B "$E/deployed.py" --asset GOMP36PH --root "$S/engine" --lod 2 --out "$W/engine2" --against "$E/evidence/family/GOMP36PH/lod2/receipt.json"`.
- **1:** missing/wrong CID, invalid or unsupported data, incompatible reference, failed control, or a different set of declared states. A missing LOD is **not** an improvement. Read `errors` and individual `refused` entries in `family.json`. A malformed/incomplete prior family index is refused on stderr before capture; a failed base receipt leaves that member's secondary coverage unknown. If the importer minted another vehicle CID, reconcile it with the import record before changing a pin. The tool verifies the four **pinned** identities inside the supplied snapshot; it cannot tell whether a separate import elsewhere superseded them or whether the engine loaded these bytes.

**Controls:** `python -B experiments/deployed-visual/tests_offline.py` checks the saved 18 images against their raw RGB and PNG hashes without game paths. To exercise real negative mutations, set `CS1CRP_GO_TEST_SNAPSHOT` to the absolute path of a **copy of the measured pre-reimport snapshot under `local/`**, then run the same isolated test. It makes a second disposable copy, swaps ordinary-coach base-colour bytes into the bike coach without changing any CID (only its two LODs change; exit 2), refuses a cross-member reference, and removes the engine's LOD2 declaration while leaving its loose files present (missing state; exit 1). The tests mock subprocess, HTTP and socket connect. Use `family.py --against` rather than the pre-reimport mutation fixture on new imports.

**Limit:** unlit CPU projections of static bind poses with one bound near-opaque base colour. No full material/shader, automatic camera LOD, car layout, animation, registration or visual approval is implied. Nothing here edits an asset or replaces an engine check for those questions.
