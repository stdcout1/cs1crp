"""Pin the checkable claims in `docs/TEST-CITY.md` about the gate and the popups.

The doc is the thing a new lane reads before touching the test city, so a claim
there is load-bearing. Each test below ties one sentence to the code or the tool
that makes it true, so "the doc says four checks" cannot drift away from "the
gate does four checks".
"""
import re

import testcity


DOC = testcity.REPO / "docs" / "TEST-CITY.md"


def _doc() -> str:
    return DOC.read_text(encoding="utf-8")


def test_the_doc_names_the_system_phase_the_code_uses():
    """The doc explains *why* MainLoop; the code must still register MainLoop."""
    doc = _doc()
    assert "`SuppressBlockingPopupsSystem`" in doc or "SuppressBlockingPopupsSystem" in doc
    assert "`MainLoop`" in doc, "the doc no longer tells the reader why MainLoop"
    mod = (testcity.mod_source_dir() / "Mod.cs").read_text(encoding="utf-8")
    assert re.search(r"UpdateAt<\s*SuppressBlockingPopupsSystem\s*>\s*\(\s*"
                     r"SystemUpdatePhase\.MainLoop\s*\)", mod)


def test_the_doc_states_the_arm_content_rule_the_gate_enforces():
    doc = _doc()
    # The doc shortens the GUID to `c51c…a1`; the first four hex digits are the part
    # that distinguishes it from any other save, so that is what is pinned here.
    assert "content" in doc and testcity.START_GAME_GUID[:4] in doc, (
        "the doc no longer tells the reader that the arm's *content* is checked"
    )
    assert testcity.START_GAME_GUID[-2:] in doc
    gate = (testcity.mod_source_dir() / "CityGate.cs").read_text(encoding="utf-8")
    assert "File.ReadAllText" in gate, "the gate stopped reading the arm's content"


def test_the_doc_warns_about_the_purpose_rewrite_the_gate_works_around():
    """A reader who "simplifies" the gate needs to meet this paragraph first."""
    doc = _doc()
    assert "Purpose.NewGame" in doc and "SerializerSystem" in doc, (
        "the doc no longer explains why the mod cannot test purpose == LoadGame"
    )


def test_the_doc_promises_the_guard_exit_code_the_cli_returns():
    doc = _doc()
    assert "exit code 2" in doc
    # The code, not the prose: `main` returns 2 for a refused guard.
    src = (testcity.REPO / "tools" / "testcity.py").read_text(encoding="utf-8")
    assert "if args.cmd == \"guard\" and not result.get(\"ok\"):" in src
    assert re.search(r"return 2", src)


def test_the_doc_says_unknown_is_a_refusal_and_the_guard_agrees():
    doc = _doc()
    assert "Unknown is a refusal" in doc
    src = (testcity.REPO / "tools" / "testcity.py").read_text(encoding="utf-8")
    assert "'cannot tell' is not 'safe to edit'" in src


def test_the_doc_names_the_settings_write_ordering_the_system_restores_before():
    doc = _doc()
    assert "GameManager.cs:832-835" in doc
    system = (testcity.mod_source_dir() / "SuppressBlockingPopupsSystem.cs").read_text(
        encoding="utf-8")
    assert "IsEnding" in system and "State.Quitting" in system


def test_the_offline_recipe_in_the_doc_names_an_env_var_per_real_dependency():
    """A recipe a reader can copy must not silently reach the box it is escaping.

    Two of the three variables are obvious (an install path that does not exist, a
    bridge port nothing listens on). The third is the one that actually bit: the
    game lock is shared per *installation*, so a temp user-data tree alone still
    reads the real lock -- a `boot` test then refuses with "held by lane
    'asset-proof'" while every other dependency is stubbed. If the doc drops that
    line, the next reader re-derives it the hard way.
    """
    doc = _doc()
    for var in ("CSII_INSTALLATIONPATH", "CSII_USERDATAPATH", "CS2_BRIDGE_BASE",
                "CS1CRP_GAMELOCK_DIR"):
        assert var in doc, f"the offline recipe no longer mentions {var}"
    # And the override really is honoured by the code, derived at call time.
    src = (testcity.REPO / "tools" / "gamelock.py").read_text(encoding="utf-8")
    assert 'os.environ.get("CS1CRP_GAMELOCK_DIR")' in src
    fixture = (testcity.REPO / "tests" / "test_testcity_session.py").read_text(
        encoding="utf-8")
    assert 'setenv("CS1CRP_GAMELOCK_DIR"' in fixture, (
        "the ud fixture stopped redirecting the shared lock; the suite will read "
        "whichever lane is driving the game"
    )


def test_the_doc_says_the_c_sharp_is_only_pinned_at_source_level():
    """Honesty about what the suite does not prove; a doc that overclaims is worse."""
    doc = _doc()
    assert "source* level" in doc or "source level" in doc
    assert "cannot prove they run" in doc


def test_the_doc_mentions_no_unlock_all_and_nothing_calls_it():
    doc = _doc()
    assert "UnlockAllMilestones" in doc, "the doc dropped the measured dead end"
    system = (testcity.mod_source_dir() / "SuppressBlockingPopupsSystem.cs").read_text(
        encoding="utf-8")
    code = "\n".join(line for line in system.splitlines()
                     if not line.strip().startswith(("//", "///", "*")))
    assert "UnlockAllMilestones" not in code
