using System;
using System.Collections.Generic;
using Colossal.Assertions;
using Colossal.TestFramework;
using Unity.Entities;

namespace Cs1crpPrefabState
{
    /// <summary>
    /// The positive scenario: read the deployed GOMP36PH prefab out of the live ECS world
    /// and check the six facts the council ranked first
    /// (`docs/council/2026-12-14-baseprefab-council.md:91-110`).
    ///
    /// The `[TestDescriptor]` here is NOT how this class is discovered -- it is read by the
    /// `TestScenario` base constructor to set `ToString()`/`m_Description`, which is what
    /// the framework prints. Discovery is by hand, in `Mod.OnLoad`, for the boot-order
    /// reason documented there (`RegisterScenarios()` runs before any mod assembly is
    /// loaded). Putting the attribute here anyway keeps the description in one place and
    /// means the class is a valid `ITestStep` if the discovery order is ever fixed upstream.
    ///
    /// WHAT THE LOG WILL CONTAIN WHEN THIS RUNS
    /// The framework names its own brackets, so the run is identifiable without any logging
    /// from this file:
    ///
    ///     ---| START TEST SCENARIO: CS1CRP Prefab State: GOMP36PH
    ///     ---| START TEST: PrefabState
    ///     ...  the probe's six fact lines (Info, so they do not count as errors)
    ///     ---| FINISH TEST (Success, exceptions: 0, errors: 0): PrefabState
    ///     ---| FINISH TEST SCENARIO (Success, exceptions: 0, errors: 0): CS1CRP Prefab State: GOMP36PH
    ///
    /// `START TEST SCENARIO`/`FINISH TEST SCENARIO` come from
    /// `TestScenarioSystem.RunScenario` and `TestScenarioSystem.Update`; `START TEST`/
    /// `FINISH TEST` come from `TestScenario.RunTestMethods`. Both live in
    /// `Logs/TestScenarios.log` (the logger is `LogManager.GetLogger("TestScenarios")`).
    /// </summary>
    [TestDescriptor(PrefabStateScenario.Description, Category.QA)]
    public class PrefabStateScenario : TestScenario
    {
        /// <summary>Must match `Mod.PositiveScenarioName`; the dictionary key IS this string.</summary>
        public const string Description = "CS1CRP Prefab State: GOMP36PH";

        /// <summary>`PrefabBase.name` of the imported asset. The LOD mesh prefabs are named
        /// "GOMP36PH Mesh" / "GOMP36PH_LOD1 Mesh" / ..., so an exact match cannot pick up a
        /// mesh prefab by accident.</summary>
        private const string AssetName = "GOMP36PH";

        /// <summary>
        /// The single test method. Zero-arg and `void`, which is what
        /// `CollectTestMethods` accepts (`GetMethodsWithAttributeAndSignature&lt;TestAttribute&gt;(
        /// typeof(void), typeof(Task), Array.Empty&lt;Type&gt;())`) -- a parameterised method is
        /// silently not collected, so a typo here would produce a scenario that starts, runs
        /// zero tests and reports success.
        /// </summary>
        [Test]
        public void PrefabState()
        {
            // `World` is BOTH the type (Unity.Entities.World) and the inherited property
            // (`TestScenario.World => World.DefaultGameObjectInjectionWorld`). Spelling both out
            // stops the next reader having to know which one simple-name lookup picks.
            Unity.Entities.World world = this.World;
            if (world == null)
            {
                Assert.Fail(
                    "No ECS world (World.DefaultGameObjectInjectionWorld was null). The prefab " +
                    "database only exists once GameManager.CreateWorld has run; a scenario that " +
                    "fires before that would otherwise look like an empty success.");
                return;
            }

            PrefabStateProbe probe = new PrefabStateProbe(Expectations.Golden());
            probe.Run(world, AssetName);

            // Info, not Error: the per-fact lines are the EVIDENCE for a pass as well as the
            // diagnosis for a failure. Logging them at Error would make every run fail merely
            // for having reported what it found.
            foreach (string line in probe.Summarise().Split('\n'))
            {
                string trimmed = line.TrimEnd('\r');
                if (trimmed.Length > 0)
                {
                    log.Info(trimmed);
                }
            }

            if (!probe.Passed)
            {
                // One failure, listing every failed fact, rather than one exception per fact:
                // the probe already evaluated all six, and throwing on the first would hide the
                // other five exactly when the state is most interesting.
                Assert.Fail(
                    $"GOMP36PH prefab state: {probe.Failures.Count} of 6 fact(s) failed.\n" +
                    string.Join("\n", probe.Failures));
            }

            // A pass must also be a COMPLETE pass. `Passed` already requires this, so this is a
            // second, independent read of the same invariant -- the guard that stops a future
            // edit to `Passed` from turning "the probe gave up" into a green run.
            Assert.IsTrue(
                probe.FactsEvaluated == 6,
                $"only {probe.FactsEvaluated}/6 facts reached a verdict; a partial evaluation is " +
                $"not a pass.");
        }
    }

    /// <summary>
    /// The negative control: the SAME probe, against the SAME live prefab, with one thing
    /// changed -- the expectation it is asked to verify. If the four expectation-driven
    /// checks were dead code (always true, or skipped), they would still report success
    /// against an expectation that cannot be satisfied. They cannot, so this scenario fails
    /// unless the checks are live.
    ///
    /// WHY THIS SHAPE, RATHER THAN A CORRUPTED FIXTURE
    /// The other way to prove a check is live is to break the thing it checks. That would mean
    /// writing to a prefab the game is running -- the brief forbids it, and rightly: the
    /// prefab database is shared with the automation client that is grading this run, and a
    /// write there outlives the scenario (`CleanupAndDismissErrors` dismisses errors, it does
    /// not undo component writes). Perturbing the EXPECTATION is the isolated version: it
    /// touches one object that this scenario owns, and nothing outside these two scenarios can
    /// observe it.
    ///
    /// WHAT IT ASSERTS, AND WHY EACH CLAUSE IS THERE
    ///   1. the prefab RESOLVED -- otherwise clause 2 would pass because six facts failed for
    ///      "no such prefab", and the control would be green on the worst possible input.
    ///   2. the probe FAILED -- the mismatched expectation is not silently ignored.
    ///   3. facts 1, 3, 4 and 6 each appear in the failure list -- the four checks that read an
    ///      injected expectation are individually live, not just "something failed".
    ///   4. all six facts reached a verdict -- the probe ran to completion.
    ///
    /// It deliberately does NOT assert that facts 2 and 5 pass: those two are not
    /// expectation-driven, and if the asset is genuinely broken they must be allowed to fail
    /// without failing the control. The control's claim is narrow on purpose -- "the
    /// expectation-driven checks can fail" -- so it stays true whatever the asset's health.
    /// </summary>
    [TestDescriptor(PrefabStateNegativeControlScenario.Description, Category.QA)]
    public class PrefabStateNegativeControlScenario : TestScenario
    {
        public const string Description = "CS1CRP Prefab State Control: expects failure";

        private const string AssetName = "GOMP36PH";

        /// <summary>
        /// Every deliberately-wrong value, in one place, with the fact each is meant to trip:
        ///
        ///   LodMeshCount 99      -> fact 1 (LodMesh buffer length)
        ///   FrontBogieZ  +50 m   -> fact 3 (bones at the authored z) and fact 6 (m_BogieOffsets)
        ///   ExpectReversedTail   -> fact 4 (MU/loco-hauled shape)
        ///
        /// A value 50 m away from anything a vehicle could be is chosen so the perturbation
        /// cannot accidentally coincide with a real number: the body is 18.8 m long and its
        /// bounds are ±9.4 m in z, so +50 m is outside the mesh by more than five body lengths.
        /// </summary>
        private static Expectations Mismatched()
        {
            Expectations wrong = Expectations.Golden();
            wrong.LodMeshCount = 99;
            wrong.FrontBogieZ = Expectations.Golden().FrontBogieZ + 50f;
            wrong.ExpectReversedTail = !wrong.ExpectReversedTail;
            return wrong;
        }

        [Test]
        public void MismatchedExpectationMustFail()
        {
            Unity.Entities.World world = this.World;
            if (world == null)
            {
                Assert.Fail(
                    "No ECS world (World.DefaultGameObjectInjectionWorld was null), so the " +
                    "control cannot prove anything about the checks.");
                return;
            }

            PrefabStateProbe probe = new PrefabStateProbe(Mismatched());
            probe.Run(world, AssetName);

            // Warn, not Error: an expected failure reported at Error level would be counted by
            // the framework's UnityLogger.OnErrorOrHigher hook and would fail THIS scenario --
            // that is, the control would be unable to pass, which is the same defect as a check
            // that cannot fail, mirrored.
            foreach (string line in probe.Summarise().Split('\n'))
            {
                string trimmed = line.TrimEnd('\r');
                if (trimmed.Length > 0)
                {
                    log.Warn(trimmed);
                }
            }

            // Clause 1: the control read a real prefab.
            Assert.IsFalse(
                string.IsNullOrEmpty(probe.PrefabTypeName) || probe.PrefabTypeName == "(unresolved)",
                "the control did not resolve the GOMP36PH prefab, so a failure list below would " +
                "prove nothing about the checks -- every fact fails for 'no such prefab'. Fix " +
                "the asset before trusting this control.");

            // Clause 4 first, so a probe that bailed out is reported as such.
            Assert.IsTrue(
                probe.FactsEvaluated == 6,
                $"the control's probe reached {probe.FactsEvaluated}/6 facts, so it did not " +
                $"evaluate the checks it is supposed to prove live.");

            // Clause 2: the mismatched expectation was not ignored.
            Assert.IsFalse(
                probe.Passed,
                "the probe reported a PASS against expectations that cannot be satisfied " +
                $"(LodMeshCount=99, front bogie z={Mismatched().FrontBogieZ:F2}, reversed tail " +
                $"inverted). At least one of the expectation-driven checks is dead code: it " +
                $"either always succeeds or is skipped. Facts evaluated: {probe.FactsEvaluated}.");

            // Clause 3: each expectation-driven check is individually live.
            int[] mustFail = { 1, 3, 4, 6 };
            List<string> notTripped = new List<string>();
            foreach (int factNumber in mustFail)
            {
                string needle = $"fact {factNumber}:";
                if (!probe.Failures.Exists(f => f.StartsWith(needle, StringComparison.Ordinal)))
                {
                    notTripped.Add(needle);
                }
            }

            Assert.IsTrue(
                notTripped.Count == 0,
                $"these checks did not trip on an expectation that contradicts the asset: " +
                $"{string.Join(", ", notTripped)}. A check that cannot fail on a wrong " +
                $"expectation is not a check. All failures recorded were:\n" +
                string.Join("\n", probe.Failures));
        }
    }
}
