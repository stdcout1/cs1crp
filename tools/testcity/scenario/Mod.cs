using System;
using System.Collections.Generic;
using Colossal.Logging;
using Colossal.TestFramework;
using Game;
using Game.Modding;
using Game.SceneFlow;

namespace Cs1crpPrefabState
{
    /// <summary>
    /// Registers one in-engine prefab-state scenario, and one deliberately-failing
    /// control scenario, with the game's OWN test framework.
    ///
    /// WHY THIS MOD EXISTS, AND WHY IT REGISTERS ITSELF BY HAND
    /// `Colossal.TestFramework.dll` ships with the game and `GameManager.Initialize`
    /// calls `TestScenarioSystem.Create(cmdLine)` unconditionally on every boot
    /// (`Game.SceneFlow/GameManager.cs:625`), so the framework is always running.
    /// The obvious assumption -- documented in `docs/FAST-LOOP.md` and
    /// `docs/NEXT-WAVE-BRIEF.md` Lane D -- is that a mod only has to declare
    /// `[TestDescriptor]` on a `TestScenario` subclass and discovery picks it up,
    /// because `RegisterScenarios()` scans
    /// `ReflectionUtils.GetAllTypesDerivedFrom&lt;ITestStep&gt;()`.
    ///
    /// **That is false for a mod, and the boot order is the proof.**
    /// `RegisterScenarios()` is called from exactly one place: the
    /// `TestScenarioSystem` constructor (`TestScenarioSystem` ctor, decompiled at
    /// `out/re/scenario/TestFramework.cs:1269`), which runs inside
    /// `TestScenarioSystem.Create` at `GameManager.cs:625`. The mod manager does not
    /// exist until `GameManager.cs:648` (`m_ModManager = new ModManager(...)`) and
    /// mod assemblies are not loaded until `InitializeModManager()` at `:661` ->
    /// `ModManager.Initialize` -> `InitializeMods` -> `modInfo.Load(updateSystem)` ->
    /// `asset.LoadAssembly(...)`. So the type scan runs BEFORE any mod assembly is in
    /// `AppDomain.CurrentDomain.GetAssemblies()`. `ReflectionUtils` does subscribe to
    /// `AssemblyLoad` and clear its cache, but nothing re-runs `RegisterScenarios()`,
    /// so the cleared cache is never re-read. A `[TestDescriptor]` on a mod type is
    /// therefore never discovered, however correct the attribute is.
    ///
    /// The registration door that DOES work is public and already populated:
    /// `TestScenarioSystem.instance.scenarios` (`TestScenarioSystem.scenarios` at
    /// `TestFramework.cs:1217`) returns the live
    /// `Dictionary&lt;string, Scenario&gt;`, and `TestScenarioSystem.Scenario` is a public
    /// struct with public `category`/`testPhase`/`test`/`disabled` fields. By
    /// `OnLoad` the instance exists (created at `:625`, this code runs at `:661`), so
    /// adding an entry here is a write into the dictionary the automation client
    /// enumerates later.
    ///
    /// The timing has slack, and that slack is why this is safe: the dictionary is
    /// only ENUMERATED in `AutomationClientSystem.Update` at
    /// `State.QueueingScenario`, which is reached only after the first main menu is
    /// reached and then a 5 s hang time expires (`kFirstMainMenuHangTime`). Mod load
    /// happens seconds earlier, during boot. So the entry is present before the first
    /// enumeration begins.
    ///
    /// SAFE DEFAULT -- THIS MOD NEVER LOADS A CITY
    /// Every fact asserted below is prefab state, which is fully populated at the
    /// main menu by `LoadPrefabs` (`GameManager.cs:667`) plus the `PrefabUpdate`
    /// phase systems (`MeshSystem` writes `ProceduralBone`, `VehicleInitializeSystem`
    /// writes `TrainData`). Nothing here needs a city, so nothing here calls
    /// `LoadLastSave`, `LoadGameSystem`, or any load routine. There is no code path
    /// from this assembly to a save file at all -- an operator's city cannot be
    /// touched by it even if the scenario is run at the wrong moment, because the
    /// scenario only reads prefabs. That is a stronger guarantee than a gate file.
    /// </summary>
    public class Mod : IMod
    {
        public static ILog log =
            LogManager.GetLogger($"{nameof(Cs1crpPrefabState)}.{nameof(Mod)}").SetShowsErrorsInUI(false);

        /// <summary>
        /// Dictionary keys, i.e. `TestDescriptorAttribute.description`. These are what
        /// `-categoryFilter` and `RunScenario(name, ...)` address, so they must be
        /// stable and must not collide with a vanilla description (a duplicate key
        /// throws inside `m_Scenarios.Add`).
        ///
        /// The vanilla descriptions currently registered are named in
        /// `Logs/TestScenarios.log` ("24 test scenario available: PDX SDK Services,
        /// Test JSON, ... Test Sun Moon Data, Test Variant Merge"). Neither key below
        /// is in that set; the `CS1CRP` prefix makes an accidental collision obvious
        /// rather than silent.
        /// </summary>
        public const string PositiveScenarioName = "CS1CRP Prefab State: GOMP36PH";

        public const string NegativeControlScenarioName = "CS1CRP Prefab State Control: expects failure";

        /// <summary>
        /// `Category.QA` (64) -- see the table on <see cref="Register"/>. Pinned by
        /// `tests/test_scenario_prefab_state.py::test_registered_category_does_not_select_vanilla_save_scenarios`.
        /// </summary>
        public const Category RegisteredCategory = Category.QA;

        /// <summary>The live system, captured at OnLoad. Used by <see cref="Register"/>.</summary>
        private static TestScenarioSystem system;

        public void OnLoad(UpdateSystem updateSystem)
        {
            log.Info(nameof(OnLoad));

            // `Initialize` can run twice in a session (`GameManager.cs:1725` calls
            // `m_ModManager.Initialize(m_UpdateSystem, reinitialize: true)` when the
            // executable set changes), so OnLoad is not guaranteed to be once. A
            // second add of the same key would throw out of `Dictionary.Add` and be
            // logged by the game as a mod error, which would then be counted as a
            // test error by the framework's log listener. Register idempotently.
            try
            {
                system = TestScenarioSystem.instance;
                if (system == null)
                {
                    // Fails closed and loud. A null instance means boot order differed
                    // from what this file documents; registering into nothing and
                    // reporting success would be the exact "zero scenarios is a pass"
                    // failure mode the brief forbids.
                    log.Error(
                        "TestScenarioSystem.instance is null at mod load. The scenario is NOT " +
                        "registered and no test will run. This means GameManager did not create " +
                        "the test framework before mods loaded (expected at GameManager.cs:625, " +
                        "mods at :661). Do not read a green automation run as a pass.");
                    return;
                }

                Register(PositiveScenarioName, typeof(PrefabStateScenario));
                Register(NegativeControlScenarioName, typeof(PrefabStateNegativeControlScenario));

                log.Info(
                    $"registered {system.scenarios.Count} scenario(s) total now: " +
                    string.Join(", ", system.scenarios.Keys));
            }
            catch (Exception e)
            {
                log.Error(e, "registration failed; the scenario is not running");
            }
        }

        /// <summary>
        /// The category this lane registers under, and the reason it is NOT `Runtime`.
        ///
        /// THE FILTER IS A SUBSET TEST, NOT A MATCH. `AutomationClientSystem.Update`
        /// (`TestFramework.cs:574`, in the same file as `TestScenarioSystem`) runs a
        /// scenario only when
        ///     `(current.Value.category &amp; m_CategoryFilter) == current.Value.category`
        /// i.e. the scenario's bits must be CONTAINED in the filter. So a narrow-looking
        /// filter can be broad: `Runtime` is 1972 = 4|16|32|128|256|512|1024, which contains
        /// `Serialization` (4). `-categoryFilter=Runtime` therefore also runs every vanilla
        /// scenario in that bucket -- including three that load and save games:
        ///     "Start New Game and Save", "Test all maps",
        ///     "Start New Game, Save, Load and Save on top"   (all Category.Serialization)
        /// The first draft of this file used `Runtime` for exactly that reason ("it selects a
        /// set, so both of our scenarios run together") and it was wrong: a filter that
        /// quietly includes the save/load scenarios is incompatible with this lane's safe
        /// default, and the operator-city rule in `AGENTS.md` makes that the one thing not to
        /// get wrong.
        ///
        /// `QA` (64) is the category bit NO vanilla scenario in this build declares. Verified
        /// by decompiling all 24 `TestDescriptor` attributes across BOTH shipped scenario
        /// assemblies -- `Game.TestScenarios.dll` (23) and `AssetDatabase.TestScenarios.dll`
        /// (1): General x7, AssetDatabase x6, Serialization x4, Timings x3, Gameplay x2,
        /// RunInAllCategories x1, AssetPipeline x1. 64 and 1024 (IO) are the only unused
        /// bits, and `Debug` (2) is skipped unconditionally by the same `if`. So
        /// `-categoryFilter=QA` selects exactly the two scenarios below and nothing else.
        /// That is what "isolated control" has to mean: the pair runs, nothing else does.
        /// (One assembly was missed on the first pass here, so the test that pins this table
        /// decompiles every installed `*TestScenarios.dll`, not a named one.)
        ///
        /// THE COST OF THAT CHOICE, stated so it is not discovered later: `QA` is a semantic
        /// claim this mod makes about someone else's enum. If a future build ships a vanilla
        /// `Category.QA` scenario, `-categoryFilter=QA` would start running it too.
        /// `tests/test_scenario_prefab_state.py` pins both halves -- that our category is
        /// contained in `QA`, and that no vanilla scenario in ANY deployed `*TestScenarios.dll`
        /// is also contained in it -- so the collision shows up as a failing test rather than
        /// as a surprise in a run.
        ///
        /// `TestPhase.Default` (2000) keeps ordering next to the vanilla scenarios
        /// (`SortScenarios` orders by testPhase then type name; this add happens after that
        /// sort, so insertion order applies -- irrelevant with two entries).
        /// </summary>
        private static void Register(string description, Type type)
        {
            if (system.scenarios.ContainsKey(description))
            {
                log.Info($"scenario '{description}' is already registered; leaving it alone");
                return;
            }

            system.scenarios.Add(description, new TestScenarioSystem.Scenario
            {
                category = RegisteredCategory,
                testPhase = TestPhase.Default,
                test = type,
                disabled = false,
            });

            log.Info($"registered scenario '{description}' -> {type.FullName} " +
                     $"(Category.{RegisteredCategory})");
        }

        public void OnDispose()
        {
            log.Info(nameof(OnDispose));
        }
    }
}
