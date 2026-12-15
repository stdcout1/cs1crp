using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;
using Game;
using Game.Buildings;
using Game.Common;
using Game.Net;
using Game.Objects;
using Game.Pathfind;
using Game.Prefabs;
using Game.Routes;
using Game.Simulation;
using Game.Vehicles;
using Unity.Collections;
using Unity.Entities;
using Unity.Mathematics;

namespace Cs1crpTestCity
{
    /// <summary>
    /// Spawns the ported locomotive as a real, game-driven train on the test city's rail and
    /// reports what it actually did, so a Python check can decide whether it moved.
    ///
    /// WHAT THIS CLAIMS, AND WHAT IT DOES NOT
    /// The claim is **controlled movement**: one GOMP36PH, six GOMP36PHCoach, one GOMP36PHCab,
    /// created through the game's own `TransportVehicleSelectData`, given a target on real
    /// track, and then driven by the game's train AI. It is NOT a dispatched transport service;
    /// nothing here builds a passenger line, no depot dispatches this train and no route owns
    /// it. Those are different claims and the report labels which one it made (`service.mode`),
    /// because "a train with a route moved" and "a train we aimed moved" are not the same
    /// evidence and must not be conflated in a result file.
    ///
    /// WHY THERE IS NO `ApplyTool` PUMP ANY MORE
    /// An earlier version of this system built a depot and a passenger line and then called
    /// `UpdateSystem.Update(SystemUpdatePhase.ApplyTool)` from inside `GameSimulation` to strip
    /// the `Temp` that `GenerateRoutesSystem.cs:113` forces on every generated route. That is a
    /// re-entrant update loop: the whole apply phase runs inside a phase, and the failure mode
    /// is not a wrong report, it is a world that has had systems run out of order. It is gone.
    /// Track needs no such trick — `GenerateEdgesSystem.cs:1310` honours
    /// `CreationFlags.Permanent`, which is what `TestCityBuilderSystem` already relies on — and
    /// a train does not need a line to be driven.
    ///
    /// WHAT MAKES THE MOVEMENT REAL RATHER THAN A POSE
    /// - The controller is created by the game (`CreateVehicle`), not assembled by hand, so its
    ///   `LayoutElement` is built from the prefab's own `VehicleCarriageElement`.
    /// - The stock selector stacks every car on the same spawn point. Distribute the layout
    ///   once, in the creation tick, before the simulation can observe it. From then on only
    ///   the game writes the poses, navigation and lanes. No animation or teleport loop.
    /// - Motion is caused by giving the train a `Target` on the track and marking its `PathOwner`
    ///   obsolete, which is the ordinary input to `TransportTrainAISystem.FindNewPath`. The AI
    ///   pathfinds over the real rail and fills `PathElement`; the navigation and move systems
    ///   do the rest.
    ///
    /// TWO CLOCKS, NAMED DIFFERENTLY
    /// `updates` counts this system's own `OnUpdate` calls. That is not a clock: `SimulationSystem`
    /// can advance several simulation frames per rendered frame and none while paused, so an
    /// update count drifts from the tick the train AI runs on. Every wait and every sample
    /// spacing below is measured in `SimulationSystem.frameIndex` instead, and the report keeps
    /// the two under separate keys so a reader cannot subtract one from the other by accident.
    /// An earlier version did exactly that — it timed one clock and stamped samples with the
    /// other — and the resulting "gap" was meaningless.
    ///
    /// GATE: the pinned save GUID in the active load context and a fresh single-use
    /// consist arm. A city opened by hand is not a request to spawn anything.
    /// </summary>
    public partial class ConsistSystem : SystemBase
    {
        private const string kTrackPrefab = "Twoway Train Track";

        private const int kSegments = 12;
        private const float kRadius = 60f;
        private static readonly float2 kCentre = new float2(200f, 200f);

        /// <summary>The ported locomotive this lane exists to prove. Its prefab carries
        /// `VehicleCarriageElement` = 6x GOMP36PHCoach then 1x GOMP36PHCab, so spawning it
        /// through the game's own selector produces the consist without us assembling it.</summary>
        private const string kEnginePrefab = "GOMP36PH";

        /// <summary>
        /// Simulation frames to let the world settle after the arm is taken before looking for
        /// track. Lazy systems (terrain heights, the net search tree, the train AI's caches)
        /// initialise on first use, and a spawn aimed at a track node that the net search tree
        /// has not indexed yet would sit still for a reason that has nothing to do with the port.
        /// </summary>
        private const int kWaitSettle = 60;

        // Allow 2 s for navigation to resolve the bogies and real path. Then take
        // four readings spanning 9 simulated seconds at 60 ticks/s, never display frames.
        private const int kWaitSpawn = 120;
        private const int kSampleSpacing = 180;
        private const int kMaxSamples = 4;

        /// <summary>
        /// The report's schema tag. Bumped whenever a field the Python verdict reads changes
        /// meaning, because a stale deployed mod must fail the gate rather than answer a
        /// question that is no longer being asked. Schema 3 includes final member positions,
        /// track occupancy and controller versions as well as per-sample path evidence.
        /// </summary>
        private const int kSchema = 3;

        /// <summary>OnUpdate counter, used only as an idle sentinel (`-1`) and for the
        /// heartbeat. It is NOT a clock: see <see cref="Elapsed"/>.</summary>
        private int m_Frame = -1;           // -1 = idle
        private int m_Stage;

        /// <summary>
        /// The simulation frame this run started on. Every wait and every sample spacing is
        /// measured from this, in simulation frames.
        ///
        /// Why not count `OnUpdate` calls: `SimulationSystem` can advance several simulation
        /// frames per rendered frame (`SimulationSystem.cs:271-315` loops `num` times), and it
        /// can advance none while paused. A count of our own updates drifts from the clock the
        /// train AI actually runs on, and the previous version of this system mixed the two —
        /// it timed `m_Frame` but stamped samples with `frameIndex`, so a gap computed from
        /// the pair is meaningless. One clock, and it is the simulation's.
        /// </summary>
        private uint m_StartFrame;

        /// <summary>Simulation frames since the run was armed.</summary>
        private int Elapsed => (int)(SimulationFrame - m_StartFrame);

        /// <summary>The rail node the engine is placed on, and the node it is aimed at. Both
        /// are read in stage 1 and reported by identity, so "the train moved" can name the
        /// track it moved along instead of assuming the loop was there.</summary>
        private Entity m_AnchorNode = Entity.Null;
        private Entity m_TargetNode = Entity.Null;
        private float m_RunDistance;
        private quaternion m_AnchorRotation = quaternion.identity;

        /// <summary>The controller entity of the spawned consist. Nothing is sampled unless
        /// this is set, so a stray vanilla train can never stand in for the port.</summary>
        private Entity m_Consist = Entity.Null;

        /// <summary>The one prefab this run is about. Set from the request file when it
        /// names one, so a future verb can ask for a different engine without a rebuild.</summary>
        private string m_RequestedPrefab = kEnginePrefab;

        /// <summary>How the consist came to exist. Reported verbatim: a train this system
        /// spawned and aimed is *controlled movement*, which is weaker evidence than a
        /// depot-dispatched service, and the report must not blur the two.</summary>
        private string m_ServiceMode = "none";

        private readonly List<Sample> m_Samples = new List<Sample>();

        private readonly List<string> m_Notes = new List<string>();

        /// <summary>One observation of the consist, taken at a single simulation frame.</summary>
        private struct Sample
        {
            public int SimFrame;
            public Entity Controller;
            public bool Exists;
            public bool Parked;
            public float3 Position;
            public float Speed;
            public float Odometer;
            public int LayoutLength;
            public string Prefab;
            /// <summary>The track lane the controller's front bogie currently occupies.
            /// `Entity.Null` means the train is not on track, whatever its transform says.</summary>
            public Entity FrontLane;
            /// <summary>Whether the controller still carries a non-null `Target`. A train with
            /// no target does not sit still: `TransportTrainAISystem.Tick` takes the
            /// `!Exists(target)` branch and either returns it to a depot or deletes it.</summary>
            public bool HasTarget;
            public Entity TargetNode;
            public string PathState;
            public int PathLength;
        }

        protected override void OnUpdate()
        {
            if (m_Frame >= 0 && !PinnedCity.IsLive(out _))
            {
                m_Frame = -1; // never carry a staged request across a world change
                return;
            }

            if (m_Frame < 0)
            {
                // Cheap 1 Hz poll for the arm file, same as the builder.
                if (UnityEngine.Time.frameCount % 30 != 0) return;
                if (!Control.ConsistRequested() || !Control.IsConsistArmed())
                {
                    if (Control.ConsistRequested()) Mod.log.Warn("consist requested but not armed; refusing");
                    return;
                }
                // No city-name check here, deliberately. This save carries no name
                // (CityConfigurationSystem.cityName reads back ""), so a name test either
                // never fires or always fires. The arm file is the gate; a name comparison
                // bolted on beside it would only produce a false sense of safety.
                bool requested = Control.ConsistRequested();
                Control.DisarmConsist();
                ResetRun(requested);
                Step();
                return;
            }

            m_Frame++;

            // Heartbeat every 60 simulation frames (~1 s). Without it a stall is
            // indistinguishable from "the system was never called", which is exactly the
            // ambiguity that cost a whole boot cycle on the first attempt.
            if (Elapsed % 60 == 0)
                Mod.log.Info(string.Format("consist alive sim={0} stage={1} notes={2}",
                                           Elapsed, m_Stage, m_Notes.Count));

            Step();
        }

        private bool m_ReportRequested;
        private int m_LastWrittenStage = -1;

        /// <summary>
        /// Clear everything a previous run left behind before starting a new one.
        ///
        /// A second request in the same session must not inherit the first request's samples,
        /// notes or samples. A stale marked train means the world needs a fresh load:
        /// never destroy arbitrary live layout members or reuse an old vehicle.
        /// </summary>
        private void ResetRun(bool requested)
        {
            int stale = 0;
            var existing = EntityManager.CreateEntityQuery(ComponentType.ReadOnly<ConsistSpawnMarker>());
            stale = existing.CalculateEntityCount();
            existing.Dispose();
            m_Samples.Clear();
            m_Notes.Clear();
            m_Consist = Entity.Null;
            m_AnchorNode = Entity.Null;
            m_TargetNode = Entity.Null;
            m_RunDistance = 0f;
            m_AnchorRotation = quaternion.identity;
            m_ServiceMode = "none";
            m_LastWrittenStage = -1;
            m_ReportRequested = requested;
            m_StartFrame = SimulationFrame;
            m_Frame = 0;
            m_Stage = 1;
            if (stale > 0)
            {
                m_Notes.Add("previous marked consist still present; reload the pinned save");
                m_Stage = 90;
            }
        }

        private void Step()
        {
            try
            {
                // Every stage transition is checkpointed to disk. The first attempt wrote
                // its result only at the end, so a stall left an empty deploy folder and no
                // way to tell "never called" from "died in stage 2". A report file that is
                // always current is worth more than one that is only ever perfect.
                if (m_Stage != m_LastWrittenStage)
                {
                    m_LastWrittenStage = m_Stage;
                    if (m_ReportRequested) Control.WriteConsistResult(ToJson(BuildReport()));
                }

                switch (m_Stage)
                {
                    case 1: StageFindTrack(); break;
                    case 2: StageSpawnConsist(); break;
                    case 3: StageSampleConsist(); break;
                    case 90: m_Stage = 99; Report(); break;   // 99 first: `final` is derived from it
                    case 99: if (Elapsed % 600 == 0) Report(); break;   // keep the file fresh
                }
            }
            catch (Exception e)
            {
                m_Notes.Add($"{nameof(Step)}@{m_Stage}: {e.GetType().Name}: {e.Message}");
                Mod.log.Error(e, $"consist stage {m_Stage} threw");
                m_Stage = 90;   // -> report
                Step();
            }
        }

        // ---- stage 1: is there rail, and where? ---------------------------------

        /// <summary>
        /// Establish that there is track to run on, and pick the two points the run needs: a
        /// starting node and a target node a quarter of the loop ahead.
        ///
        /// This stage reports numbers rather than a boolean. "No rail" and "rail that the train
        /// could not be placed on" fail in the same way from the outside — a stationary train —
        /// and the difference is only visible if the count and the node identities are in the
        /// report. It is also the reason nothing here depends on a depot: a depot was only ever
        /// needed by the dispatch design, and this run spawns its train directly.
        /// </summary>
        private void StageFindTrack()
        {
            if (Elapsed < kWaitSettle) return;

            int nodes = CountTrainTrackNodes();
            m_Notes.Add(string.Format(CultureInfo.InvariantCulture,
                "settled after {0} sim frames; {1} TrainTrack node(s) in the world", Elapsed, nodes));
            if (nodes < 2)
            {
                m_Notes.Add("the test city has no rail to run on; run `testcity.py rail` first");
                m_Stage = 90;
                return;
            }

            var heights = World.GetExistingSystemManaged<Game.Simulation.TerrainSystem>()
                .GetHeightData(waitForPending: true);
            var ring = RingPositions(ref heights);

            // Both endpoints are real rail nodes, not the ideal ring positions: the node is what
            // the pathfinder and the lane search actually use, and a node can be metres away
            // from the mathematical corner because it sits at the terrain height at emit time.
            var start = FindNearestTrackNode(ring[0], 12f);
            // PathfindTargetSeeker.AddTrainTargets offers BOTH ends. The tail of a
            // 190 m consist on this loop is already near the opposite corner.
            var goal = FindNearestTrackNode(ring[kSegments / 4], 12f);
            if (start == Entity.Null || goal == Entity.Null)
            {
                m_Notes.Add("no rail node near the ring corners; the builder's loop is missing");
                m_Stage = 90;
                return;
            }
            if (start == goal)
            {
                m_Notes.Add("the starting node and the target node are the same entity; no run");
                m_Stage = 90;
                return;
            }

            m_AnchorNode = start;
            m_TargetNode = goal;
            var p0 = EntityManager.GetComponentData<Node>(start).m_Position;
            var p1 = EntityManager.GetComponentData<Node>(goal).m_Position;
            m_RunDistance = math.distance(p0, p1);

            // Point the engine along the track rather than at an arbitrary yaw. The lane search
            // works off the bogie pivots (`TrainNavigationSystem.TryFindCurrentLane`), which are
            // laid out along the vehicle's own forward axis, so a sideways train would present
            // crosswise pivots and pick a lane nothing like the one under it.
            var next = FindNearestTrackNode(ring[1], 120f);
            var ahead = next != Entity.Null && next != start
                ? EntityManager.GetComponentData<Node>(next).m_Position : p1;
            var forward = math.normalizesafe(new float3(ahead.x - p0.x, 0f, ahead.z - p0.z), new float3(1, 0, 0));
            m_AnchorRotation = quaternion.LookRotationSafe(forward, new float3(0f, 1f, 0f));

            m_Notes.Add(string.Format(CultureInfo.InvariantCulture,
                "anchor node {0} at ({1:F1},{2:F1}), target node {3} {4:F1} m away",
                start, p0.x, p0.z, goal, m_RunDistance));
            m_Stage = 2;
        }

        // ---- stage 2: spawn the ported consist ----------------------------------

        /// <summary>
        /// Spawn the consist by asking the game's own vehicle selector for it.
        ///
        /// WHY NOT BUILD THE ENTITIES BY HAND
        /// A train's consist is its `LayoutElement` buffer, and only
        /// `TransportVehicleSelectData.CreateVehicle` builds that correctly: it walks the
        /// prefab's `VehicleCarriageElement` buffer (`TransportVehicleSelectData.cs:181-286`),
        /// creates one entity per carriage with the right `PrefabRef`/`Controller`/`Train`
        /// flags, and writes `LayoutElement[0] = controller` followed by the carriages in
        /// buffer order. Hand-rolling those entities would be reimplementing a piece of the
        /// engine, and any field it forgot would be a silent difference from a real train.
        ///
        /// WHY THE SPAN OF A LINE
        /// The same method also seeds `TripSource` + `Unspawned` when `source != Null`, and
        /// `VehicleSpawnSystem` is the only thing that clears them. With a null source the
        /// entity is born already placed at the transform we give it — which is what this
        /// run wants, because it is claiming *controlled movement*, not a dispatched
        /// service. `VehicleSpawnSystem` deleting "conflicting parked trains" would also
        /// make the result depend on whatever else is in the save.
        ///
        /// The prefab is passed in a `VehicleModel` buffer, which is the game's own way of
        /// expressing a preference: `GetRandomVehicle` gives a prefab found in `VehicleModel`
        /// priority 2 (`TransportVehicleSelectData.cs:462`), so GOMP36PH outranks vanilla
        /// engines. That is a preference, not a guarantee — which is exactly why the report
        /// reads the controller's `PrefabRef` back and the verdict rejects a vanilla train.
        /// </summary>
        private void StageSpawnConsist()
        {
            // Stage 1 already waited `kWaitSettle`; spawn as soon as the track is known, then let
            // `StageSampleConsist` wait `kWaitSpawn` before its first observation, so the first
            // sample is taken after the AI has had a chance to act on the target rather than at
            // the instant of creation.
            if (Elapsed < kWaitSettle) return;

            var prefab = FindPrefabEntity(m_RequestedPrefab);
            if (prefab == Entity.Null)
            {
                m_Notes.Add("prefab '" + m_RequestedPrefab + "' not loaded; cannot spawn it");
                m_Stage = 90;
                return;
            }

            var anchor = EntityManager.GetComponentData<Node>(m_AnchorNode).m_Position;
            m_Consist = SpawnConsist(prefab, new Transform(anchor, m_AnchorRotation));
            if (m_Consist == Entity.Null)
            {
                m_Notes.Add("the vehicle selector returned no entity for the requested prefab");
                m_Stage = 90;
                return;
            }

            m_ServiceMode = "controlled";
            m_Notes.Add(string.Format(CultureInfo.InvariantCulture,
                "consist spawned: controller {0} ({1}) at ({2:F1},{3:F1}), aimed at node {4}",
                m_Consist, m_RequestedPrefab, anchor.x, anchor.z, m_TargetNode));
            m_Stage = 3;
        }

        /// <summary>
        /// Create the consist at `at` via `TransportVehicleSelectData`, then give it a target on
        /// the ring so the train AI has somewhere to go.
        ///
        /// WHY THE TARGET MATTERS MORE THAN THE SPAWN
        /// A newly created train has `Target = Null`. `TransportTrainAISystem.Tick` then takes
        /// the `!m_EntityLookup.Exists(target.m_Target)` branch and calls `ReturnToDepot`
        /// almost immediately — so a train with no target does not sit still, it *un-spawns*.
        /// The shortest honest way to keep it on the track is to aim it at a real net node: the
        /// AI's own `FindNewPath` does the rest, using the train's real `TrainCurrentLane`
        /// bogies as the path origin (`PathfindTargetSeeker.AddTrainTargets`).
        /// </summary>
        private Entity SpawnConsist(Entity prefab, Transform at)
        {
            // RailYard01 is not a singleton in this fixture. Give the controller
            // a real, non-cyclic home object: the test ring's one terminus.
            // A fallback to that home is NOT a pass (record each actual target).
            var stations = EntityManager.CreateEntityQuery(
                ComponentType.ReadOnly<Transform>(), ComponentType.ReadOnly<PrefabRef>(),
                ComponentType.Exclude<Deleted>());
            Entity home = Entity.Null;
            int matches = 0;
            using (var objects = stations.ToEntityArray(Allocator.TempJob))
            {
                Entity station = FindPrefabEntity("TrainStationTerminus01", train: false);
                foreach (var obj in objects)
                {
                    if (station != Entity.Null && EntityManager.GetComponentData<PrefabRef>(obj).m_Prefab == station)
                    {
                        home = obj;
                        matches++;
                    }
                }
            }
            stations.Dispose();
            if (matches != 1)
            {
                m_Notes.Add("expected one test-city terminus, found " + matches);
                return Entity.Null;
            }
            var selector = new TransportVehicleSelectData(this);
            var q = EntityManager.CreateEntityQuery(TransportVehicleSelectData.GetEntityQueryDesc());
            selector.PreUpdate(this, World.GetExistingSystemManaged<Game.City.CityConfigurationSystem>(),
                               q, Allocator.TempJob, out var preDeps);
            preDeps.Complete();

            var models = new NativeList<VehicleModel>(1, Allocator.TempJob);
            models.Add(new VehicleModel { m_PrimaryPrefab = prefab, m_SecondaryPrefab = Entity.Null });
            var layout = new NativeList<LayoutElement>(16, Allocator.TempJob);
            var capacity = new int2(1, int.MaxValue);
            var cargo = new int2(0, 0);
            // Seeded from the run's start frame, not from the idle counter: a re-run of the same
            // arm must not depend on how many OnUpdate calls happened to elapse first.
            var random = Unity.Mathematics.Random.CreateFromIndex(m_StartFrame ^ 0x9E3779B9u);

            Entity created = Entity.Null;
            var ecb = new EntityCommandBuffer(Allocator.TempJob);
            try
            {
                // A null `source` is deliberate: no TripSource, so no VehicleSpawnSystem step
                // and no dependency on what else is parked in the save.
                var writer = ecb.AsParallelWriter();
                Entity deferred = selector.CreateVehicle(
                    writer, 0, ref random, at, Entity.Null, models,
                    TransportType.Train, EnergyTypes.Fuel, SizeClass.Undefined,
                    PublicTransportPurpose.TransportLine,
                    Game.Economy.Resource.NoResource,
                    ref capacity, ref cargo, parked: false, ref layout);

                if (deferred != Entity.Null)
                {
                    // The marker is what survives playback; the returned `deferred` handle does
                    // not (negative index until the buffer is played). Stamped on the controller
                    writer.AddComponent(0, deferred, new ConsistSpawnMarker());
                }

                ecb.Playback(EntityManager);
            }
            finally
            {
                ecb.Dispose();
                layout.Dispose();
                models.Dispose();
                selector.PostUpdate(default);
                q.Dispose();
            }

            // Resolve the real entity now that the buffer has played back.
            created = FindSpawnedConsist();
            if (created == Entity.Null)
            {
                m_Notes.Add("no entity carries ConsistSpawnMarker after playback: CreateVehicle " +
                            "either returned Null or the prefab is not a multiple-unit train");
                return Entity.Null;
            }

            // The selector is not exclusive: a VehicleModel entry only raises a prefab's pick
            // weight (`TransportVehicleSelectData.cs:451-453`), so the requested prefab has to be
            // read back off the entity rather than assumed from the argument.
            string got = PrefabNameOf(created);
            m_Notes.Add(string.Format(CultureInfo.InvariantCulture,
                "selector returned {0} (index {1}), requested {2}",
                got, created.Index, m_RequestedPrefab));

            if (got != m_RequestedPrefab)
            {
                m_Notes.Add("selector mismatch, refusing to run a substitute");
                return Entity.Null;
            }
            SpaceAtSpawn(created);
            if (!EntityManager.HasComponent<Owner>(created))
                EntityManager.AddComponentData(created, new Owner(home));
            else
                EntityManager.SetComponentData(created, new Owner(home));

            // Aim it at the target node stage 1 picked, so the path is a real run of track
            // in one direction rather than a two-metre shuffle.
            var target = m_TargetNode;
            if (target != Entity.Null)
            {
                if (!EntityManager.HasComponent<Target>(created))
                    EntityManager.AddComponentData(created, new Target(target));
                else
                    EntityManager.SetComponentData(created, new Target(target));

                var owner = EntityManager.GetComponentData<PathOwner>(created);
                owner.m_State |= PathFlags.Obsolete;   // asks the AI for a fresh path
                EntityManager.SetComponentData(created, owner);

                m_Notes.Add(string.Format(CultureInfo.InvariantCulture,
                    "consist target set to track node {0}", target));
            }
            else
            {
                m_Notes.Add("stage 1 found no target node; the consist cannot be aimed");
            }

            return created;
        }

        /// <summary>
        /// The one entity carrying <see cref="ConsistSpawnMarker"/>, or `Entity.Null`.
        ///
        /// Exactly one, deliberately: the arm file is single-use, so a healthy run creates
        /// exactly one consist. If more than one ever appears the run is not trustworthy, and
        /// picking the first would hide that - so the count is reported and the ambiguity is
        /// refused by the caller's prefab read-back.
        /// </summary>
        private Entity FindSpawnedConsist()
        {
            var q = EntityManager.CreateEntityQuery(
                ComponentType.ReadOnly<ConsistSpawnMarker>(),
                ComponentType.Exclude<Deleted>());
            Entity found = Entity.Null;
            int count = 0;
            using (var ents = q.ToEntityArray(Allocator.TempJob))
            {
                count = ents.Length;
                if (count == 1) found = ents[0];
            }
            q.Dispose();
            if (count > 1)
                m_Notes.Add("ambiguous spawn: " + count.ToString(CultureInfo.InvariantCulture) +
                            " entities carry ConsistSpawnMarker");
            return found;
        }

        // Only during SpawnConsist, before the first navigation tick. On the fixture's
        // double track the inner rail is ~1.6 m inside the nominal 60 m ring. Place each
        // member along a chord, using its real bogie, attach offsets and orientation.
        // This is a starting estimate; the engine must resolve actual TrackLanes.
        private void SpaceAtSpawn(Entity controller)
        {
            var layout = EntityManager.GetBuffer<LayoutElement>(controller, true);
            var heights = World.GetExistingSystemManaged<TerrainSystem>().GetHeightData(waitForPending: true);
            const float railRadius = kRadius - 1.6f;
            float angle = 0f;
            for (int i = 0; i < layout.Length; i++)
            {
                var vehicle = layout[i].m_Vehicle;
                var prefab = EntityManager.GetComponentData<PrefabRef>(vehicle).m_Prefab;
                var data = EntityManager.GetComponentData<TrainData>(prefab);
                bool reversed = (EntityManager.GetComponentData<Game.Vehicles.Train>(vehicle).m_Flags &
                                 Game.Vehicles.TrainFlags.Reversed) != 0;
                float bogie = math.csum(data.m_BogieOffsets) * 0.5f;
                float radius = math.sqrt(railRadius * railRadius - bogie * bogie);
                float2 ends = reversed ? data.m_AttachOffsets.yx : data.m_AttachOffsets;
                if (i != 0) angle -= math.atan2(ends.x, radius);
                float c = math.cos(angle), s = math.sin(angle);
                float3 pos = new float3(kCentre.x + c * radius, 0f, kCentre.y + s * radius);
                pos.y = TerrainUtils.SampleHeight(ref heights, pos);
                var fwd = new float3(-s, 0f, c) * (reversed ? -1f : 1f);
                var rotation = quaternion.LookRotationSafe(fwd, new float3(0f, 1f, 0f));
                EntityManager.SetComponentData(vehicle, new Transform(pos, rotation));
                angle -= math.atan2(ends.y, radius);
            }
        }

        /// <summary>How many rail nodes exist.</summary>
        private int CountTrainTrackNodes()
        {
            var q = EntityManager.CreateEntityQuery(
                ComponentType.ReadOnly<Node>(),
                ComponentType.ReadOnly<TrainTrack>(),
                ComponentType.Exclude<Deleted>());
            int n = q.CalculateEntityCount();
            q.Dispose();
            return n;
        }

        /// <summary>Nearest rail `Node` to `near`, or `Entity.Null` when none is within `maxDist`.</summary>
        private Entity FindNearestTrackNode(float3 near, float maxDist)
        {
            var q = EntityManager.CreateEntityQuery(
                ComponentType.ReadOnly<Node>(),
                ComponentType.ReadOnly<TrainTrack>(),
                ComponentType.Exclude<Deleted>());
            Entity best = Entity.Null;
            float bestD = maxDist * maxDist;
            using (var ents = q.ToEntityArray(Allocator.TempJob))
            {
                for (int i = 0; i < ents.Length; i++)
                {
                    float d = math.distancesq(EntityManager.GetComponentData<Node>(ents[i]).m_Position, near);
                    if (d <= bestD) { bestD = d; best = ents[i]; }
                }
            }
            q.Dispose();
            return best;
        }

        // ---- stage 3: sample the consist ---------------------------------------

        /// <summary>
        /// THE ACCEPTANCE TEST. A vehicle that exists is not evidence, and a vehicle that
        /// moved is not evidence either unless it is *our* vehicle: the old version of this
        /// stage sampled "the first Train in the world" and duly reported a stationary
        /// vanilla engine as a success.
        ///
        /// So every sample is anchored on `m_Consist`, the controller this run created, and
        /// records what an outside check needs to disbelieve it: the controller's own
        /// `(index, version)`, whether it still exists, whether it is parked, its position,
        /// its speed and odometer, and the length of its `LayoutElement`.
        /// </summary>
        private void StageSampleConsist()
        {
            int first = kWaitSettle + kWaitSpawn;
            if (Elapsed < first) return;

            // Sample at a fixed cadence, and stop once we have enough or have waited out the
            // window. Sampling on a timer rather than "as fast as possible" keeps the two
            // observations far enough apart that the displacement is unambiguous.
            //
            // The cadence is measured in ABSOLUTE simulation frames, the same clock the samples
            // are stamped with. Subtracting an `Elapsed` (which is relative to the arm frame)
            // from a `SimFrame` (which is absolute) yields a number that looks like a gap and is
            // not one; that mistake was in the first draft of this stage.
            uint now = SimulationFrame;
            bool due = m_Samples.Count == 0 ||
                       (long)now - m_Samples[m_Samples.Count - 1].SimFrame >= kSampleSpacing;
            if (due && m_Samples.Count < kMaxSamples)
            {
                m_Samples.Add(ObserveConsist());
                var last = m_Samples[m_Samples.Count - 1];
                m_Notes.Add(string.Format(CultureInfo.InvariantCulture,
                    "sample {0} frame {1}: exists={2} parked={3} pos=({4:F2},{5:F2}) speed={6:F2} layout={7} lane={8}",
                    m_Samples.Count, last.SimFrame, last.Exists, last.Parked,
                    last.Position.x, last.Position.z, last.Speed, last.LayoutLength, last.FrontLane));
            }

            // Finish when we have the full set, or when the window is exhausted. A missing
            // entity is reported rather than retried forever: "it vanished" is an answer.
            bool enough = m_Samples.Count >= kMaxSamples;
            bool timedOut = m_Samples.Count > 0 &&
                            (long)now - m_Samples[0].SimFrame >= (long)kSampleSpacing * (kMaxSamples + 2);
            bool vanished = m_Samples.Count > 0 && !m_Samples[m_Samples.Count - 1].Exists;
            if (enough || timedOut || (vanished && m_Samples.Count >= 2)) m_Stage = 90;
        }

        /// <summary>One observation of the controller, with every field the verdict needs.</summary>
        private Sample ObserveConsist()
        {
            var s = new Sample
            {
                SimFrame = (int)SimulationFrame,
                Controller = m_Consist,
                Position = default,
                Speed = 0f,
                Odometer = 0f,
                LayoutLength = 0,
                Prefab = "none",
                FrontLane = Entity.Null,
                HasTarget = false,
            };

            if (m_Consist == Entity.Null || !EntityManager.Exists(m_Consist))
            {
                s.Exists = false;
                return s;
            }

            s.Exists = true;
            s.Parked = EntityManager.HasComponent<ParkedTrain>(m_Consist);
            s.LayoutLength = EntityManager.HasBuffer<LayoutElement>(m_Consist)
                ? EntityManager.GetBuffer<LayoutElement>(m_Consist, true).Length : 0;
            s.Prefab = PrefabNameOf(m_Consist);

            if (EntityManager.HasComponent<Transform>(m_Consist))
                s.Position = EntityManager.GetComponentData<Transform>(m_Consist).m_Position;
            if (EntityManager.HasComponent<TrainNavigation>(m_Consist))
                s.Speed = EntityManager.GetComponentData<TrainNavigation>(m_Consist).m_Speed;
            if (EntityManager.HasComponent<Odometer>(m_Consist))
                s.Odometer = EntityManager.GetComponentData<Odometer>(m_Consist).m_Distance;

            // The lane is the honest test of "on the rails": a train whose TrainCurrentLane
            // front is null is not occupying track, no matter what its transform says. The
            // navigation system fills this in within 100 m of the track
            // (`TrainNavigationSystem.cs:288`, TryFindCurrentLane).
            if (EntityManager.HasComponent<TrainCurrentLane>(m_Consist))
            {
                var lane = EntityManager.GetComponentData<TrainCurrentLane>(m_Consist).m_Front.m_Lane;
                if (lane != Entity.Null && EntityManager.HasComponent<Game.Net.TrackLane>(lane)) s.FrontLane = lane;
            }
            if (EntityManager.HasComponent<Target>(m_Consist))
                s.TargetNode = EntityManager.GetComponentData<Target>(m_Consist).m_Target;
            s.HasTarget = s.TargetNode != Entity.Null && EntityManager.Exists(s.TargetNode);
            if (EntityManager.HasComponent<PathOwner>(m_Consist))
                s.PathState = EntityManager.GetComponentData<PathOwner>(m_Consist).m_State.ToString();
            if (EntityManager.HasBuffer<PathElement>(m_Consist))
                s.PathLength = EntityManager.GetBuffer<PathElement>(m_Consist, true).Length;

            return s;
        }

        /// <summary>
        /// The simulation's own frame counter. Elapsed time is derived from this, not from a
        /// wall clock or an assumed frame rate: `SimulationSystem.frameIndex` is what every
        /// game system schedules against, and the mod's `m_Frame` is just a count of
        /// `OnUpdate` calls, which pauses and speed changes bend.
        /// </summary>
        private uint SimulationFrame
        {
            get
            {
                var sim = World.GetExistingSystemManaged<SimulationSystem>();
                return sim.frameIndex;
            }
        }

        // ---- report -------------------------------------------------------------

        /// <summary>
        /// The report the Python side judges. Every value is a read-back from the live world;
        /// nothing is asserted from intent.
        ///
        /// The two clocks are reported under different names on purpose: `updates` counts this
        /// system's own `OnUpdate` calls, which is not a clock, and `simFrame` is
        /// `SimulationSystem.frameIndex`, which is. The verdict measures motion only in
        /// `simFrame`, and keeping both visible is what stops a future reader from subtracting
        /// one from the other.
        /// </summary>
        private Dictionary<string, object> BuildReport()
        {
            var r = new Dictionary<string, object>();
            r["schema"] = kSchema;
            r["stage"] = m_Stage;
            r["updates"] = m_Frame;
            r["simFrame"] = (int)SimulationFrame;
            r["elapsedSimFrames"] = Elapsed;
            r["requestedPrefab"] = m_RequestedPrefab;
            r["trainMaxSpeed"] = TrainMaxSpeedOf(m_Consist);
            // The acceleration is what bounds honest motion from rest: the checker uses it to
            // compute how far a real train COULD have gone in the sampling window, so a
            // displacement that only a teleport can explain is rejected without hard-coding
            // this engine's 1 m/s².
            r["trainAcceleration"] = TrainAccelerationOf(m_Consist);
            r["service"] = BuildServiceReport();
            r["track"] = BuildTrackReport();
            r["consist"] = BuildConsistReport();

            // ---- observations: the controller at several simulation frames -----
            var sampleList = new List<object>();
            for (int i = 0; i < m_Samples.Count; i++)
            {
                var s = m_Samples[i];
                sampleList.Add(new Dictionary<string, object>
                {
                    // (index, version), because an index alone is reused and would let a
                    // despawn/respawn pass as the same train.
                    ["index"] = s.Controller == Entity.Null ? -1 : s.Controller.Index,
                    ["version"] = s.Controller == Entity.Null ? -1 : s.Controller.Version,
                    ["frame"] = s.SimFrame,
                    ["exists"] = s.Exists,
                    ["parked"] = s.Parked,
                    ["hasTarget"] = s.HasTarget,
                    ["target"] = s.HasTarget ? s.TargetNode.ToString() : "none",
                    ["pathState"] = s.PathState ?? "none",
                    ["pathLength"] = s.PathLength,
                    ["position"] = s.Exists
                        ? (object)new Dictionary<string, object>
                            { ["x"] = s.Position.x, ["y"] = s.Position.y, ["z"] = s.Position.z }
                        : "none",
                    ["speed"] = s.Speed,
                    ["odometer"] = s.Odometer,
                    ["layoutLength"] = s.LayoutLength,
                    ["prefab"] = s.Prefab,
                    // The lane the train is standing on. Non-null means it is on the rails;
                    // a moving train with a null lane would be a transform-only illusion.
                    ["frontLane"] = s.FrontLane == Entity.Null ? "none" : s.FrontLane.ToString(),
                });
            }
            r["samples"] = sampleList;

            if (m_Samples.Count >= 2)
            {
                var a = m_Samples[0];
                var b = m_Samples[m_Samples.Count - 1];
                r["deltaMetres"] = math.distance(a.Position, b.Position);
                r["deltaSimFrames"] = b.SimFrame - a.SimFrame;
            }

            // The client polls the file until this is true. Without it a checkpoint written
            // mid-run reads as a finished run that merely happened to be mid-run.
            r["final"] = m_Stage >= 99;
            r["notes"] = string.Join(" | ", m_Notes);
            return r;
        }

        /// <summary>
        /// The rail the run used, as identities rather than coordinates: a reader can then ask
        /// "was the anchor really a track node" instead of trusting a position that was never
        /// tied to anything.
        /// </summary>
        private Dictionary<string, object> BuildTrackReport()
        {
            var t = new Dictionary<string, object>();
            t["trainTrackNodes"] = CountTrainTrackNodes();
            t["anchor"] = m_AnchorNode == Entity.Null ? "none" : m_AnchorNode.ToString();
            t["target"] = m_TargetNode == Entity.Null ? "none" : m_TargetNode.ToString();
            t["runDistance"] = m_RunDistance;
            return t;
        }

        /// <summary>
        /// How the consist came to exist, said plainly.
        ///
        /// `controlled` means this system created the train, gave it an owner and aimed it at a
        /// real track node; the game's vehicle AI then drives it. `dispatched` would mean a
        /// transport line picked it out of a depot and sent it on a route — which is a stronger
        /// claim and is NOT what this system does. The distinction is reported so a reader (or a
        /// checker) can never mistake the weaker evidence for the stronger.
        /// </summary>
        private Dictionary<string, object> BuildServiceReport()
        {
            var s = new Dictionary<string, object>();
            s["mode"] = m_ServiceMode;
            s["dispatched"] = m_ServiceMode == "dispatched";
            s["controlled"] = m_ServiceMode == "controlled";
            s["hasCurrentRoute"] = m_Consist != Entity.Null && EntityManager.Exists(m_Consist) &&
                                   EntityManager.HasComponent<CurrentRoute>(m_Consist);
            // A fixture home does not prove a dispatched service.
            Entity owner = Entity.Null;
            if (m_Consist != Entity.Null && EntityManager.Exists(m_Consist) &&
                EntityManager.HasComponent<Owner>(m_Consist))
                owner = EntityManager.GetComponentData<Owner>(m_Consist).m_Owner;
            s["owner"] = owner == Entity.Null ? "none" : owner.ToString();
            s["ownerPrefab"] = owner != Entity.Null && EntityManager.Exists(owner) ? PrefabNameOf(owner) : "none";
            s["ownerIsSelf"] = owner == m_Consist && m_Consist != Entity.Null;
            s["ownerIsDepot"] = owner != Entity.Null && EntityManager.Exists(owner) &&
                                EntityManager.HasComponent<Game.Buildings.TransportDepot>(owner);
            return s;
        }

        /// <summary>
        /// The `LayoutElement` buffer, member by member, with each member's own prefab name and
        /// the controller it points at.
        ///
        /// This buffer *is* the consist: `TransportVehicleSelectData.CreateVehicle` fills it,
        /// placing the controller first and then one entry per `VehicleCarriageElement`, and
        /// every train system walks it to decide what the train is made of. Reading it back is
        /// the difference between "a train exists" and "this train is the port", so the report
        /// carries the members' own `(index, version)` rather than just a count.
        /// </summary>
        private Dictionary<string, object> BuildConsistReport()
        {
            var c = new Dictionary<string, object>();
            int ctrlIndex = m_Consist == Entity.Null ? -1 : m_Consist.Index;
            int ctrlVersion = m_Consist == Entity.Null ? -1 : m_Consist.Version;
            c["controller"] = new Dictionary<string, object>
            {
                ["index"] = ctrlIndex,
                ["version"] = ctrlVersion,
                ["prefab"] = m_Consist == Entity.Null || !EntityManager.Exists(m_Consist)
                    ? "none" : PrefabNameOf(m_Consist),
            };

            var members = new List<object>();
            if (m_Consist != Entity.Null && EntityManager.Exists(m_Consist) &&
                EntityManager.HasBuffer<LayoutElement>(m_Consist))
            {
                var layout = EntityManager.GetBuffer<LayoutElement>(m_Consist, true);
                c["layoutLength"] = layout.Length;
                for (int i = 0; i < layout.Length; i++)
                {
                    var m = layout[i].m_Vehicle;
                    var entry = new Dictionary<string, object>();
                    if (m == Entity.Null || !EntityManager.Exists(m))
                    {
                        // A member that vanished is the loudest possible failure; it must not
                        // be skipped, or the layout would look short for an innocent reason.
                        entry["index"] = -1;
                        entry["version"] = -1;
                        entry["prefab"] = "missing";
                        entry["controller"] = -1;
                        entry["parked"] = true;
                    }
                    else
                    {
                        entry["index"] = m.Index;
                        entry["version"] = m.Version;
                        entry["prefab"] = PrefabNameOf(m);
                        entry["controller"] = EntityManager.HasComponent<Controller>(m)
                            ? EntityManager.GetComponentData<Controller>(m).m_Controller.Index : -1;
                        entry["controllerVersion"] = EntityManager.HasComponent<Controller>(m)
                            ? EntityManager.GetComponentData<Controller>(m).m_Controller.Version : -1;
                        entry["parked"] = EntityManager.HasComponent<ParkedTrain>(m);
                        var xyz = EntityManager.GetComponentData<Transform>(m).m_Position;
                        entry["position"] = new Dictionary<string, object>
                            { ["x"] = xyz.x, ["y"] = xyz.y, ["z"] = xyz.z };
                        var lane = EntityManager.GetComponentData<TrainCurrentLane>(m).m_Front.m_Lane;
                        entry["onTrack"] = lane != Entity.Null && EntityManager.HasComponent<Game.Net.TrackLane>(lane);
                    }
                    members.Add(entry);
                }
            }
            else
            {
                c["layoutLength"] = 0;
            }
            c["members"] = members;
            return c;
        }

        /// <summary>
        /// Top speed from the prefab's own `TrainData`, in m/s, or 0 when there is no train.
        ///
        /// Read from the prefab rather than hard-coded: the checker uses it to bound "how far
        /// could this have travelled in that many frames", and a hard-coded 24 m/s would go
        /// quietly wrong the day a different engine is ported.
        /// </summary>
        private float TrainMaxSpeedOf(Entity e)
        {
            if (e == Entity.Null || !EntityManager.Exists(e)) return 0f;
            if (!EntityManager.HasComponent<PrefabRef>(e)) return 0f;
            var prefab = EntityManager.GetComponentData<PrefabRef>(e).m_Prefab;
            if (prefab == Entity.Null || !EntityManager.Exists(prefab)) return 0f;
            return EntityManager.HasComponent<TrainData>(prefab)
                ? EntityManager.GetComponentData<TrainData>(prefab).m_MaxSpeed : 0f;
        }

        /// <summary>
        /// Acceleration from the prefab's own `TrainData`, in m/s², or 0 when unknown.
        ///
        /// `TrainNavigationSystem` accelerates through
        /// `VehicleUtils.CalculateSpeedRange` (`Game.Vehicles/VehicleUtils.cs:795`), whose
        /// optimistic bound is `currentSpeed + m_Acceleration * timeStep`, so this is the number
        /// that says how much distance a real train can put behind it in a given window.
        /// </summary>
        private float TrainAccelerationOf(Entity e)
        {
            if (e == Entity.Null || !EntityManager.Exists(e)) return 0f;
            if (!EntityManager.HasComponent<PrefabRef>(e)) return 0f;
            var prefab = EntityManager.GetComponentData<PrefabRef>(e).m_Prefab;
            if (prefab == Entity.Null || !EntityManager.Exists(prefab)) return 0f;
            return EntityManager.HasComponent<TrainData>(prefab)
                ? EntityManager.GetComponentData<TrainData>(prefab).m_Acceleration : 0f;
        }

        /// <summary>
        /// Stage 90: write `consist.result.json` once, then idle forever. Writing is the only
        /// side effect that leaves the game, and it happens whether or not the run succeeded
        /// — a report that says `moved: false` and why is worth more than a log line saying
        /// nothing happened. The request file is cleared on the way out, as the builder does.
        /// </summary>
        private void Report()
        {
            if (m_ReportRequested)
            {
                var r = BuildReport();
                Control.WriteConsistResult(ToJson(r));
                Control.ClearConsistRequest();
                object delta = r.ContainsKey("deltaMetres") ? r["deltaMetres"] : "n/a";
                object ticks = r.ContainsKey("deltaSimFrames") ? r["deltaSimFrames"] : "n/a";
                object notes = r.ContainsKey("notes") ? r["notes"] : "";
                Mod.log.Info(string.Format("consist report written: delta={0} simFrames={1} notes={2}",
                                           delta, ticks, notes));
            }
            m_Frame = -1;   // back to idle: the arm is already burnt, so nothing re-runs
        }

        // ---- helpers ------------------------------------------------------------

        private static string Fmt(float3 p) =>
            string.Format(CultureInfo.InvariantCulture, "{0:F2},{1:F2},{2:F2}", p.x, p.y, p.z);



        private float3[] RingPositions(ref TerrainHeightData heights)
        {
            var ring = new float3[kSegments];
            for (int i = 0; i < kSegments; i++)
            {
                float a = i * (2f * math.PI / kSegments);
                var p = new float3(kCentre.x + math.cos(a) * kRadius, 0f, kCentre.y + math.sin(a) * kRadius);
                p.y = TerrainUtils.SampleHeight(ref heights, p);
                ring[i] = p;
            }
            return ring;
        }




        private Entity FindPrefabEntity(string name, bool train = true)
        {
            var ps = World.GetExistingSystemManaged<PrefabSystem>();
            var q = EntityManager.CreateEntityQuery(ComponentType.ReadOnly<PrefabData>(),
                train ? ComponentType.ReadOnly<TrainData>() : ComponentType.ReadOnly<ObjectData>());
            Entity found = Entity.Null;
            using (var entities = q.ToEntityArray(Allocator.TempJob))
            {
                foreach (var e in entities)
                {
                    PrefabBase p;
                    try { p = ps.GetPrefab<PrefabBase>(e); } catch { continue; }
                    if (p != null && string.Equals(p.name, name, StringComparison.OrdinalIgnoreCase))
                    { found = e; break; }
                }
            }
            q.Dispose();
            return found;
        }

        private string PrefabNameOf(Entity e) =>
            EntityManager.HasComponent<PrefabRef>(e)
                ? PrefabNameOfEntity(EntityManager.GetComponentData<PrefabRef>(e).m_Prefab) : "?";

        private string PrefabNameOfEntity(Entity prefab)
        {
            if (prefab == Entity.Null) return "null";
            var ps = World.GetExistingSystemManaged<PrefabSystem>();
            try { return ps.GetPrefab<PrefabBase>(prefab)?.name ?? prefab.ToString(); }
            catch { return prefab.ToString(); }
        }

        private int CountAll<T>() where T : unmanaged, IComponentData
        {
            var q = EntityManager.CreateEntityQuery(ComponentType.ReadOnly<T>());
            int n = q.CalculateEntityCount();
            q.Dispose();
            return n;
        }

        /// <summary>
        /// Serialise the report. Recursive because the report carries the consist as a list of
        /// per-carriage objects and the samples as a list of per-observation objects: the old
        /// flat-only version wrote `null` for anything it did not recognise, which would have
        /// silently deleted the very evidence the verdict reads.
        /// </summary>
        private static string ToJson(Dictionary<string, object> d)
        {
            var sb = new StringBuilder();
            WriteJson(sb, d);
            return sb.ToString();
        }

        private static void WriteJson(StringBuilder sb, object value)
        {
            switch (value)
            {
                case null: sb.Append("null"); break;
                case bool b: sb.Append(b ? "true" : "false"); break;
                case int i: sb.Append(i.ToString(CultureInfo.InvariantCulture)); break;
                case long l: sb.Append(l.ToString(CultureInfo.InvariantCulture)); break;
                case float f: sb.Append(f.ToString("F3", CultureInfo.InvariantCulture)); break;
                case double dd: sb.Append(dd.ToString("F3", CultureInfo.InvariantCulture)); break;
                case string s: sb.Append('"').Append(Esc(s)).Append('"'); break;
                case Dictionary<string, object> dict:
                {
                    sb.Append('{');
                    bool firstEntry = true;
                    foreach (var kv in dict)
                    {
                        if (!firstEntry) sb.Append(',');
                        firstEntry = false;
                        sb.Append('"').Append(Esc(kv.Key)).Append("\":");
                        WriteJson(sb, kv.Value);
                    }
                    sb.Append('}');
                    break;
                }
                case System.Collections.IEnumerable seq:
                {
                    sb.Append('[');
                    bool firstItem = true;
                    foreach (var item in seq)
                    {
                        if (!firstItem) sb.Append(',');
                        firstItem = false;
                        WriteJson(sb, item);
                    }
                    sb.Append(']');
                    break;
                }
                default: sb.Append("null"); break;
            }
        }

        private static string Esc(string s) =>
            s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\n", " ");
    }
}
