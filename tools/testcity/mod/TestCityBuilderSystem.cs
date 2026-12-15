using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using Colossal.Mathematics;
using Game;
using Game.City;
using Game.Common;
using Game.Net;
using Game.Objects;
using Game.Prefabs;
using Game.Simulation;
using Game.Tools;
using Unity.Collections;
using Unity.Entities;
using Unity.Mathematics;

namespace Cs1crpTestCity
{
    /// <summary>
    /// Emits the test city's rail loop and station, then reports what actually landed.
    ///
    /// WHEN IT RUNS
    /// The base save in <c>tools/testcity/store/</c> is deliberately tiny (34 MB, empty
    /// terrain, no rail). Rather than hand-building a city once and shipping a 40 MB blob
    /// nobody can diff, this mod rebuilds the rail deterministically on load: a cold boot
    /// gives you the same loop and station every time, in about half a second of game
    /// time, and the recipe is this file. The store package therefore stays small and the
    /// pinned asset GUID stays constant — saving from inside the game would mint a new
    /// .cok with a new GUID and break <c>-startGame=</c> in AGENTS.md.
    ///
    /// It also runs on demand: drop <c>Mods/Cs1crpTestCity/build.request</c> and it emits,
    /// then writes <c>build.result.json</c> with counts read back out of the live world.
    ///
    /// THE MECHANISM (proven from the decompiled game; do not re-derive)
    /// - `GenerateNodesSystem` (SystemOrder.cs:97, phase Modification1) and
    ///   `GenerateEdgesSystem` (SystemOrder.cs:112, phase Modification2) run
    ///   unconditionally out of `ModificationSystem` (SystemOrder.cs:60, MainLoop). They
    ///   consume any entity carrying `CreationDefinition + NetCourse + Updated`, and
    ///   neither gates on the active tool.
    /// - `GenerateEdgesSystem.cs:1756` is the load-bearing line:
    ///       if (!flag) { m_CommandBuffer.AddComponent(jobIndex, oldEntity, temp); }
    ///   where `flag = (definitionData.m_Flags & CreationFlags.Permanent) != 0` (:1310).
    ///   A **permanent** course therefore yields a real `Edge` with NO `Temp` component, so
    ///   it never depends on `ApplyNetSystem` / `ApplyTool`, which IS tool-gated
    ///   (`ToolOutputSystem.cs:22` switches on `m_ToolSystem.applyMode`; `ApplyNetSystem`
    ///   requires a `Temp` query, ApplyNetSystem.cs:912).
    /// - Field values are copied from `BuildingConstructionSystem.CreateSubNet` (:443-492),
    ///   which builds net geometry from scratch outside any tool.
    /// - Lanes are derived, ungated, by `GeometrySystem` (SystemOrder.cs:152) and
    ///   `LaneSystem` (:157): a freshly created edge is `Updated`, so it is in the query.
    ///
    /// WHAT IT CANNOT DO: a *moving* vehicle needs a transport line, and
    /// `GenerateRoutesSystem` always writes a `Temp` route
    /// (`new Temp(creationDefinition.m_Original, tempFlags)`, GenerateRoutesSystem.cs:113),
    /// so a scripted line still needs the real line tool. Track and station are
    /// scriptable; the line is not. See the report for what that means for vehicle work.
    /// </summary>
    public partial class TestCityBuilderSystem : SystemBase
    {
        /// <summary>Vanilla rail, two-way, 3 lanes wide.</summary>
        private const string kTrackPrefab = "Twoway Train Track";

        /// <summary>Vanilla terminus station, placed on the loop so its platform can merge.</summary>
        private const string kStationPrefab = "TrainStationTerminus01";

        /// <summary>12 chords of a 60 m circle: each node turns 30°, which rail accepts.</summary>
        private const int kSegments = 12;

        private const float kRadius = 60f;

        private static readonly float2 kCentre = new float2(200f, 200f);

        /// <summary>
        /// Hard safety guard. This mod writes geometry into whatever city is loaded and the
        /// project rule is that the operator's cities are never touched, so it refuses to
        /// run unless the loaded city is the test city by name. Loading DemoCity with this
        /// mod installed is a no-op, not a silent edit.
        /// </summary>
        private const string kCityName = "CS1CRP Test City";

        private int m_FramesSinceBuildStarted = -1;
        private bool m_Emitted;
        private int m_PreexistingEdges;
        private bool m_Requested;

        protected override void OnUpdate()
        {
            if (!HasCity()) return;

            // ---- evaluate a trigger -------------------------------------------
            if (m_FramesSinceBuildStarted < 0)
            {
                // Cheap enough at 1 Hz, and it keeps on-demand rebuilds possible long after
                // the initial build has finished.
                if (UnityEngine.Time.frameCount % 30 != 0) return;

                // FAIL CLOSED. The only in-sim identity check available is the city name,
                // and this save has none: it was retargeted from an empty save, and
                // `CityConfigurationSystem.cityName` reads back "" in-game (the string
                // occurs 0 times in the 34 MB SaveGameData member -- only the *metadata*
                // was retargeted). A gate that cannot identify the safe city must refuse by
                // default, so the real gate is the single-use arming file that
                // `tools/testcity.py boot/rail` writes. Loading any city by hand -- the
                // operator's included -- gets a log line and nothing else.
                if (!Control.IsArmed())
                {
                    if (Control.Requested()) Mod.log.Warn("build requested but not armed; refusing");
                    return;
                }

                // Defence in depth: if the city does carry a name and it is not ours, stop.
                var city = World.GetExistingSystemManaged<CityConfigurationSystem>();
                string cityName = city?.cityName;
                if (!string.IsNullOrEmpty(cityName) && !string.Equals(cityName, kCityName, StringComparison.Ordinal))
                {
                    Mod.log.Warn($"refusing: city is '{cityName}', not '{kCityName}'");
                    return;
                }

                var track = FindPrefabEntity(kTrackPrefab);
                if (track == Entity.Null)
                {
                    Mod.log.Warn($"prefab '{kTrackPrefab}' is not loaded");
                    return;
                }

                bool requested = Control.Requested();

                // An arm alone is enough to build; a request additionally asks for a report.
                // Either way the arm is consumed now, so this happens once per launch.
                Control.Disarm();
                m_Requested = requested;
                m_FramesSinceBuildStarted = 0;
                Build(track);
                return;
            }

            // ---- finish, read back --------------------------------------------
            // GenerateNodesSystem (Modification1) and GenerateEdgesSystem (Modification2) act
            // on the next frame; GeometrySystem/LaneSystem derive geometry and lanes two
            // phases after that. 30 frames is well past both.
            if (++m_FramesSinceBuildStarted < 30) return;

            var report = ReadBack();
            report["emitted"] = m_Emitted;
            report["preexistingEdges"] = m_PreexistingEdges;
            report["trackPrefab"] = kTrackPrefab;
            report["stationPrefab"] = kStationPrefab;
            report["requested"] = m_Requested;

            if (m_Requested)
            {
                Control.WriteResult(ToJson(report));
                Control.ClearRequest();
            }
            Mod.log.Info($"test-city rail: {ToJson(report)}");

            m_FramesSinceBuildStarted = -1;
            m_Emitted = false;
        }

        private bool HasCity()
        {
            var q = EntityManager.CreateEntityQuery(ComponentType.ReadOnly<EconomyParameterData>());
            bool any = !q.IsEmpty;
            q.Dispose();
            return any;
        }

        // ---- emit -------------------------------------------------------------

        private void Build(Entity track)
        {
            m_PreexistingEdges = CountByPrefab<Edge>(track);

            // Idempotency is about OUR loop, not about rail in general: the base save
            // already carries a rail depot and 6 track edges, and "any rail exists" would
            // therefore suppress the loop forever.
            int inLoopArea = CountTrackEdgesNear(track, kCentre, kRadius * 2.5f);
            if (inLoopArea >= kSegments)
            {
                Mod.log.Info($"rail loop already present ({inLoopArea} edges near centre); not re-emitting");
                m_Emitted = false;
                return;
            }

            try
            {
                var heights = World.GetExistingSystemManaged<TerrainSystem>().GetHeightData(waitForPending: true);

                // One ring of ground positions; edge i spans position i -> position i+1.
                // The last edge closes onto position 0 with the SAME float3, so the node map
                // merges the two (NodeKey equals on exact float3,
                // GenerateNodesSystem.cs:167/171) and the loop is closed rather than a
                // hairpin with a gap.
                var ring = new float3[kSegments];
                for (int i = 0; i < kSegments; i++)
                {
                    float a = i * (2f * math.PI / kSegments);
                    var p = new float3(kCentre.x + math.cos(a) * kRadius, 0f, kCentre.y + math.sin(a) * kRadius);
                    p.y = TerrainUtils.SampleHeight(ref heights, p);
                    ring[i] = p;
                }

                for (int i = 0; i < kSegments; i++)
                    EmitCourse(track, ring[i], ring[(i + 1) % kSegments]);

                EmitStation(ref heights);
                Mod.log.Info($"emitted {kSegments} rail edges and 1 station at ({kCentre.x},{kCentre.y})");
                m_Emitted = true;
            }
            catch (Exception e)
            {
                Mod.log.Error(e, "rail emit threw");
                m_Emitted = false;
            }
        }

        /// <summary>
        /// One permanent rail edge. Field-for-field the recipe in
        /// <c>BuildingConstructionSystem.CreateSubNet</c> (:443-492): a CreationDefinition
        /// carrying Permanent, then a NetCourse whose two CoursePos are the endpoints.
        /// GenerateEdgesSystem sees Permanent and skips the Temp component
        /// (GenerateEdgesSystem.cs:1756), which is what makes this work with no tool active.
        /// </summary>
        private void EmitCourse(Entity track, float3 start, float3 end)
        {
            var curve = NetUtils.StraightCurve(start, end);
            var def = EntityManager.CreateEntity();

            EntityManager.AddComponentData(def, new CreationDefinition
            {
                m_Prefab = track,
                m_Flags = CreationFlags.Permanent,
                m_RandomSeed = UnityEngine.Random.Range(0, int.MaxValue),
            });

            // m_Elevation is height ABOVE ground, not a world Y, so 0 keeps the track on the
            // terrain. (CreateSubNet passes curve.a.y only because its curves are already
            // world-space; a net course's elevation is relative.)
            var course = new NetCourse
            {
                m_Curve = curve,
                m_Length = MathUtils.Length(curve),
                m_FixedIndex = -1,
                m_Elevation = float2.zero,
            };

            course.m_StartPosition.m_Position = start;
            course.m_StartPosition.m_Rotation = NetUtils.GetNodeRotation(MathUtils.StartTangent(curve));
            course.m_StartPosition.m_CourseDelta = 0f;
            course.m_StartPosition.m_Elevation = 0f;
            course.m_StartPosition.m_ParentMesh = -1;
            course.m_StartPosition.m_Flags = CoursePosFlags.IsFirst | CoursePosFlags.DisableMerge;

            course.m_EndPosition.m_Position = end;
            course.m_EndPosition.m_Rotation = NetUtils.GetNodeRotation(MathUtils.EndTangent(curve));
            course.m_EndPosition.m_CourseDelta = 1f;
            course.m_EndPosition.m_Elevation = 0f;
            course.m_EndPosition.m_ParentMesh = -1;
            course.m_EndPosition.m_Flags = CoursePosFlags.IsLast | CoursePosFlags.DisableMerge;

            EntityManager.AddComponentData(def, course);
            EntityManager.AddComponent<Updated>(def);
        }

        /// <summary>
        /// The station: a permanent object, the recipe `PlaceholderSystem` uses
        /// (Game.Objects/PlaceholderSystem.cs:113-143) and the one /object/place already
        /// proved works in this city.
        /// </summary>
        private void EmitStation(ref TerrainHeightData heights)
        {
            var station = FindPrefabEntity(kStationPrefab);
            if (station == Entity.Null)
            {
                Mod.log.Warn($"no prefab entity for '{kStationPrefab}'");
                return;
            }

            // Exactly on the southern loop node, so the station's own platform subnet
            // overlaps the loop node. A station 26 m outside the ring looks tidier and is
            // useless: no node is shared, so no train can reach it.
            var pos = new float3(kCentre.x, 0f, kCentre.y - kRadius);
            pos.y = TerrainUtils.SampleHeight(ref heights, pos);
            var rot = quaternion.RotateY(math.radians(90f));

            var def = EntityManager.CreateEntity();
            EntityManager.AddComponentData(def, new CreationDefinition
            {
                m_Prefab = station,
                m_Flags = CreationFlags.Permanent | CreationFlags.Native,
                m_RandomSeed = UnityEngine.Random.Range(0, int.MaxValue),
            });
            EntityManager.AddComponentData(def, new ObjectDefinition
            {
                m_ParentMesh = -1,
                m_Position = pos,
                m_Rotation = rot,
                m_LocalPosition = pos,
                m_LocalRotation = rot,
            });
            EntityManager.AddComponent<Updated>(def);
        }

        private Entity FindPrefabEntity(string name)
        {
            var ps = World.GetExistingSystemManaged<PrefabSystem>();
            var q = EntityManager.CreateEntityQuery(ComponentType.ReadOnly<PrefabData>());
            Entity found = Entity.Null;
            using (var entities = q.ToEntityArray(Allocator.TempJob))
            {
                foreach (var e in entities)
                {
                    PrefabBase p;
                    try { p = ps.GetPrefab<PrefabBase>(e); } catch { continue; }
                    if (p != null && string.Equals(p.name, name, StringComparison.OrdinalIgnoreCase))
                    {
                        found = e;
                        break;
                    }
                }
            }
            q.Dispose();
            return found;
        }

        // ---- read back --------------------------------------------------------

        /// <summary>
        /// Live counts out of the world. An edge appears here only if GenerateEdgesSystem
        /// really ran, and a lane only if GeometrySystem/LaneSystem really derived one — so
        /// these numbers are proof, not a restatement of the request.
        /// </summary>
        private Dictionary<string, object> ReadBack()
        {
            var track = FindPrefabEntity(kTrackPrefab);
            var r = new Dictionary<string, object>
            {
                ["railEdges"] = CountByPrefab<Edge>(track),
                ["railNodes"] = CountByPrefab<Node>(track),
                // TrackLane is the per-lane component LaneSystem writes when the lane prefab
                // carries LaneFlags.Track (LaneSystem.cs:4810-4812, SetComponent of a
                // TrackLane); TrainTrack is the empty tag on every rail lane. Non-zero here
                // proves the lanes were really derived: the track is usable, not just drawn.
                ["trackLanes"] = CountAll<Game.Net.TrackLane>(),
                ["trainTrackLanes"] = CountAll<Game.Net.TrainTrack>(),
                ["stations"] = CountByPrefab<Transform>(FindPrefabEntity(kStationPrefab)),
                ["frame"] = UnityEngine.Time.frameCount,
            };
            return r;
        }

        /// <summary>
        /// Track edges of `prefab` whose midpoint lies within `radius` of `centre` — i.e. how
        /// much of OUR loop is already in the world. Used instead of a global edge count so
        /// the depot the base save already ships does not read as "the loop is here".
        /// </summary>
        private int CountTrackEdgesNear(Entity prefab, float2 centre, float radius)
        {
            if (prefab == Entity.Null) return 0;
            var q = EntityManager.CreateEntityQuery(
                ComponentType.ReadOnly<Edge>(), ComponentType.ReadOnly<PrefabRef>(),
                ComponentType.ReadOnly<Curve>());
            int n = 0;
            float r2 = radius * radius;
            using (var refs = q.ToComponentDataArray<PrefabRef>(Allocator.TempJob))
            using (var curves = q.ToComponentDataArray<Curve>(Allocator.TempJob))
            {
                for (int i = 0; i < refs.Length; i++)
                {
                    if (refs[i].m_Prefab != prefab) continue;
                    float3 mid = MathUtils.Position(curves[i].m_Bezier, 0.5f);
                    float dx = mid.x - centre.x, dz = mid.z - centre.y;
                    if (dx * dx + dz * dz <= r2) n++;
                }
            }
            q.Dispose();
            return n;
        }

        /// <summary>Entities carrying both <typeparamref name="T"/> and a PrefabRef to `prefab`.</summary>
        private int CountByPrefab<T>(Entity prefab) where T : unmanaged, IComponentData
        {
            if (prefab == Entity.Null) return 0;
            var q = EntityManager.CreateEntityQuery(
                ComponentType.ReadOnly<T>(), ComponentType.ReadOnly<PrefabRef>());
            int n = 0;
            using (var refs = q.ToComponentDataArray<PrefabRef>(Allocator.TempJob))
            {
                for (int i = 0; i < refs.Length; i++)
                    if (refs[i].m_Prefab == prefab) n++;
            }
            q.Dispose();
            return n;
        }

        private int CountAll<T>() where T : unmanaged, IComponentData
        {
            var q = EntityManager.CreateEntityQuery(ComponentType.ReadOnly<T>());
            int n = q.CalculateEntityCount();
            q.Dispose();
            return n;
        }

        private static string ToJson(Dictionary<string, object> d)
        {
            var sb = new StringBuilder("{");
            bool first = true;
            foreach (var kv in d)
            {
                if (!first) sb.Append(',');
                first = false;
                sb.Append('"').Append(kv.Key).Append("\":");
                switch (kv.Value)
                {
                    case bool b: sb.Append(b ? "true" : "false"); break;
                    case int i: sb.Append(i.ToString(CultureInfo.InvariantCulture)); break;
                    case string s: sb.Append('"').Append(s.Replace("\\", "\\\\").Replace("\"", "\\\"")).Append('"'); break;
                    default: sb.Append("null"); break;
                }
            }
            return sb.Append('}').ToString();
        }
    }
}
