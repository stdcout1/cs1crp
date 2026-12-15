"""Pin the two field-placement facts that decide whether the popup suppressor works.

There is no way to compile C# here (this lane is strictly offline), so these are
source-level pins: they cannot prove the mod runs, but they can prove the code no
longer has the two defects that were found by reading the game's own code.

DEFECT 1 -- registered in a phase that cannot run while paused
    The system was registered at `SystemUpdatePhase.GameSimulation`, which is the
    obvious place for "things about the simulation". But
    `Game.Simulation/SimulationSystem.cs:213-290` sets `selectedSpeed = 0f` when
    `gameplay.pausedAfterLoading` is set or while `isGameLoading`, then computes
    how many frames to run and calls
    `m_UpdateSystem.Update(SystemUpdatePhase.GameSimulation, ...)` only inside
    `if (num != 0)`. Paused means `num == 0`, so GameSimulation never ticks --
    and the one system whose entire job is to clear a pause-causing popup is
    unfirable exactly while the pause exists. `MainLoop` is driven by
    `GameManager.UpdateWorld` (`Game.SceneFlow/GameManager.cs:2489-2494`) under
    `shouldUpdateWorld`, i.e. at any state >= WorldReady regardless of speed.

DEFECT 2 -- restored too late to matter
    Assigning `blockingPopupsEnabled` writes through to the in-memory settings
    object. On a clean quit `GameManager.TerminateGame` writes the whole settings
    file at `GameManager.cs:832-835`
    (`LauncherSettings.SaveSettings(settings)` then
    `AssetDatabase.global.SaveAllSettings()`) and only then disposes the mod
    manager at `:839` (`m_ModManager?.Dispose()`). So `OnDestroy`-only restore
    runs *after* the operator's value has already been persisted: a test-city run
    would silently turn their popups off. The restore has to happen while
    `state == Quitting`, which is observable -- `m_State = State.Quitting` is set
    at `:828`, 30 frames plus a `Complete("SaveLoadGame")` await before the save.

Both are pinned against the real source rather than a copy, so the tests fail if
somebody moves the registration or drops the live restore.
"""
import re

import testcity


def _mod() -> str:
    return (testcity.mod_source_dir() / "Mod.cs").read_text(encoding="utf-8")


def _system() -> str:
    return (testcity.mod_source_dir() / "SuppressBlockingPopupsSystem.cs").read_text(encoding="utf-8")


def test_the_popup_suppressor_runs_outside_the_simulation_phase():
    """`GameSimulation` is the intuitive phase and the wrong one: it stops when paused."""
    src = _mod()
    at = re.search(
        r"UpdateAt<\s*SuppressBlockingPopupsSystem\s*>\s*\(\s*SystemUpdatePhase\.(\w+)\s*\)", src)
    assert at, "SuppressBlockingPopupsSystem is no longer registered in Mod.cs"
    assert at.group(1) == "MainLoop", (
        "the popup suppressor is registered in SystemUpdatePhase.%s; a phase that only "
        "runs while the simulation is unpaused cannot clear the thing that pauses it"
        % at.group(1)
    )
    # The other two systems must stay where they are: they place objects between
    # simulation frames, and moving them would change what the rail/consist checks
    # are checking.
    for name in ("TestCityBuilderSystem", "ConsistSystem"):
        phase = re.search(r"UpdateAt<\s*%s\s*>\s*\(\s*SystemUpdatePhase\.(\w+)\s*\)" % name, src)
        assert phase and phase.group(1) == "GameSimulation", (
            "%s moved out of GameSimulation; that changes the geometry contract" % name
        )


def test_the_popup_suppressor_restores_before_the_settings_file_is_written():
    """`OnDestroy` alone persists the operator's value as `false`. See module docstring."""
    src = _system()
    assert "protected override void OnUpdate()" in src

    update = src[src.index("protected override void OnUpdate()"):]
    update = update[:update.index("protected override void OnDestroy()")]

    assert "Restore(" in update, (
        "OnUpdate never restores the setting; an OnDestroy-only restore runs after "
        "GameManager.cs:835 has already saved settings"
    )
    assert "IsEnding(" in update, (
        "the live restore must be keyed on the session ending, not on a frame count"
    )
    # And OnDestroy stays as the backstop for paths that never reach a clean quit.
    assert "Restore(" in src[src.index("protected override void OnDestroy()"):]


def test_the_ending_states_are_named_not_ordered():
    """The State enum is not sorted the way an ordinal comparison assumes.

    `GameManager.cs:127-137` declares
    `Booting, Terminated, UIReady, BootingPrefabs, WorldDisposed, WorldReady,
    Quitting, Loading` -- so `state >= Quitting` also matches `Loading` (a reload,
    not a quit) and `Terminated` sorts below everything except `Booting`. A named
    test of the three ending states is the only version that means what it says.
    """
    src = _system()
    body = src[src.index("private static bool IsEnding"):]
    body = body[:body.index(";") + 1]
    assert ">=" not in body and "<" not in body, (
        "IsEnding compares State ordinally; the enum's order is "
        "Booting, Terminated, UIReady, BootingPrefabs, WorldDisposed, WorldReady, "
        "Quitting, Loading, so that comparison catches Loading too"
    )
    for state in ("Quitting", "Terminated", "WorldDisposed"):
        assert "GameManager.State.%s" % state in body, (
            "IsEnding does not name %s" % state
        )


def test_the_popup_suppressor_still_fails_closed():
    """Unarmed means a city we were not asked to touch -- the original contract."""
    src = _system()
    update = src[src.index("protected override void OnUpdate()"):]
    update = update[:update.index("m_Attempted = true;")]
    assert "!Control.IsArmed() && !Control.IsConsistArmed()" in update, (
        "the suppressor no longer refuses an unarmed session"
    )
    assert "blockingPopupsEnabled = false" not in update, (
        "the setting is changed before the arm gate can refuse"
    )


def test_the_per_frame_path_is_one_stat_and_no_log_line():
    """MainLoop runs every frame of every session, including cities nobody armed.

    Measured concern: judging the arm here means reading the file, normalising its
    GUID, asking the live load context a question and writing a refusal sentence --
    several times a frame, i.e. hundreds of identical lines a second in a log that
    belongs to whoever is playing. The common case (the operator's own city, unarmed)
    must therefore return on a single `File.Exists` and log nothing.
    """
    src = _system()
    update = src[src.index("protected override void OnUpdate()"):]
    update = update[:update.index("m_Attempted = true;")]
    guard = update.index("Control.AnyArmFileExists()")
    expensive = update.index("Control.IsArmed()")
    assert guard < expensive, (
        "the cheap existence probe must run before the arm judgement; otherwise every "
        "unarmed frame reads a file and logs a refusal"
    )
    between = update[update.index("if (m_Attempted) return;"):guard]
    assert "Mod.log" not in between and "ArmAllows" not in between, (
        "the unarmed path now logs or judges the arm"
    )


def test_the_suppressor_does_not_write_settings_while_a_world_is_loading():
    """`Loading` is a reload, not an armed session: do not touch shared settings."""
    src = _system()
    update = src[src.index("protected override void OnUpdate()"):]
    update = update[:update.index("m_Attempted = true;")]
    assert "isGameLoading" in update, (
        "the preview path no longer refuses while a world is loading"
    )
    # And the loading check has to come *before* the arm judgement: while a world is
    # loading `PinnedCity.IsLive` answers "still loading", so judging first would log a
    # refusal on every loaded frame for a session that is merely not ready yet.
    assert update.index("isGameLoading") < update.index("Control.IsArmed()"), (
        "the loading guard runs after the arm judgement, so a loading frame logs a refusal"
    )


def test_a_refusal_is_logged_once_per_reason_and_counted_thereafter():
    """The count keeps the information a flood carried, at one line instead of thousands."""
    src = _mod()
    assert "LogRefusal(" in src and "ForgetRefusal(" in src, (
        "Control no longer de-duplicates arm refusals"
    )
    body = src[src.index("private static void LogRefusal"):]
    body = body[:body.index("private static void ForgetRefusal")]
    assert "string.Equals(last, why, StringComparison.Ordinal)" in body, (
        "the de-duplication must key on the *reason*, not merely on the file"
    )
    assert "repeated" in body, "the repeat count is never reported"
    # And it must be forgotten once armed, or a later refusal is silently dropped.
    armed = src[src.index("private static bool IsArmedFile"):]
    armed = armed[:armed.index("private static void LogRefusal")]
    assert "ForgetRefusal(path)" in armed


def test_the_mod_never_writes_a_settings_file():
    """"no settings changes written" is a guarantee about *calls*, so check the calls.

    Assigning `blockingPopupsEnabled` only mutates the in-memory object; the file is
    written by `GameManager.cs:832-835` on a clean quit, which is exactly why the
    restore has to land before then. If any mod source *also* called an explicit save
    (`ApplyAndSave`, `SaveSpecificSetting`, `SaveAllSettings`, `LauncherSettings.SaveSettings`),
    the operator's `false` would be persisted mid-session, before any restore could run,
    and no ordering fix could save it. There is no such call today; this keeps it that way.
    """
    import pathlib
    writes = []
    for path in sorted(pathlib.Path(testcity.mod_source_dir()).glob("*.cs")):
        code = _code_only(path.read_text(encoding="utf-8"))
        for api in ("ApplyAndSave(", "SaveSpecificSetting(", "SaveAllSettings(",
                    "LauncherSettings.SaveSettings(", ".Reset("):
            if api in code:
                writes.append(f"{path.name}: {api}")
    assert not writes, (
        "the mod writes settings itself: " + "; ".join(writes)
        + " -- the operator's file must only be touched by the game's own save"
    )


def _code_only(src: str) -> str:
    """Drop comments, so a doc note *about* a rejected approach is not a call to it."""
    lines = []
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.startswith("//") or stripped.startswith("/*") or stripped.startswith("*"):
            continue
        lines.append(line.split("//", 1)[0] if "//" in line and '"' not in line else line)
    return "\n".join(lines)


def test_the_popup_suppressor_never_unlocks_progression():
    """The measured-wrong approach: `UnlockAllMilestones` swapped one pause for another.

    Achieving every milestone queues a signature-building popup for each unlocked
    signature, so the "fix" left the simulation paused and the save with its
    progression spent. Nothing here may *call* it, or set `unlockAll`. The type's
    doc comment talks about both on purpose -- that is history worth keeping -- so
    the check is made against code with the comments stripped.
    """
    code = _code_only(_system())
    assert "UnlockAllMilestones" not in code, "the suppressor calls UnlockAllMilestones"
    assert "unlockAll" not in code, "the suppressor sets unlockAll"
    # The one setting it is allowed to touch, and the one it puts back.
    assert code.count("blockingPopupsEnabled") >= 3, (
        "expected read, write and restore of blockingPopupsEnabled"
    )
