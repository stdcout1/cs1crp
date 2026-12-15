# Decision: which vehicle-port checks belong in cs2-devkit?

Scope: reduce failed authoring and QA cycles across projects, using the five
ports on CS2 1.7.0f1. Keep asset conversion, state replay, city identity,
leases, captures and movement tests in the project. No new in-game code,
new dependencies, automatic imports or automatic save selection.

**Review:** workflow `fbac95c3-7cbe-4ae7-a983-5e3f313316ff`, one of at most
two passes. No dedicated council profiles. `reviewer` (runtime default
context, `0237f560-bcd8-4137-ad5f-0fe42d79b1ca`) reported. `oracle`
(forked context, `430fedcb-413d-4fcf-a1df-6ba57fd63c6b`) stalled and was
interrupted; no report. Degraded review, not two-advisor consensus. No
opposing evidence to cross-examine. Parent independently replayed the
failure and compared the devkit FBX reader with all ten accepted vehicles.

| Accepted | Evidence and boundary |
| --- | --- |
| Read both scenario logs in polling and final verdicts. Filter by launch, require ordered completion and matching, nonempty successful results. Allow callers to require their exact scenarios. | [QA evidence](../SCENARIO-HARNESS.md#8-parent-acceptance-recipe): final result 18:27:26.256, Automation marker .295. Registration names can contain commas and late additions are absent. `modName` is attribution, not selection. |
| Add an offline vehicle tool and a porting skill. | [Orion](../../OPTIMIZE.md#orion--ttc-orion-vii-workshop-2520548131) imported `Group_032 Mesh`. Inspect FBX Model, not Geometry (legitimate `.001` suffix). Reject a mismatch for the explicitly selected single-rig vehicle profile. No hard prop budgets or inferred roles. |
| Distinguish import completion from prefab evidence. | [Import order](../../WORKFLOWS.md#vehicle-imports-minimum-game-time). Report empty, count-only and render-only replies truthfully. Keep the two bridge envelopes and VT job polling independent. |

**Owner decisions:** do not assert a transport class from the import job or
add a mandatory network probe. Keep live class, bone and ECS readback as
separate checks. A successful file check does not approve a logo, light or
LOD. Document the portable steps separately from optional cs1crp commands.

Confidence high for the reproduced split logs and single-mesh rigs, lower
for other exporters and future builds. Revisit on a new marker shape, a
verified alternate rig convention, or bridge receipts that include actual
registered transport identity. Require positive fixtures and stale, empty,
wrong-name, wrong-LOD and missing-result controls before accepting the change.
