# Lane: orion (TTCOrionVII)

TTC Orion VII diesel bus, CS1 workshop 2520548131 -> CS2 `TTCOrionVII`
(`CarPrefab`, template `Bus03`). These are development measurements, including
superseded meshes. [Final result](../../OPTIMIZE.md): LOD1 now derives from
the main shell. In addition to the front sign, `tools/orion_maps.py` flips
the rotated rear number at pixel rows 40:74, columns 433:451. Whole-island
reflection on its own did **not** fix that number.

### The UV-handedness oracle cannot see a mirrored sign island

- **Cost now:** ~4 hours of this lane, and three wrong fixes shipped into the
  branch before a render caught it. The chain: a rect was added to "fix a
  mirrored destination sign", the tail still read backwards, I measured the
  aggregate handedness (identical before and after), measured per-face UV
  slopes (also inconclusive), swapped which island the rect named (mirrored the
  other end instead), and only a green/magenta debug atlas plus an end-view
  render settled it. Two of those steps were spent trusting `preflight`'s
  handedness output, which cannot answer the question.
- **Cause:** `tools/preflight.py:114 handedness_of()` reports a *count of
  positive/negative faces per dominant axis*, and `tools/preflight.py:380` emits
  it as `uv.handedness` — an INFO line, "lateral flank signs equal
  (informational only)". For a sign island that is a handful of faces on one end
  plane, that count is dominated by the body: measured on this asset, the `Z+`
  group has 612 non-flat faces and only 14 are positive (the rest are interior
  walls and window backings, legitimately negative). Fixing the sign moved that
  group from 14 positive / 598 negative to 63 / 549 — a real change, but there is
  no threshold at which 63/549 reads as "correct" and 14/598 as "mirrored", so
  the number cannot be turned into a pass/fail. `tools/uvaudit.py` has the right
  per-face test (`handed = sign((dp/du x dp/dv) . n)`) but it audits *flank*
  panels for the "+X and -X must be opposite" case; it has no notion of a
  text island that must read in order.
- **Fix:** make the oracle answer the question that actually comes up. Two
  options, both cheap: (a) in `tools/uvaudit.py`, add an island mode — group
  faces into UV islands, and for each island whose interior contains text-like
  artwork (or for every island above `n` faces on a face-normal axis), report
  the island's own handedness and its atlas span, so "this island is mirrored
  and that one is not" is one line per island rather than a body-wide count;
  (b) in `tools/preflight.py`, add a `mirror.sign-island` check that compares an
  island's handedness against a declared rect in the rig spec, so the spec and
  the mesh cannot disagree. Either way the check must be able to FAIL: measure
  it on this asset's `scratch/ab/norect/TTCOrionVII.fbx` (the mirrored build),
  which is the negative control that was missing.
- **Saves:** the next lane that hits a mirrored decal gets one measurement
  instead of an afternoon. It also removes a trap: the INFO line's wording
  ("informational only") invites exactly the wrong inference, because a lane
  reads it as "handedness was checked and is fine".
- **Owner:** this repository; both `tools/preflight.py` and `tools/uvaudit.py`
  live here, not in the external devkit.

### A per-corner UV reflection cannot be reviewed from its own report

- **Cost now:** one shipped regression (`c907c33` -> fixed in `c37e538`). The
  old `reflect_rect_uvs` reflected UV *corners* inside a rect about one
  rect-wide centre, and its report said `slots: 189, reflected: True,
  uCentre 0.36108` — which reads as success. The truth was that the rect
  bisected one island (41 of its 348 corners), moved it partially, and
  reflected the other island about a centre 0.011 off its own, i.e. nearly the
  identity.
- **Cause:** the report counted corners, and corners are not the unit anyone
  cares about. A corner-level tool can be 50% of the way through a repair and
  report 100% done.
- **Fix:** report per ISLAND — `{rect, islands, slots, moved:[{slots,
  uCentre, uSpanBefore}], partialIslands:[{slots, inside}]}` — and treat a
  `partialIslands` list as a hard error in the caller, not a note. Implemented
  here in `tools/blender/rig_orion.py:reflect_rect_uvs`, and pinned by
  `tests/test_port_orion.py::TestReflectionIsPerIsland`.
- **Saves:** the failure is visible in the tool's own output instead of only in
  a render. Generalises to any rect/slot repair (decals, signs, billboards).
- **Owner:** lane (this file implements it; worth lifting into a shared helper
  once a second asset needs it).

### Which end of the vehicle an atlas slot belongs to is not recorded anywhere

- **Cost now:** two wrong turns in this lane (each a full rig + render cycle,
  ~7 s each plus the reasoning time), because the atlas slot -> bus end mapping
  was assumed from the UV slope sign instead of measured.
- **Cause:** the CS1 atlas is a flat 512x512 with both destination signs in one
  top strip (`u 0.0029..0.2485` and `0.2528..0.4912`); nothing in the dump says
  which is the front. `tools/recon` carries the OBJ but no slot map.
- **Fix:** a two-minute measurement worth automating — paint each candidate
  island a distinct flat colour, render `nose` and `tail` through
  `tools/render.py`, and print which colour landed on which end. A proposed
  `tools/atlas_sides.py` could do this; the recipe is in this lane's commit message and in
  `ports/TTCOrionVII.rig.json`'s `uvFixRectsWhy` (green = the end with the rear
  window and red bumper bar; magenta = the windscreen end). Until it exists, the
  recipe is: ONE colour per island, never a directional gradient, and always
  render BOTH ends before concluding.
- **Saves:** one rig+render cycle per wrong guess, and more importantly it
  replaces a sign-based argument (which is easy to get backwards, as happened)
  with a colour in a picture.
- **Owner:** lane, if a second asset needs it.

### Measured timings, for budgeting a similar bus port

On this workstation, `TTCOrionVII`:

| step | command | measured |
| --- | --- | --- |
| rig both meshes from the CS1 dump | `blender -b --python tools/blender/rig_orion.py -- <spec>` | 2.7 s |
| render 4 views at 1280x720 | `python tools/render.py ProjectFiles/TTCOrionVII --views tail,nose,left,right --res 1280x720` | 3.8 s |
| folder checks | `python tools/preflight.py ProjectFiles/TTCOrionVII` | <1 s, PASS + 1 WARN `lod.bbox_mismatch` (19.7 units, the CS1 LOD is genuinely a smaller shell) |
| this lane's offline tests | `python -m pytest tests/test_port_orion.py -q` | 0.7 s, 23 passed |
| state-file contract | `vehicle_state.py preflight --ports ports --projectfiles ProjectFiles --name TTCOrionVII --strict` | 0 errors, 0 warnings |

The whole offline loop for this asset (re-rig + 4 views + folder checks + tests)
is ~8 s, so there is no reason to look at a single view: render both ends and
both flanks every time.

### Inherited source defect, recorded so the next lane does not chase it

The LEFT REAR wheel renders with a white grille and black vertical slats over
the rim. It is not a port defect:

- rendered from `Group_032.obj` with one neutral material and none of the port
  maps, the slats appear on the same wheel (`scratch/bakecheck/srcw4_4up.png`,
  panel 3);
- vertex and triangle counts are identical before and after the rig
  (4543 unique verts, 3375 tris — pinned by
  `tests/test_port_orion.py::TestRig::test_rig_exports_the_source_topology_unchanged`);
- the geometry is 32 single-sided body faces coplanar with that wheel's outer
  disc at atlas `u 0.959..0.992 v 0.861..0.898` (the tyre tread region), at
  radius 0.446..0.497 m from an axle whose rim is 0.220 m.

Left as authored. Fixing it means editing the CS1 author's mesh, which a port
must not do silently.
