# novabus lane — workflow notes, measured

Two geometry mistakes cost real time on `TTCNovaLFS` and are worth fixing at the tool level.
These measurements are from development on the port workstation.

## 1. A stale geometry cache made a checker agree with itself

`tools/blender/rig_nova.py` repairs livery artwork by reading each face's normal
and centre. Blender caches `poly.normal` and `poly.center` on the mesh, and
`mesh.data.transform()` invalidates them **silently** — it does not clear the
cache, it leaves the old values in place.

The rig stage calls `mesh.data.transform()` twice (once per part for `CONV`, once
for the centring shift). So the repair was matching against pre-transform
normals, in a frame where **up was still `Z`**. It found 27 "end caps" and every
one of them was a roof polygon. It then reported `capsFixed {front: 0, rear: 0}`
— a success message for fixing nothing — while the render still showed a
mirrored destination sign.

Cost: two full rebuild+render cycles spent believing a repair had run.

**Rule.** After any `transform()`, compute normals and centres from
`mesh.vertices[...].co` yourself. Never read `poly.normal` / `poly.center` across
a transform. The 6 lines of cross product are cheaper than a false pass.

Same shape as the trap already recorded in AGENTS.md (`_field()` casting a JSON
boolean to float, so "absent" and "false" became indistinguishable): *a parser
drops the value the check depends on, then the check agrees with itself.*

## 2. Deciding mirror repair granularity by trial: three builds, two wrong

The end-cap mirror needed three attempts, because the correct granularity is not
obvious from the symptom:

| granularity | result | why |
|---|---|---|
| per **face** | each letter of the destination sign unmirrored, letters left in the wrong order | the sign is ~40 faces each sampling a 13 cm atlas slice |
| per **cap** (reflect about the union of all cap `u`) | reversed islands fixed, already-correct decals dragged onto unrelated atlas | the rear cap has **16** UV islands; the union is far wider than any one island |
| per **UV island** | correct | each island maps onto itself, so a multi-face sign mirrors its letters and their order together |

The rendered symptom of the per-cap attempt — a sideways `85`, a vertical yellow
bar, half a wheel and a black wall on the tail panel — looked like "wrong atlas"
and sent the investigation at the texture, not the UVs.

**What makes this cheap to avoid.** The island census is a 20-line union-find over
shared UV *values*, and it takes 4 s to run. Printing `islands=N` next to
`faces=M` before choosing a granularity would have named the answer immediately:
278 faces / 11 islands says at once that a union-wide flip cannot be right.

**Rule.** Before repairing a UV region, count the islands in it. A repair whose
granularity is coarser than the island count will move art that was already
correct.

Measured island counts on this asset, read back off the SHIPPED
`ProjectFiles/TTCNovaLFS/TTCNovaLFS.fbx` (not off an intermediate mesh -- the
pre-pillar-fix mesh gave 278/11, which is the same defect one edit earlier):
front cap 42 faces / **2** islands, rear cap **299 faces / 16 islands**.
The early CS1 LOD1 (front 6/1, rear 8/2) was rejected. The final mesh is
derived from the main rig with `vehicle_lod.py` at 0.60. The small rear
display has a second, rotated mapping: `tools/novatex.py` flips only rows
44:70 and columns 946:962 of the colour and emission planes. Both ends
now show route 85. This is a [rigid port](../results/README.md).

## 3. The offline render is the right first instrument, but it cannot tell you about emission

`python tools/render.py` answered "is the livery mirrored", "is the red stripe
there", "are the tyres dark" and "is there a stray contact patch" in **2.9-3.5 s**
per four-view pass (1600x900, EEVEE, 12 spp), against 95-126 s for a
`testcity.py boot --wait`. Use those views on LOD1 too: the first pass on the main mesh did not
catch the lower mesh losing the red stripe.

It does **not** show emission: a lit texel and a bright texel look the same in an
EEVEE render with a key light. The emissive atlas therefore has to be checked
numerically instead — measured here as `litFraction 0.0023` (0.23% of texels
above neutral) with `mean 0.00477`, which is the assertion
`tests/test_port_novabus.py` would need if emission ever becomes doubtful. Do not
ask a reviewer to judge emission from a render; they will correctly say it is not
measurable.
