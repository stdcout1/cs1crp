using System;
using Game;
using Game.City;
using Game.SceneFlow;
using Game.Settings;
using Game.Simulation;
using Unity.Entities;

namespace Cs1crpTestCity
{
    /// <summary>
    /// Stops the game's blocking popups from pausing the test city, so a headless run can
    /// actually tick.
    ///
    /// THE PROBLEM, MEASURED
    /// A consist pass sat at <c>frame=1</c> for a 240 s wait and produced nothing but
    /// <c>"stage": 2</c>. Frame 1 after four minutes means the simulation is not advancing:
    /// the game only calls <c>UpdateSystem.Update(GameSimulation)</c> while nothing is
    /// paused, and every blocking popup pauses it. Two were seen in one session --
    /// <c>MILESTONE 1 UNLOCKED</c> (<c>out/live/logﬁle-verify2.png</c>) and then
    /// <c>NEW SIGNATURE BUILDING AVAILABLE</c> (<c>out/live/modal-gone.png</c>) -- and each
    /// one turned every live screenshot into a confident picture of the wrong thing.
    ///
    /// WHY <c>blockingPopupsEnabled</c> IS THE LEVER
    /// All three blocking popups read the same flag before they will show anything:
    /// <list type="bullet">
    /// <item><c>MilestoneUISystem</c> (<c>:419</c>):
    ///   <c>if (SharedSettings.instance.userInterface.blockingPopupsEnabled &amp;&amp; !m_CityConfigurationSystem.unlockAll)</c></item>
    /// <item><c>SignatureBuildingUISystem</c> (<c>:52</c>):
    ///   <c>if (!SharedSettings.instance.userInterface.blockingPopupsEnabled || m_CityConfigurationSystem.unlockAll || ...benchmark) return;</c></item>
    /// <item><c>LeisureTypeLevelUISystem</c> (<c>:416</c>): the same test.</item>
    /// </list>
    /// It is the real setting behind Options &gt; Interface &gt; Popup, not a hack, and it is
    /// the only switch that covers all three at once.
    ///
    /// AN EARLIER ATTEMPT AND WHY IT WAS WRONG
    /// <c>MilestoneSystem.UnlockAllMilestones()</c> was tried first. It removes the milestone
    /// popup by making every milestone already achieved, but achieving them *queues a
    /// signature-building popup for each unlocked signature*, so it swapped one pause for
    /// another and left the save with progression spent. This type no longer calls it.
    ///
    /// ARMED, LIKE EVERYTHING ELSE HERE
    /// Only acts when <c>Control.IsArmed()</c> or <c>Control.IsConsistArmed()</c> holds --
    /// and both now mean "armed *for the save the world actually has loaded*":
    /// <see cref="PinnedCity.ArmAllows"/> reads the arm file's content (the pinned GUID) and
    /// the live <c>LoadGameSystem</c> context, so a launch that never reached the test city
    /// cannot leave this system editing an operator's city off the back of a fresh file.
    ///
    /// WHY THE RESTORE IS NOT ONLY IN <see cref="OnDestroy"/> (measured ordering)
    /// Assigning <c>blockingPopupsEnabled</c> changes the in-memory settings object, and
    /// <c>GameManager.TerminateGame</c> writes the whole settings file on a clean quit:
    /// <c>GameManager.cs:832-835</c> does
    /// <code>if (quittingState &gt;= State.WorldReady) { LauncherSettings.SaveSettings(settings);
    /// await ...AssetDatabase.global.SaveAllSettings(); }</code>
    /// while the mod manager is only disposed four lines later (<c>GameManager.cs:839</c>
    /// <c>m_ModManager?.Dispose()</c>). So an <c>OnDestroy</c>-only restore runs *after* the
    /// file has already been written, and the operator's own popup preference is silently
    /// turned off by a test-city run. That is why <see cref="OnUpdate"/> keeps watching for
    /// <c>State.Quitting</c>/<c>Terminated</c>/<c>WorldDisposed</c> and puts the value back the
    /// moment the session starts to end -- inside the window between `m_State = State.Quitting`
    /// (`:828`) and the save (`:835`), which spans 30 frames plus a `Complete("SaveLoadGame")`
    /// await. <see cref="OnDestroy"/> stays as the backstop for the paths that never reach a
    /// clean quit.
    /// </summary>
    public partial class SuppressBlockingPopupsSystem : SystemBase
    {
        private bool m_Attempted;
        private bool m_Changed;
        private bool m_Was;

        /// <summary>
        /// The three states in which the settings file may be written out from under us.
        ///
        /// Named, not `>= Quitting`: the enum is ordered
        /// <c>Booting, Terminated, UIReady, BootingPrefabs, WorldDisposed, WorldReady,
        /// Quitting, Loading</c> (`GameManager.cs:127-137`), so an ordinal comparison against
        /// <c>Quitting</c> would also catch <c>Loading</c> and <c>Terminated</c> would sort
        /// *below* every other state. Only these three mean "the session is ending".
        /// <c>Loading</c> is deliberately not one of them: a reload is a new world, not a
        /// quit, and the arm gate re-decides then anyway.
        ///
        /// In practice <c>Quitting</c> is the only one this system can observe: world phases
        /// only run while <c>shouldUpdateWorld</c> is true, i.e. <c>state &gt;= WorldReady</c>
        /// (`GameManager.cs:315-324`), and <c>Terminated</c>/<c>WorldDisposed</c> are below
        /// that. They are listed because the intent is "any ending state", and the listing
        /// costs nothing next to getting the ordinal wrong.
        /// </summary>
        private static bool IsEnding(GameManager.State state)
            => state == GameManager.State.Quitting
            || state == GameManager.State.Terminated
            || state == GameManager.State.WorldDisposed;

        protected override void OnCreate()
        {
            base.OnCreate();
            RequireForUpdate<MilestoneLevel>();
        }

        protected override void OnUpdate()
        {
            if (m_Changed)
            {
                // Cheap enough every frame (one enum read), and it is the only restore
                // that can beat `GameManager.TerminateGame`'s settings write.
                var manager = GameManager.instance;
                if (manager == null || IsEnding(manager.state)) Restore("the session is ending");
                return;
            }
            if (m_Attempted) return;

            // CHEAPEST TEST FIRST, AND SILENTLY. This system runs in MainLoop, i.e. on
            // every frame of every session, and the common case is a city nobody armed
            // (the operator's own). One `File.Exists` per frame for that case, and not a
            // log line: judging the arm here instead would read and parse a file, ask the
            // load context a question and emit a refusal sentence several times a frame --
            // hundreds of identical lines a second in a log that is not ours to fill.
            if (!Control.AnyArmFileExists()) return;

            // Never touch shared settings while a world is loading. `Loading` is a
            // reload, not a session we were armed for, and the settings object is read
            // by the load path itself. It also keeps this branch ahead of the arm
            // judgement: `PinnedCity.IsLive` answers "the game is still loading", so
            // judging first would log a refusal for a session that is merely not ready.
            var managerNow = GameManager.instance;
            if (managerNow == null || managerNow.isGameLoading) return;

            // Fail closed: unarmed means a city we were not asked to touch. `IsArmed()`
            // now includes the live pinned-GUID check, not just the arm file's mtime, and
            // repeats of the same refusal are counted rather than logged (`Control.LogRefusal`).
            if (!Control.IsArmed() && !Control.IsConsistArmed()) return;

            m_Attempted = true;
            try
            {
                var ui = SharedSettings.instance?.userInterface;
                if (ui == null)
                {
                    Mod.log.Warn("popups: no userInterface settings; leaving them alone");
                    return;
                }

                m_Was = ui.blockingPopupsEnabled;
                if (!m_Was)
                {
                    Mod.log.Info("popups: already off in settings; nothing to change");
                    return;
                }

                ui.blockingPopupsEnabled = false;
                m_Changed = true;
                Mod.log.Info("popups: blocking popups disabled for this test-city session");
            }
            catch (Exception e)
            {
                // Not fatal to a port run: it only means a shot may be blocked by a panel,
                // which live_shot's overlay check reports as a refusal rather than a pass.
                Mod.log.Error(e, "popups: could not disable blocking popups");
            }
        }

        /// <summary>
        /// Put the operator's own value back, once. Idempotent and safe to call from any
        /// state: if the settings object is already gone there is nothing to restore, and
        /// if the restore throws, the value is still `m_Was` in memory for the backstop.
        /// </summary>
        private void Restore(string because)
        {
            if (!m_Changed) return;
            m_Changed = false;
            try
            {
                var ui = SharedSettings.instance?.userInterface;
                if (ui != null) ui.blockingPopupsEnabled = m_Was;
                Mod.log.Info($"popups: restored blockingPopupsEnabled={m_Was} ({because})");
            }
            catch (Exception e) { Mod.log.Error(e, "popups: could not restore the setting"); }
        }

        protected override void OnDestroy()
        {
            // Backstop only: `TerminateGame` writes the settings file *before* it disposes
            // the mod manager, so by the time this runs on a clean quit the value has
            // already been persisted. The live restore is the `IsEnding` branch in
            // OnUpdate; this covers the paths that never reach a clean quit.
            Restore("system destroyed");
        }
    }
}
