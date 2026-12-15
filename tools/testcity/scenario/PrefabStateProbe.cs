using System;
using System.Collections.Generic;
using System.Text;
using Colossal.Entities;
using Colossal.Mathematics;
using Game.Prefabs;
using Game.Vehicles;
using Unity.Collections;
using Unity.Entities;
using Unity.Mathematics;

namespace Cs1crpPrefabState
{
    /// <summary>
    /// Reads the deployed prefab state for one imported vehicle and checks the six facts
    /// from `docs/council/2026-12-14-baseprefab-council.md` (:91-110) and
    /// `docs/NEXT-WAVE-BRIEF.md` Lane D (:396-404).
    ///
    /// WHY READ ECS STATE AND NOT THE .Prefab JSON
    /// The on-disk `.Prefab` is what the importer wrote. What the game RUNS is the ECS
    /// prefab entity after `LoadPrefabs` (`Game.SceneFlow/GameManager.cs:667`) and the
    /// `PrefabUpdate` phase systems have had their turn. Two of the six facts only exist
    /// in that second form:
    ///   - `TrainData.m_BogieOffsets` is COMPUTED, not stored. `VehicleInitializeSystem`
    ///     (`Game.Prefabs/VehicleInitializeSystem.cs:216-233`) overwrites it from the
    ///     TrainBogie bones' world z, and falls back to a bounding-box formula when it
    ///     finds no bones. So the JSON cannot show it at all -- and it is the field that
    ///     separates "rig wired" from "engine invented the joints".
    ///   - `ProceduralBone.m_ObjectPosition` is built by `MeshSystem`
    ///     (`Game.Prefabs/MeshSystem.cs:202-210`) as `parent.objectPosition +
    ///     rotate(parent.objectRotation, position)`. The JSON only has local positions,
    ///     so a parented rig's world z is a different number from the authored one.
    /// `tools/prefabcheck.py` reads the JSON and is the right tool for the file-on-disk
    /// question; this reads the engine and is the right tool for the running question.
    /// They are two different sets of facts, which is the whole reason both exist.
    ///
    /// THE ANTI-VACUOUS-PASS RULE
    /// Every one of the six facts can be satisfied by an EMPTY input: "every non-root
    /// bone is typed" is true of zero bones, "every consist member agrees" is true of
    /// zero members, and comparing 0.0 to 0.0 succeeds. A checker that passes on absent
    /// data is not an oracle. So each fact first asserts its prerequisite (bones exist,
    /// the engine's own `TrainData` was actually initialised, ≥1 LodMesh entry, exactly
    /// two bogies) and a fact that cannot be evaluated is recorded as a FAILURE, never
    /// skipped. `FactsEvaluated` must equal 6 for a pass, so a probe that bailed out
    /// early cannot report success.
    /// </summary>
    internal sealed class PrefabStateProbe
    {
        /// <summary>`ProceduralAnimationProperties.BoneInfo.m_Type` is `Game.Prefabs.BoneType`.
        /// The role the articulation code switches on.</summary>
        private const BoneType TrainBogie = BoneType.TrainBogie; // == 15, verified in Game.Prefabs/BoneType.cs

        /// <summary>
        /// `BBOX_SEED` from `VehicleInitializeSystem.cs:232`:
        ///     value4.m_BogieOffsets = float8 - MathUtils.Size(bounds.z) * 0.15f - value4.m_BogieOffsets;
        /// where `float8 = (bounds.max.z, -bounds.min.z)`. Reproduced here so the check can
        /// name BOTH candidate values: the real one and the one the engine would have
        /// invented had the rig been untyped.
        /// </summary>
        private const float BboxSeed = 0.15f;

        /// <summary>Floats come through `float3`/division, so an exact compare would be a
        /// coin flip on the last bit. 0.01 m is two orders of magnitude smaller than the
        /// gap between the real value and the bbox fallback (see the probe output: the
        /// fallback is ~6.59 for both components), so it cannot confuse the two.</summary>
        private const float Epsilon = 0.01f;

        public readonly List<string> Failures = new List<string>();

        public readonly List<string> Notes = new List<string>();

        /// <summary>How many of the six facts reached a definite verdict. Must be 6.</summary>
        public int FactsEvaluated;

        public string PrefabTypeName = "(unresolved)";

        /// <summary>The observed `TrainData` values, for the log line and for the control.</summary>
        public TrainData EngineTrainData;

        public bool EngineTrainDataInitialised;

        public float2 ObservedBogieOffsets;

        public float2 BboxFallbackBogieOffsets;

        public readonly List<float> BogieWorldZ = new List<float>();

        public readonly List<string> BoneRoles = new List<string>();

        public int CarriageElements;

        public int LodMeshCount = -1;

        public bool Passed => Failures.Count == 0 && FactsEvaluated == 6;

        /// <summary>
        /// What "correct" means for this run. Injected rather than hard-coded so the negative
        /// control can pass a deliberately wrong expectation and prove each check is live: a
        /// check that cannot fail is not evidence. Defaults are the golden values
        /// (<see cref="Expectations.Golden"/>).
        /// </summary>
        private readonly Expectations m_Expected;

        public PrefabStateProbe()
            : this(null)
        {
        }

        public PrefabStateProbe(Expectations expected)
        {
            m_Expected = expected ?? Expectations.Golden();
        }

        /// <summary>
        /// Resolve the prefab named `assetName` and check all six facts against it.
        /// Never throws for a fact failure -- failures are collected so one run reports the
        /// state of all six rather than stopping at the first, which is the difference
        /// between a diagnostic and a smoke alarm.
        /// </summary>
        public void Run(World world, string assetName)
        {
            if (world == null)
            {
                FailAll("no world (World.DefaultGameObjectInjectionWorld was null)");
                return;
            }

            EntityManager em = world.EntityManager;
            PrefabSystem prefabs;
            try
            {
                prefabs = world.GetExistingSystemManaged<PrefabSystem>();
            }
            catch (Exception e)
            {
                FailAll("PrefabSystem is missing from the world: " + e.Message);
                return;
            }

            // ---- locate the asset prefab by name ------------------------------
            // `PrefabSystem.prefabs` is INTERNAL (`PrefabSystem.cs:66`,
            // `internal IEnumerable<PrefabBase> prefabs => m_Prefabs;`), so it cannot be
            // used from a mod. `TryGetPrefab<T>(Entity, out T)` is public (`:674`), so the
            // supported route is: enumerate prefab entities, resolve each to its
            // PrefabBase, and match on Unity Object name. The imported asset prefab is
            // named exactly `<asset>` ("GOMP36PH"); its LOD mesh prefabs are named
            // "GOMP36PH Mesh", "GOMP36PH_LOD1 Mesh", ... so an exact match cannot catch a
            // mesh prefab by accident.
            Entity assetEntity = Entity.Null;
            PrefabBase asset = null;
            EntityQuery prefabQuery = em.CreateEntityQuery(ComponentType.ReadOnly<PrefabData>());
            try
            {
                using NativeArray<Entity> entities = prefabQuery.ToEntityArray(Allocator.Temp);
                for (int i = 0; i < entities.Length; i++)
                {
                    if (!prefabs.TryGetPrefab<PrefabBase>(entities[i], out PrefabBase candidate) ||
                        candidate == null)
                    {
                        continue;
                    }

                    if (!string.Equals(candidate.name, assetName, StringComparison.Ordinal))
                    {
                        continue;
                    }

                    assetEntity = entities[i];
                    asset = candidate;
                    break;
                }
            }
            finally
            {
                prefabQuery.Dispose();
            }

            if (asset == null)
            {
                FailAll($"no prefab named '{assetName}' is loaded. Either the asset was never " +
                        $"imported, or the import failed and the game quietly kept the old prefab " +
                        $"set. This is a real failure, not a skip.");
                return;
            }

            PrefabTypeName = asset.GetType().FullName ?? "(null type)";

            // ---- shared reads -------------------------------------------------
            // The asset prefab entity carries ObjectGeometryData (via ObjectGeometryPrefab)
            // and the SubMesh buffer, which is how the rig is reached:
            // VehicleInitializeSystem does exactly this walk
            // (`m_ProceduralBones.TryGetBuffer(subMesh2.m_SubMesh, ...)`,
            // VehicleInitializeSystem.cs:100-102).
            if (!em.TryGetComponent<ObjectGeometryData>(assetEntity, out ObjectGeometryData geometry))
            {
                FailAll("the asset prefab entity has no ObjectGeometryData, so neither the " +
                        "bounds nor the SubMesh buffer can be read.");
                return;
            }

            List<Entity> meshEntities = ReadSubMeshEntities(em, assetEntity);
            bool hasEngineTrainData = em.TryGetComponent<TrainData>(assetEntity, out EngineTrainData);
            if (hasEngineTrainData)
            {
                // VehicleInitializeSystem copies the authored values in and then rewrites
                // m_BogieOffsets; a non-zero m_MaxSpeed proves the system ran. If it never
                // ran, every consistency check below would compare zeros to zeros and pass,
                // which is the exact vacuous pass this guard exists to stop.
                EngineTrainDataInitialised = EngineTrainData.m_MaxSpeed > 0f;
            }

            // ================================================================
            // FACT 1 -- LodProperties.m_LodMeshes length == LOD count authored
            // ================================================================
            // In-engine the question is "did the importer take every authored LOD", which
            // shows up as the `LodMesh` buffer on the LOD0 mesh prefab entity:
            // LodProperties.GetPrefabComponents adds `LodMesh` (Game.Prefabs/LodProperties.cs:28-31)
            // and MeshSystem fills it (MeshSystem.cs:346+).
            Entity lod0 = meshEntities.Count > 0 ? meshEntities[0] : Entity.Null;
            if (lod0 == Entity.Null)
            {
                Fact(1, false, "no LOD0 mesh prefab: the asset prefab's SubMesh buffer is empty, " +
                               "so there is no rig and no LOD chain to check.");
            }
            else if (!em.HasBuffer<LodMesh>(lod0))
            {
                Fact(1, false, "the LOD0 mesh prefab entity has no LodMesh buffer. LodProperties " +
                               "did not survive the import, so the game has no LOD chain for this " +
                               "mesh.");
            }
            else
            {
                DynamicBuffer<LodMesh> lods = em.GetBuffer<LodMesh>(lod0, true);
                LodMeshCount = lods.Length;

                // Each entry must resolve to a real mesh prefab entity that still carries
                // MeshData; a dangling entry is an LOD that will silently not draw.
                int unresolved = 0;
                for (int i = 0; i < lods.Length; i++)
                {
                    Entity lodEntity = lods[i].m_LodMesh;
                    if (lodEntity == Entity.Null || !em.Exists(lodEntity) || !em.HasComponent<MeshData>(lodEntity))
                    {
                        unresolved++;
                    }
                }

                bool countOk = lods.Length == m_Expected.LodMeshCount;
                bool resolveOk = unresolved == 0;
                Fact(1, countOk && resolveOk,
                    $"LodMesh buffer has {lods.Length} entr{(lods.Length == 1 ? "y" : "ies")} " +
                    $"(expected {m_Expected.LodMeshCount}: the authored GOMP36PH_LOD1/LOD2 FBX count), " +
                    $"{unresolved} dangling." +
                    (countOk ? "" : " The importer took a different number of LODs than were " +
                                    "authored -- an LOD added after the import is dead weight.") +
                    (resolveOk ? "" : " A dangling LodMesh entry is an LOD that will never draw."));
            }

            // ================================================================
            // FACT 2 -- every non-RootBone bone has m_Type > 0
            // ================================================================
            // `ProceduralBone` carries no name, so the root is identified structurally: it
            // is the one bone with no parent (`m_ParentIndex < 0`, MeshSystem.cs:202-210
            // treats `parentIndex >= 0` as the parenting case). That matches the authored
            // rig, where `GOMP36PH_RootBone` has `parentId: -1` and the other three have
            // `parentId: 0`.
            //
            // The defect this catches is the one the council called the primary risk:
            // AssetImportPipeline.cs:2557-2596 carries roles over ONLY if a same-named
            // BoneInfo already exists, so a fresh import lands every bone on m_Type=0 and
            // ObjectInterpolateSystem.cs:2135-2145 switches on m_Type with no default arm --
            // an untyped bogie is silently never animated.
            if (lod0 == Entity.Null || !em.HasBuffer<ProceduralBone>(lod0))
            {
                Fact(2, false, "no ProceduralBone buffer on the LOD0 mesh prefab, so the rig " +
                               "cannot be inspected. 'Every non-root bone is typed' is true of " +
                               "zero bones, which is why this is a failure and not a pass.");
            }
            else
            {
                DynamicBuffer<ProceduralBone> bones = em.GetBuffer<ProceduralBone>(lod0, true);
                if (bones.Length == 0)
                {
                    Fact(2, false, "the ProceduralBone buffer is EMPTY. A rig with no bones " +
                                   "satisfies 'all bones typed' vacuously; the vehicle would " +
                                   "then articulate from the bounding-box fallback only.");
                }
                else
                {
                    int roots = 0;
                    List<string> untyped = new List<string>();
                    for (int i = 0; i < bones.Length; i++)
                    {
                        ProceduralBone bone = bones[i];
                        if (bone.m_ParentIndex < 0)
                        {
                            roots++;
                            continue; // the root is allowed to be BoneType.None
                        }

                        BoneRoles.Add($"bone[{i}]={bone.m_Type}");
                        if (bone.m_Type == BoneType.None)
                        {
                            untyped.Add($"bone[{i}]");
                        }
                    }

                    bool oneRoot = roots == 1;
                    bool allTyped = untyped.Count == 0;
                    Fact(2, oneRoot && allTyped,
                        $"{bones.Length} bone(s), {roots} parentless root(s) (expected exactly 1), " +
                        $"{untyped.Count} non-root bone(s) on m_Type None" +
                        (untyped.Count > 0 ? " (" + string.Join(", ", untyped) + ")" : "") +
                        $". Roles: {string.Join(", ", BoneRoles)}." +
                        (oneRoot ? "" : " Not exactly one root means the parenting graph is " +
                                        "malformed and 'non-root' has no meaning.") +
                        (allTyped ? "" : " A None-typed bone is silently never animated " +
                                         "(ObjectInterpolateSystem.cs:2135-2145 has no default arm)."));
                }
            }

            // ================================================================
            // FACT 3 -- the two TrainBogie bones straddle z=0
            // ================================================================
            // ObjectInterpolateSystem.cs:2118 chooses the front/rear lane with
            //     if (proceduralBone.m_ObjectPosition.z >= 0f == curReversed)
            // so the SIGN of the world z IS the front/rear decision. Both bogies on the same
            // side makes the vehicle ride one lane at both ends and articulate wrongly
            // through every curve.
            //
            // Uses `m_ObjectPosition` (world-space, MeshSystem-computed), not `m_Position`
            // (local), because that is the field the interpolate system reads.
            if (lod0 == Entity.Null || !em.HasBuffer<ProceduralBone>(lod0))
            {
                Fact(3, false, "no rig to read bogie positions from.");
            }
            else
            {
                DynamicBuffer<ProceduralBone> bones = em.GetBuffer<ProceduralBone>(lod0, true);
                int bogies = 0;
                float frontZ = float.NaN, rearZ = float.NaN;
                for (int i = 0; i < bones.Length; i++)
                {
                    if (bones[i].m_Type != TrainBogie)
                    {
                        continue;
                    }

                    bogies++;
                    float z = bones[i].m_ObjectPosition.z;
                    BogieWorldZ.Add(z);
                    if (z >= 0f)
                    {
                        frontZ = z;
                    }
                    else
                    {
                        rearZ = z;
                    }
                }

                if (bogies != 2)
                {
                    Fact(3, false, $"{bogies} TrainBogie bone(s), expected exactly 2. With 0 the " +
                                   $"engine synthesises both joints from the bounding box and " +
                                   $"nothing reports it (VehicleInitializeSystem.cs:230-234).");
                }
                else if (float.IsNaN(frontZ) || float.IsNaN(rearZ))
                {
                    Fact(3, false,
                        $"both TrainBogie bones are on the same side of z=0 " +
                        $"({string.Join(", ", BogieWorldZ.ConvertAll(z => z.ToString("F2")))}) -- " +
                        $"both would ride the same lane.");
                }
                else
                {
                    // "the one nearest the model's front is the front one": front is +z, so
                    // the bone at +z must be the nearer of the two to the model's front
                    // bound, and both must sit inside the body rather than floating beyond it.
                    float bodyMaxZ = geometry.m_Bounds.max.z;
                    float bodyMinZ = geometry.m_Bounds.min.z;
                    bool inside = frontZ <= bodyMaxZ + Epsilon && rearZ >= bodyMinZ - Epsilon;

                    // The bones must be where the rig authored them, not merely on the right
                    // side of zero: a bogie dragged to z=+0.1 satisfies "straddles zero" while
                    // putting the axle in the middle of the body. `m_ObjectPosition` is
                    // world-space, and these bones are direct children of the root at its
                    // origin, so world z == authored local z here.
                    bool frontAtAuthored = Approximately(frontZ, m_Expected.FrontBogieZ);
                    bool rearAtAuthored = Approximately(-rearZ, m_Expected.RearBogieZ);
                    Fact(3, inside && frontAtAuthored && rearAtAuthored,
                        $"bogies straddle z=0: front {frontZ:F2}, rear {rearZ:F2} " +
                        $"(body z range {bodyMinZ:F2}..{bodyMaxZ:F2})" +
                        (inside ? "" : " -- a bogie lies OUTSIDE the mesh bounds, so the front " +
                                       "bone is not on the model's front end.") +
                        (frontAtAuthored && rearAtAuthored
                            ? ""
                            : $" -- expected the bones at +{m_Expected.FrontBogieZ:F2} / " +
                              $"-{m_Expected.RearBogieZ:F2} (the authored rig); a bogie near z=0 " +
                              $"passes a bare straddle check while sitting under the middle of " +
                              $"the body, and the articulation would pivot there."));
                }
            }

            // ================================================================
            // FACT 4 -- prefabType suits the consist, and the wiring agrees with it
            // ================================================================
            // The council's fact 4 is a class check: TrainEnginePrefab for loco-hauled (it
            // has NO m_AddReversedEndCarriage) versus MultipleUnitTrainFrontPrefab for a true
            // MU. A class check alone is weak, so this also cross-checks the class's
            // DECLARED wiring against the `VehicleCarriageElement` buffer the game actually
            // uses: MultipleUnitTrainFrontPrefab.cs:52-56 appends
            //     new VehicleCarriageElement(entity, 1, 1, VehicleCarriageDirection.Reversed)
            // when m_AddReversedEndCarriage is true, and not otherwise. Disagreement between
            // the field and the buffer is precisely the "our engine rode at both ends"
            // defect (a template default of true) in its detectable form.
            bool isMuFront = asset is MultipleUnitTrainFrontPrefab;
            bool isEngine = asset is TrainEnginePrefab;
            List<Carriage> carriages = ReadCarriages(em, assetEntity);
            CarriageElements = carriages.Count;

            if (!isMuFront && !isEngine)
            {
                Fact(4, false, $"prefab class is {PrefabTypeName}, which is neither " +
                               $"MultipleUnitTrainFrontPrefab nor TrainEnginePrefab, so it does " +
                               $"not declare a consist at all.");
            }
            else if (isMuFront)
            {
                MultipleUnitTrainFrontPrefab mu = (MultipleUnitTrainFrontPrefab)asset;
                bool declaresTail = mu.m_AddReversedEndCarriage;
                int selfReversed = 0;
                for (int i = 0; i < carriages.Count; i++)
                {
                    if (carriages[i].Prefab == assetEntity &&
                        carriages[i].Direction == VehicleCarriageDirection.Reversed)
                    {
                        selfReversed++;
                    }
                }

                // The prefab's own flag and the buffer must agree -- THAT is the invariant.
                // The injected expectation says which of the two shapes this asset is
                // supposed to have, so the control can assert the opposite shape.
                bool agrees = declaresTail ? selfReversed == 1 : selfReversed == 0;
                bool shapeOk = declaresTail == m_Expected.ExpectReversedTail;
                Fact(4, agrees && shapeOk,
                    $"MultipleUnitTrainFrontPrefab with m_AddReversedEndCarriage={declaresTail}; " +
                    $"VehicleCarriageElement buffer has {carriages.Count} entr" +
                    $"{(carriages.Count == 1 ? "y" : "ies")} and {selfReversed} reversed " +
                    $"self-reference(s) (expected {(declaresTail ? 1 : 0)})." +
                    (agrees ? "" :
                        declaresTail
                            ? " The flag is true but the buffer has no reversed tail element: the " +
                              "consist the game builds is not the one the prefab declares."
                            : " The buffer carries a reversed copy of this prefab while the flag is " +
                              "false. That is the engine riding at both ends of its own train -- " +
                              "the exact defect MultipleUnitTrainPrefab.cs:52-56 causes when the " +
                              "template's default `true` is left in place.") +
                    (shapeOk
                        ? ""
                        : " -- but this asset is expected to have " +
                          $"m_AddReversedEndCarriage={m_Expected.ExpectReversedTail}."));
            }
            else
            {
                // TrainEnginePrefab has no m_AddReversedEndCarriage field at all
                // (Game.Prefabs/TrainEnginePrefab.cs:9-30), so the loco-hauled shape is
                // asserted instead: no self-reference, and a null-prefab generic carriage
                // slot for the hauled cars.
                int selfRefs = 0;
                int genericSlots = 0;
                for (int i = 0; i < carriages.Count; i++)
                {
                    if (carriages[i].Prefab == assetEntity)
                    {
                        selfRefs++;
                    }

                    if (carriages[i].Prefab == Entity.Null)
                    {
                        genericSlots++;
                    }
                }

                Fact(4, selfRefs == 0 && genericSlots >= 1,
                    $"TrainEnginePrefab: {selfRefs} self-reference(s) (expected 0 -- a loco must " +
                    $"not haul itself) and {genericSlots} generic carriage slot(s) (expected ≥1).");
            }

            // ================================================================
            // FACT 5 -- every consist member resolves and carries the engine's stats
            // ================================================================
            // TrainLaneSpeedIterator.cs:124 takes the MINIMUM m_MaxSpeed across the layout,
            // so a fast loco with a slow coach caps at the coach -- silently. m_EnergyType is
            // read by dispatch (TransportVehicleSelectData.cs:449) and refuelling
            // (TransportTrainAISystem.cs:923), so a template value there changes behaviour
            // without any error. Both are only visible by comparing prefab to prefab.
            if (!hasEngineTrainData || !EngineTrainDataInitialised)
            {
                Fact(5, false, "the engine's own TrainData is absent or uninitialised " +
                               $"(m_MaxSpeed={(hasEngineTrainData ? EngineTrainData.m_MaxSpeed : float.NaN):F2}). " +
                               "VehicleInitializeSystem never ran, so comparing carriage stats to " +
                               "engine stats would compare zeros to zeros and pass vacuously.");
            }
            else if (carriages.Count == 0)
            {
                Fact(5, false, "the VehicleCarriageElement buffer is empty: this prefab declares " +
                               "no consist, so 'every member agrees' is vacuous. A train with no " +
                               "carriage buffer is not the asset this port intends.");
            }
            else
            {
                List<string> unresolved = new List<string>();
                List<string> mismatched = new List<string>();
                int members = 0;
                int generic = 0;
                foreach (Carriage carriage in carriages)
                {
                    if (carriage.Prefab == Entity.Null)
                    {
                        // TrainEnginePrefab.cs:29 adds `Entity.Null` to mean "any carriage of
                        // the required class". It is a slot, not a member, so it cannot carry
                        // stats and must not be counted as a failure -- but it is reported,
                        // because a silent generic slot is how template stats hide.
                        generic++;
                        continue;
                    }

                    members++;
                    // NOT `!em.Exists(...) || !em.TryGetComponent(...)` in one condition: a
                    // short-circuit leaves `memberData` not definitely assigned and the C#
                    // definite-assignment rules reject it (CS0170, hit here on the first
                    // compile). Two statements say the same thing and compile.
                    if (!em.Exists(carriage.Prefab))
                    {
                        unresolved.Add($"0x{carriage.Prefab.Index:x} (does not exist)");
                        continue;
                    }

                    if (!em.TryGetComponent<TrainData>(carriage.Prefab, out TrainData memberData))
                    {
                        unresolved.Add($"0x{carriage.Prefab.Index:x} (no TrainData)");
                        continue;
                    }

                    // Resolve the member's name for the message; a bare entity index in a
                    // failure log is not actionable.
                    string memberName = prefabs.TryGetPrefab<PrefabBase>(carriage.Prefab, out PrefabBase memberPrefab) &&
                                        memberPrefab != null
                        ? memberPrefab.name
                        : $"0x{carriage.Prefab.Index:x}";

                    if (!Approximately(memberData.m_MaxSpeed, EngineTrainData.m_MaxSpeed))
                    {
                        mismatched.Add($"{memberName}.m_MaxSpeed={memberData.m_MaxSpeed:F2} " +
                                       $"!= engine {EngineTrainData.m_MaxSpeed:F2}");
                    }

                    if (!Approximately(memberData.m_Braking, EngineTrainData.m_Braking))
                    {
                        mismatched.Add($"{memberName}.m_Braking={memberData.m_Braking:F2} " +
                                       $"!= engine {EngineTrainData.m_Braking:F2}");
                    }

                    if (memberData.m_EnergyType != EngineTrainData.m_EnergyType)
                    {
                        mismatched.Add($"{memberName}.m_EnergyType={memberData.m_EnergyType} " +
                                       $"!= engine {EngineTrainData.m_EnergyType}");
                    }
                }

                bool allResolve = unresolved.Count == 0;
                bool allAgree = mismatched.Count == 0;
                bool anyReal = members > 0;
                Fact(5, allResolve && allAgree && anyReal,
                    $"{members} real member(s), {generic} generic slot(s), engine " +
                    $"m_MaxSpeed={EngineTrainData.m_MaxSpeed:F2} " +
                    $"m_Braking={EngineTrainData.m_Braking:F2} " +
                    $"m_EnergyType={EngineTrainData.m_EnergyType}." +
                    (allResolve ? "" : $" Unresolved member ref(s): {string.Join(", ", unresolved)} -- " +
                                       $"the consist points at a prefab the game does not have.") +
                    (allAgree ? "" : $" Mismatched stats: {string.Join("; ", mismatched)}. " +
                                     $"These are the template's values wearing our mesh; " +
                                     $"TrainLaneSpeedIterator.cs:124 takes the minimum m_MaxSpeed " +
                                     $"across the layout, so a fast loco with a slow carriage caps " +
                                     $"silently.") +
                    (anyReal ? "" : " Zero real members: nothing was actually compared."));
            }

            // ================================================================
            // FACT 6 -- m_BogieOffsets came from bones, not from the bounding box
            // ================================================================
            // VehicleInitializeSystem.cs:216-233 has three arms. The one that matters is the
            // last:
            //     float2 float8 = new float2(bounds.max.z, 0f - bounds.min.z);
            //     value4.m_BogieOffsets = float8 - MathUtils.Size(bounds.z) * 0.15f
            //                             - value4.m_BogieOffsets;
            // which runs when the prefab has NO TrainBogie bones. So a completely untyped rig
            // still produces plausible-looking joints and nothing anywhere reports it. One
            // equality separates "wired" from "invented".
            if (!hasEngineTrainData)
            {
                Fact(6, false, "the engine prefab has no TrainData, so m_BogieOffsets does not " +
                               "exist to check.");
            }
            else
            {
                ObservedBogieOffsets = EngineTrainData.m_BogieOffsets;
                float sizeZ = geometry.m_Bounds.max.z - geometry.m_Bounds.min.z;
                BboxFallbackBogieOffsets = new float2(
                    geometry.m_Bounds.max.z - BboxSeed * sizeZ,
                    0f - geometry.m_Bounds.min.z - BboxSeed * sizeZ);

                bool matchesBones =
                    Approximately(ObservedBogieOffsets.x, m_Expected.FrontBogieZ) &&
                    Approximately(ObservedBogieOffsets.y, m_Expected.RearBogieZ);

                bool looksInvented =
                    Approximately(ObservedBogieOffsets.x, BboxFallbackBogieOffsets.x) &&
                    Approximately(ObservedBogieOffsets.y, BboxFallbackBogieOffsets.y);

                Fact(6, matchesBones && !looksInvented,
                    $"m_BogieOffsets=({ObservedBogieOffsets.x:F4}, {ObservedBogieOffsets.y:F4}), " +
                    $"expected ({m_Expected.FrontBogieZ:F2}, {m_Expected.RearBogieZ:F2}) from the bogie bones; " +
                    $"the bbox fallback would be " +
                    $"({BboxFallbackBogieOffsets.x:F4}, {BboxFallbackBogieOffsets.y:F4})." +
                    (matchesBones ? "" :
                        " The value did not come from this rig.") +
                    (looksInvented
                        ? " It EQUALS the bounding-box fallback, so the engine found no " +
                          "TrainBogie bones and synthesised the joints -- the rig is not wired, " +
                          "whatever the mesh looks like."
                        : ""));
            }
        }

        /// <summary>
        /// Record one fact's verdict. Called exactly once per fact so `FactsEvaluated` is a
        /// real completeness measure rather than a hope.
        /// </summary>
        private void Fact(int number, bool ok, string detail)
        {
            FactsEvaluated++;
            if (ok)
            {
                Notes.Add($"PASS fact {number}: {detail}");
            }
            else
            {
                Failures.Add($"fact {number}: {detail}");
            }
        }

        /// <summary>
        /// No prefab, no facts. Every one of the six is recorded as failed so the run can
        /// never be mistaken for a scenario that passed on nothing.
        /// </summary>
        private void FailAll(string reason)
        {
            for (int i = 1; i <= 6; i++)
            {
                Failures.Add($"fact {i}: not evaluated -- {reason}");
                FactsEvaluated++;
            }
        }

        /// <summary>
        /// The asset prefab's `SubMesh` buffer, in order, gives the mesh prefabs; index 0 is
        /// LOD0, which is the rig the vehicle actually animates
        /// (`VehicleInitializeSystem.cs:100-102` resolves `m_ProceduralBones` through exactly
        /// this field).
        /// </summary>
        private static List<Entity> ReadSubMeshEntities(EntityManager em, Entity assetEntity)
        {
            List<Entity> result = new List<Entity>();
            if (!em.HasBuffer<SubMesh>(assetEntity))
            {
                return result;
            }

            DynamicBuffer<SubMesh> subMeshes = em.GetBuffer<SubMesh>(assetEntity, true);
            for (int i = 0; i < subMeshes.Length; i++)
            {
                result.Add(subMeshes[i].m_SubMesh);
            }

            return result;
        }

        /// <summary>The `VehicleCarriageElement` buffer, flattened so the checks read once.</summary>
        private static List<Carriage> ReadCarriages(EntityManager em, Entity assetEntity)
        {
            List<Carriage> result = new List<Carriage>();
            if (!em.HasBuffer<VehicleCarriageElement>(assetEntity))
            {
                return result;
            }

            DynamicBuffer<VehicleCarriageElement> buffer = em.GetBuffer<VehicleCarriageElement>(assetEntity, true);
            for (int i = 0; i < buffer.Length; i++)
            {
                VehicleCarriageElement element = buffer[i];
                result.Add(new Carriage
                {
                    Prefab = element.m_Prefab,
                    MinCount = element.m_Count.x,
                    MaxCount = element.m_Count.y,
                    Direction = element.m_Direction,
                });
            }

            return result;
        }

        private static bool Approximately(float a, float b) => math.abs(a - b) <= Epsilon;

        private struct Carriage
        {
            public Entity Prefab;

            public int MinCount;

            public int MaxCount;

            public VehicleCarriageDirection Direction;
        }

        /// <summary>
        /// One-line summary for the log, so the pass/fail evidence is readable without
        /// re-deriving it from six separate lines.
        /// </summary>
        public string Summarise()
        {
            StringBuilder sb = new StringBuilder();
            sb.AppendLine($"expectations: front z={m_Expected.FrontBogieZ:F2} " +
                          $"rear z={m_Expected.RearBogieZ:F2} lod={m_Expected.LodMeshCount} " +
                          $"reversedTail={m_Expected.ExpectReversedTail}");
            sb.AppendLine($"prefab={PrefabTypeName}");
            sb.AppendLine($"bogie z={string.Join(", ", BogieWorldZ.ConvertAll(z => z.ToString("F3")))}  " +
                          $"m_BogieOffsets=({ObservedBogieOffsets.x:F4}, {ObservedBogieOffsets.y:F4})  " +
                          $"bbox fallback=({BboxFallbackBogieOffsets.x:F4}, {BboxFallbackBogieOffsets.y:F4})");
            sb.AppendLine($"lodMeshes={LodMeshCount}  carriageElements={CarriageElements}  " +
                          $"engineTrainData={(EngineTrainDataInitialised ? "initialised" : "NOT initialised")}");
            foreach (string note in Notes)
            {
                sb.AppendLine(note);
            }

            foreach (string failure in Failures)
            {
                sb.AppendLine("FAILED " + failure);
            }

            sb.AppendLine($"facts evaluated {FactsEvaluated}/6, failures {Failures.Count}");
            return sb.ToString();
        }
    }
}
