namespace Cs1crpPrefabState
{
    /// <summary>
    /// The values this port is supposed to produce, in one place, so the negative control can
    /// perturb EXACTLY one of them and prove the corresponding check is live.
    ///
    /// WHY THIS IS A SEPARATE, MUTABLE OBJECT RATHER THAN CONSTANTS IN THE PROBE
    /// A check that cannot fail is not evidence. With the expected values baked into the probe
    /// as `const`, the only way to prove the checks are live would be to corrupt the thing they
    /// read -- i.e. write into the live prefab database of the game that is grading the run.
    /// That write would outlive the scenario (`TestScenario.CleanupAndDismissErrors` dismisses
    /// logged errors, it does not undo component writes) and would be visible to every other
    /// scenario in the same run. Moving "what correct means" into an injected object makes the
    /// control isolated: it touches one object this scenario owns, and the asset is only read.
    ///
    /// DEFAULTS ARE THE MEASURED GOLDEN STATE, EACH TRACEABLE TO A FILE
    ///   FrontBogieZ / RearBogieZ
    ///       `GOMP36PH_BogieFront` has authored `position` z=+5.80 and `GOMP36PH_BogieRear` z=-5.76
    ///       in `GOMP36PH Mesh_38314672eac2fc1d746b3cdd8ae5dc47.Prefab`. Stored as two positive
    ///       magnitudes because the check compares +front and -rear; a failure message can then
    ///       say which side is wrong instead of quoting a negative.
    ///   LodMeshCount
    ///       Two LOD FBX files are authored (`GOMP36PH_LOD1.fbx`, `GOMP36PH_LOD2.fbx`) and the
    ///       deployed LOD0 prefab's `LodProperties.m_LodMeshes` has `$rlength: 2`. This is also
    ///       the count `tools/prefabcheck.py` compares against for fact 1, so the offline and
    ///       in-engine checks agree on the same number rather than being two opinions.
    ///   ExpectReversedTail
    ///       `m_AddReversedEndCarriage` is `false` on the deployed
    ///       `GOMP36PH_000ef3b8579b491b168c6dd26fbbf50d.Prefab`, so the MU front prefab must
    ///       carry ZERO reversed self-references in its `VehicleCarriageElement` buffer.
    ///
    /// NOTHING HERE PINS THE ENGINE'S STATS. Fact 5 compares each carriage to the engine's own
    /// `TrainData` instead of to a number written down here, so there is no independent
    /// "expected" that can drift out of sync with the asset it is meant to describe.
    /// </summary>
    internal sealed class Expectations
    {
        /// <summary>World-space z of the front TrainBogie bone, metres, positive.</summary>
        public float FrontBogieZ = 5.80f;

        /// <summary>World-space z of the rear TrainBogie bone, as a positive magnitude.</summary>
        public float RearBogieZ = 5.76f;

        /// <summary>Entries the LOD0 prefab's `LodMesh` buffer should hold.</summary>
        public int LodMeshCount = 2;

        /// <summary>Whether the prefab declares a reversed copy of itself as the tail carriage.</summary>
        public bool ExpectReversedTail;

        public static Expectations Golden()
        {
            return new Expectations();
        }
    }
}
