using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Colossal.Logging;
using Game;
using Game.Common;
using Game.Modding;
using Game.SceneFlow;
using Unity.Entities;
using UnityEngine;

namespace Cs1crpTestCity
{
    /// <summary>
    /// Builds the CS1CRP Test City rail loop without a human clicking the rail tool, then
    /// saves the result, so the city is an artifact a script can regenerate.
    ///
    /// WHY THIS EXISTS
    /// The test city shipped with terrain, one dead-end road and power pylons: no rail, no
    /// station. A ported train prefab could be placed on the ground but never sit on track.
    /// This mod emits the net geometry the rail tool would have emitted.
    ///
    /// THE MECHANISM (proven from the decompiled game; do not re-derive)
    /// - `GenerateNodesSystem` (SystemOrder.cs:97, phase Modification1) and
    ///   `GenerateEdgesSystem` (SystemOrder.cs:112, phase Modification2) both run
    ///   unconditionally out of `ModificationSystem` (SystemOrder.cs:60, MainLoop). They
    ///   process any entity carrying `CreationDefinition + NetCourse + Updated`, and
    ///   neither gates on the active tool.
    /// - `GenerateEdgesSystem.cs:1756` is the load-bearing line:
    ///       if (!flag) { m_CommandBuffer.AddComponent(jobIndex, oldEntity, temp); }
    ///   where `flag = (definitionData.m_Flags & CreationFlags.Permanent) != 0` (:1310).
    ///   A **permanent** course therefore yields a real `Edge` with NO `Temp` component, so
    ///   it never depends on `ApplyNetSystem` / `ApplyTool`, which IS tool-gated
    ///   (`ToolOutputSystem.cs:22` switches on `m_ToolSystem.applyMode`; `ApplyNetSystem`
    ///   requires a `Temp` query, ApplyNetSystem.cs:912).
    /// - The field values are copied from `BuildingConstructionSystem.CreateSubNet`
    ///   (:443-492), which builds net geometry from scratch outside any tool, and from
    ///   `NetToolSystem.CreateStraightLine` (:3972-4050).
    /// - Lanes come from `GeometrySystem` (SystemOrder.cs:152, Modification4) and
    ///   `LaneSystem` (:157), both ungated: `LaneSystem.UpdateLanesJob` runs over every
    ///   `SubLane` owner that is `Updated`, which a freshly created edge always is.
    /// - Read back with `/object/list` (no) — with a `PrefabRef` query on `Edge`; see
    ///   `tools/testcity.py rail`.
    ///
    /// WHAT IT CANNOT DO: a *moveable* vehicle needs a transport line, and
    /// `GenerateRoutesSystem` always writes a `Temp` route (`new Temp(creationDefinition.m_Original,
    /// tempFlags)`, GenerateRoutesSystem.cs:113), so a scripted line still needs
    /// `ApplyTool` — i.e. the real line tool. Track and station are scriptable; the line is not.
    /// </summary>
    public class Mod : IMod
    {
        public static ILog log = LogManager.GetLogger($"{nameof(Cs1crpTestCity)}.{nameof(Mod)}").SetShowsErrorsInUI(false);

        public void OnLoad(UpdateSystem updateSystem)
        {
            log.Info(nameof(OnLoad));
            if (GameManager.instance.modManager.TryGetExecutableAsset(this, out var asset))
                log.Info($"Current mod asset at {asset.path}");

            // GameSimulation so the definitions land after the modification phases for this
            // frame; GenerateNodesSystem/GenerateEdgesSystem pick them up on the next one.
            updateSystem.UpdateAt<TestCityBuilderSystem>(SystemUpdatePhase.GameSimulation);

            // The consist pass runs later in the same phase: it places a depot and a line on
            // net geometry, and GameSimulation is after every Modification* phase, so a
            // route it emits is picked up by GenerateRoutesSystem on the following frame.
            updateSystem.UpdateAt<ConsistSystem>(SystemUpdatePhase.GameSimulation);

            // NOT GameSimulation, and the difference is the whole point of the system.
            //
            // `SimulationSystem.OnUpdate` (`Game.Simulation/SimulationSystem.cs:213-286`)
            // sets `selectedSpeed = 0f` when `gameplay.pausedAfterLoading` is set (:213) or
            // while `isGameLoading` (:218), then computes `num` frames to run and only calls
            // `m_UpdateSystem.Update(SystemUpdatePhase.GameSimulation, ...)` inside `if (num != 0)`
            // (:283-290). So while the game is paused -- which includes the paused-at-load
            // case, before any popup has even been drawn -- GameSimulation never runs. A
            // suppression system registered there is unfirable in exactly the state it exists
            // to clear, and its restore would be unfirable too. `MainLoop` is driven by
            // `GameManager.UpdateWorld` (`:2489-2494`) under `shouldUpdateWorld`, i.e. at any
            // state >= WorldReady (:315-324) regardless of the simulation speed.
            //
            // This is the only phase change; the builder and the consist pass stay in
            // GameSimulation on purpose (they must run between simulation frames).
            updateSystem.UpdateAt<SuppressBlockingPopupsSystem>(SystemUpdatePhase.MainLoop);
        }

        public void OnDispose()
        {
            log.Info(nameof(OnDispose));
        }
    }

    /// <summary>The control files this mod reads and writes, beside the canonical save.</summary>
    internal static class Control
    {
        public static string dir => Path.Combine(Application.persistentDataPath, "Mods", "Cs1crpTestCity");

        public static string request => Path.Combine(dir, "build.request");

        /// <summary>
        /// Single-use arming file. The mod will not touch geometry in a city unless this
        /// exists, and consuming it deletes it.
        ///
        /// Why arming instead of checking the city's identity: `CS1CRP Test City` was
        /// retargeted from an empty save, and that save never had a city *name* in its
        /// simulation data — `CityConfigurationSystem.cityName` reads back "" in-game, and
        /// the string appears 0 times in the 34 MB `SaveGameData` member. So there is no
        /// in-sim field that reliably says "this is the test city". A gate that cannot
        /// identify the safe city must fail closed: without an armed file, a city loaded by
        /// hand from the main menu — DemoCity included — gets nothing but a log line.
        /// </summary>
        public static string arm => Path.Combine(dir, "arm");

        public static string result => Path.Combine(dir, "build.result.json");

        /// <summary>
        /// The consist pass gets its own arm file rather than sharing the builder's.
        ///
        /// The builder consumes its own arm on load. Once the ring and station
        /// exist, a separate request and arm permit one controlled train run
        /// in the same boot. Neither verb may consume the other's credential.
        /// </summary>
        public static string consistArm => Path.Combine(dir, "consist.arm");

        public static string consistRequest => Path.Combine(dir, "consist.request");

        public static string consistResult => Path.Combine(dir, "consist.result.json");

        /// <summary>
        /// Cheap, silent probe: did `tools/testcity.py` write an arm file at all?
        ///
        /// This is not a weaker arm gate, it is the *first* arm gate. The popup suppressor
        /// runs in `MainLoop`, i.e. on every frame of the whole session, and the
        /// overwhelmingly common case is a city nobody armed: the operator's own. Calling
        /// `IsArmed()` there means reading the file, normalising its GUID, asking the live
        /// load context a question and writing a refusal sentence -- several times a frame,
        /// so hundreds of identical log lines a second into a Player.log that is not ours
        /// to fill. `File.Exists` costs one stat and logs nothing, so an unarmed session
        /// returns here before anything observable happens.
        ///
        /// Deliberately *not* the judgement: it says "somebody may have armed me", never
        /// "armed". Every mutating path still goes through <see cref="IsArmed"/>.
        /// </summary>
        public static bool AnyArmFileExists() => ExistsQuietly(arm) || ExistsQuietly(consistArm);

        /// <summary>True if `tools/testcity.py consist` armed this session, unexpired.</summary>
        public static bool IsConsistArmed() => IsArmedFile(consistArm);

        public static void DisarmConsist() => DeleteQuietly(consistArm);

        public static bool ConsistRequested() => ExistsQuietly(consistRequest);

        public static void ClearConsistRequest() => DeleteQuietly(consistRequest);

        public static void WriteConsistResult(string json)
        {
            try
            {
                Directory.CreateDirectory(dir);
                File.WriteAllText(consistResult, json);
            }
            catch (Exception e) { Mod.log.Error(e, "could not write consist result"); }
        }

        /// <summary>
        /// True if this session was armed by `tools/testcity.py` **for the save the world
        /// actually has loaded**.
        ///
        /// The arm file on its own is a claim about a launch, not about a world: it is
        /// written immediately before the game starts, and a launch that never reaches the
        /// pinned save leaves it valid while the operator's own city sits loaded. So the
        /// rule lives in <see cref="PinnedCity.ArmAllows"/>, which also reads the file's
        /// content (the pinned GUID) and asks the live `LoadGameSystem` context which save
        /// it was started from. See that type for the full argument and the measured case.
        /// </summary>
        public static bool IsArmed() => IsArmedFile(arm);

        /// <summary>
        /// Last refusal sentence logged per arm file, and how many times it has repeated
        /// since. A refusal is a *state*, not an event: reporting the same one on every
        /// call turns a Helpful Message into a log flood, and a flooded log is how the one
        /// line that matters gets missed.
        /// </summary>
        private static readonly Dictionary<string, string> s_RefusalCause =
            new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        private static readonly Dictionary<string, int> s_RefusalCount =
            new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);

        /// <summary>The one arming rule, shared by every arm file. Fails closed, and logs why.</summary>
        private static bool IsArmedFile(string path)
        {
            try
            {
                if (PinnedCity.ArmAllows(path, out var why))
                {
                    ForgetRefusal(path);
                    return true;
                }
                LogRefusal(path, why);
                return false;
            }
            catch (Exception e)
            {
                Mod.log.Error(e, $"could not judge arm file {Path.GetFileName(path)}; treating as unarmed");
                return false;
            }
        }

        /// <summary>
        /// Log a refusal once per distinct reason, then count it.
        ///
        /// The count is summarised when the reason finally changes, so the log still shows
        /// *that* it kept refusing -- the information a flood was carrying, at one line
        /// instead of thousands.
        /// </summary>
        private static void LogRefusal(string path, string why)
        {
            var name = Path.GetFileName(path);
            if (s_RefusalCause.TryGetValue(name, out var last) && string.Equals(last, why, StringComparison.Ordinal))
            {
                s_RefusalCount.TryGetValue(name, out var n);
                s_RefusalCount[name] = n + 1;
                return;
            }
            if (s_RefusalCount.TryGetValue(name, out var repeats) && repeats > 0)
                Mod.log.Info($"(the previous {name} refusal repeated {repeats} more times; not logging it again)");
            s_RefusalCause[name] = why;
            s_RefusalCount[name] = 0;
            Mod.log.Info($"refusing to touch the city: {why}");
        }

        /// <summary>
        /// Forget the refusal history for a file that is now armed, so that if the same
        /// file later stops being acceptable the reason is reported again rather than
        /// swallowed by a stale de-duplication entry.
        /// </summary>
        private static void ForgetRefusal(string path)
        {
            var name = Path.GetFileName(path);
            s_RefusalCause.Remove(name);
            s_RefusalCount.Remove(name);
        }

        private static bool ExistsQuietly(string path)
        {
            try { return File.Exists(path); } catch { return false; }
        }

        private static void DeleteQuietly(string path)
        {
            try { if (File.Exists(path)) File.Delete(path); } catch { /* the log is the record */ }
        }

        /// <summary>Burns the arming file. One arm, one build, no second chance.</summary>
        public static void Disarm()
        {
            try { if (File.Exists(arm)) File.Delete(arm); } catch { /* the log is the record */ }
        }

        public static bool Requested()
        {
            try { return File.Exists(request); } catch { return false; }
        }

        public static void ClearRequest()
        {
            try { File.Delete(request); } catch { /* the result file is the record */ }
        }

        public static void WriteResult(string json)
        {
            try
            {
                Directory.CreateDirectory(dir);
                File.WriteAllText(result, json);
            }
            catch (Exception e) { Mod.log.Error(e, "could not write build result"); }
        }
    }
}
