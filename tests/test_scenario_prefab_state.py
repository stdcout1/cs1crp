"""Pins for the in-engine prefab-state scenario (`tools/testcity/scenario/`).

The scenario itself cannot run here: it needs `Cities2.exe`, the test framework and a
registered mod. What CAN be pinned offline, and must be, is everything that would make a
green in-game run meaningless:

  1. **The scenario never writes to the game.** The safe default is "this assembly only
     reads prefabs, so there is no code path from it to a save file". If someone later adds
     a `SetComponentData` or a load-save call "just to fix up a field", the claim in
     `Mod.cs` becomes a lie and the guarantee is gone. Proven by scanning the sources for
     every mutating call rather than by trusting a comment.
  2. **The expectations agree with the deployed prefab.** `Expectations.cs` holds the four
     numbers the scenario asserts. They are measured from the imported prefab, so if the
     asset is re-imported with a new LOD or a moved bogie and the expectation is not
     updated, the scenario fails in game for a stale reason -- or worse, keeps passing
     against a value that no longer describes anything. Comparing them to
     `tools/prefabcheck.py`'s reading of the same files catches that drift offline.
  3. **Registration and naming.** The framework addresses a scenario by its dictionary key,
     which is the `[TestDescriptor]` description; a mismatch between `Mod.cs` and
     `Scenarios.cs` registers a key that no class answers to, and the run reports success
     having executed nothing -- the exact failure mode the brief forbids.
  4. **The negative control perturbs something.** A control that does not actually change an
     expectation asserts nothing.

There is no attempt here to re-implement the probe in Python. A second implementation of
the same six facts would drift from the first and could only agree with itself; the
deployed-prefab reading is already done by `tools/prefabcheck.py`, and test 2 uses that.

    python -m pytest tests/test_scenario_prefab_state.py -q
"""
from __future__ import annotations

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import prefabcheck as pc  # noqa: E402

SCENARIO_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "tools", "testcity", "scenario",
)

SOURCES = ["Mod.cs", "Scenarios.cs", "PrefabStateProbe.cs", "Expectations.cs"]


def source(name: str) -> str:
    path = os.path.join(SCENARIO_DIR, name)
    if not os.path.isfile(path):
        pytest.skip(f"scenario source not present: {path}")
    return open(path, encoding="utf-8").read()


def all_sources() -> str:
    return "\n".join(source(n) for n in SOURCES)


def strip_comments(text: str) -> str:
    """Drop `//` line comments and `/* */` blocks.

    The scans below are for API calls, and these files TALK about the calls they do not
    make ("nothing here calls LoadLastSave", "would then write ComponentData"). A scan over
    comments would either fail on the documentation or force the documentation to be vague,
    and the explanation is the more valuable half. Strip first, scan the code.
    """
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


# ---------------------------------------------------------------- 1. read-only claim

# Every way a CS2 mod can change state the game will see. Grouped by what a mistake would
# cost: a component write outlives the scenario, a save load replaces the world.
MUTATING = [
    # ECS writes
    r"\.SetComponentData\s*<", r"\.SetComponentData\s*\(",
    r"\.AddComponentData\s*<", r"\.AddComponent\s*<", r"\.AddBuffer\s*<",
    r"\.RemoveComponent\s*<", r"\.SetBuffer\s*\(",
    r"\.GetBuffer<[^>]+>\s*\([^)]*(isReadOnly\s*:\s*false|,\s*false\s*\))",
    # `\s*\(` matters on every one of these: `em.CreateEntityQuery(...)` is a READ, and a
    # bare `CreateEntity` pattern flags it. That false positive was the first thing this
    # test reported, and a scan that cannot tell a query from a write would end up
    # suppressed rather than fixed.
    r"\bCreateEntity\s*\(", r"\bCreateArchetype\s*\(", r"\.Instantiate\s*\(",
    r"\.DestroyEntity\s*\(", r"\.Destroy\s*\(",
    # prefab mutation
    r"AddPrefab\s*\(", r"RemovePrefab\s*\(", r"DuplicatePrefab\s*\(",
    r"AddOrUpdatePrefab\s*\(", r"UpdatePrefab\s*\(",
    r"\.AddComponent<", r"\.Remove<",
    # city / save loading -- the operator-city rule
    r"LoadLastSave", r"LoadGameSystem", r"LoadSaveGame", r"LoadGame\s*\(",
    r"AutoLoad", r"startGame", r"ContinueGame",
    # game lifecycle control -- this assembly must not restart anything
    r"GameManager\.instance\.(?!gameMode|State|Update)",
    r"Application\.(Quit|LoadLevel)",
]


@pytest.mark.parametrize("pattern", MUTATING)
def test_scenario_never_mutates_game_state(pattern):
    """The scenario reads prefabs. It must not be able to do anything else."""
    code = strip_comments(all_sources())
    hits = [m.group(0) for m in re.finditer(pattern, code)]
    assert not hits, (
        f"the scenario source contains a mutating call matching /{pattern}/: {hits}. "
        f"This lane's safe default is that the assembly can only READ prefab state, which "
        f"is what makes it safe to run at the main menu with no city loaded and safe to run "
        f"while an operator has their own city open. A write to the prefab database would "
        f"also outlive the scenario (TestScenario.CleanupAndDismissErrors dismisses logged "
        f"errors, it does not undo component writes) and be visible to every other scenario "
        f"in the same run. If a write is genuinely needed, that is a decision for the parent, "
        f"not a local edit."
    )


def test_the_mutation_scan_actually_catches_a_mutation():
    """The scan above must FAIL on real code, not merely pass on ours.

    Tightening the `CreateEntity` pattern to stop it matching `CreateEntityQuery` is a fix
    to a false positive; the risk in that direction is a scan that has been made so narrow
    it no longer matches anything, and then agrees with itself forever. So feed it the
    writes it exists to catch -- the exact call shapes a "just fix up the field" edit would
    add -- and require that every one is flagged.
    """
    bad = (
        "em.SetComponentData(entity, trainData);\n"
        "em.AddComponentData<TrainData>(entity, value);\n"
        "em.AddBuffer<LodMesh>(entity);\n"
        "em.RemoveComponent<TrainData>(entity);\n"
        "em.CreateEntity(typeof(TrainData));\n"
        "world.GetExistingSystemManaged<PrefabSystem>().AddPrefab(prefab);\n"
        "GameManager.instance.AutoLoad(config);\n"
    )
    # Each shape must be caught by at least one pattern. Checking the snippets rather than
    # the patterns means an added pattern (a new API) is covered without editing this test,
    # while a REMOVED pattern shows up as an uncaught snippet.
    snippets = [
        "em.SetComponentData(",
        "em.AddComponentData<TrainData>(",
        "em.AddBuffer<LodMesh>(",
        "em.RemoveComponent<TrainData>(",
        "em.CreateEntity(",
        ".AddPrefab(",
        ".AutoLoad(",
    ]
    uncaught = [s for s in snippets if not any(re.search(p, s) for p in MUTATING)]
    assert not uncaught, (
        f"the read-only scan does not catch {uncaught} -- it would pass a scenario that writes "
        f"to the prefab database. A guard that cannot fire is worse than no guard, because the "
        f"comment it defends still reads as a guarantee."
    )
    assert any(re.search(p, bad) for p in MUTATING), (
        "no mutating pattern matched the sample at all -- the scan is inverted or the sample "
        "is wrong."
    )

    # And the one false positive this scan actually produced, kept as a regression: an
    # EntityQuery creation is a READ and must not be flagged.
    read_only_call = "em.CreateEntityQuery(ComponentType.ReadOnly<PrefabData>())"
    query_hits = [p for p in MUTATING if re.search(p, read_only_call)]
    assert not query_hits, (
        f"these patterns flag `CreateEntityQuery` as a mutation: {query_hits}. A scan that "
        f"cannot tell a query from a write gets suppressed instead of fixed, and then the "
        f"read-only guarantee has no enforcement behind it."
    )


def test_scenario_does_not_touch_the_user_data_folder():
    """No file writes, no path construction into `%CSII_USERDATAPATH%`."""
    code = strip_comments(all_sources())
    for pattern in [r"File\.(Write|Append|Delete|Move|Copy)", r"Directory\.(Create|Delete)",
                    r"StreamWriter", r"persistentDataPath", r"kUserDataPath", r"~Tests"]:
        assert not re.search(pattern, code), (
            f"the scenario touches the user data folder (/{pattern}/). Reading prefabs needs "
            f"no files at all: the prefab database is in memory after LoadPrefabs. A file "
            f"write here would land in the same tree as the operator's saves."
        )


def test_scenario_does_not_use_the_bridge():
    """The brief forbids /ui, /trigger, /bindings routes: this must not become a client."""
    code = strip_comments(all_sources())
    for pattern in [r"HttpClient", r"WebRequest", r"http://", r":8787", r"Socket"]:
        assert not re.search(pattern, code), (
            f"the scenario reaches for the bridge (/{pattern}/). The scenario IS the in-engine "
            f"half -- a scenario that calls back out to a mod that drives the game is a loop."
        )


# ------------------------------------------------------- 2. expectations vs the asset

def _expectation(name: str) -> str:
    """The initialiser text of one `Expectations` field."""
    m = re.search(r"public\s+float\s+%s\s*=\s*([-0-9.fF]+)\s*;" % name, source("Expectations.cs"))
    assert m, f"Expectations has no float field named {name}"
    return m.group(1).rstrip("fF")


def _expected_lod_count() -> int:
    m = re.search(r"public\s+int\s+LodMeshCount\s*=\s*(\d+)\s*;", source("Expectations.cs"))
    assert m, "Expectations has no int field named LodMeshCount"
    return int(m.group(1))


def _expected_reversed_tail() -> bool:
    m = re.search(r"public\s+bool\s+ExpectReversedTail\s*;", source("Expectations.cs"))
    assert m, "Expectations has no bool field named ExpectReversedTail"
    # A default-initialised bool is false; an explicit `= true` would be the other shape.
    explicit = re.search(r"public\s+bool\s+ExpectReversedTail\s*=\s*(true|false)\s*;",
                         source("Expectations.cs"))
    return explicit is not None and explicit.group(1) == "true"


@pytest.fixture(scope="module")
def deployed():
    rep = pc.check("GOMP36PH")
    if "prefabFile" not in rep.facts:
        pytest.skip("GOMP36PH has no deployed prefab on this machine (never imported)")
    return rep


def test_expectation_bogie_z_matches_deployed_prefab(deployed):
    """`FrontBogieZ`/`RearBogieZ` are the deployed TrainBogie bone z magnitudes.

    Compared as magnitudes and as a set, not in order: the probe reads front as +z and
    rear as -z, so a sign convention change must not look like a moved bogie.
    """
    zs = deployed.facts.get("bogieZ")
    assert zs, "prefabcheck read no bogie z values from the deployed prefab"
    want = sorted([float(_expectation("FrontBogieZ")), float(_expectation("RearBogieZ"))],
                  reverse=True)
    got = sorted((abs(float(z)) for z in zs), reverse=True)
    assert len(got) == len(want), (
        f"the deployed prefab has {len(got)} TrainBogie bone(s) ({got}), the scenario "
        f"expects {len(want)} ({want}). Exactly two is what VehicleInitializeSystem needs "
        f"to derive m_BogieOffsets from bones instead of from the bounding box."
    )
    for g, w in zip(got, want):
        assert abs(g - w) <= 0.01, (
            f"the deployed bogie z magnitudes are {got} but Expectations.cs says {want}. One "
            f"of the two is stale: re-read the prefab and update Expectations.cs in the same "
            f"commit that moves the rig, or the scenario fails in game for a reason that has "
            f"nothing to do with the bug it is looking for."
        )
    # And the sign convention the scene relies on, read off the same numbers.
    assert any(float(z) > 0 for z in zs) and any(float(z) < 0 for z in zs), (
        f"both TrainBogie bones are on the same side of z=0 ({zs}). "
        f"ObjectInterpolateSystem.cs:2118 picks the front/rear lane by "
        f"`m_ObjectPosition.z >= 0f == curReversed`, so this asset articulates wrongly "
        f"through every curve and the scenario will fail on fact 3."
    )


def test_expectation_lod_count_matches_deployed_prefab(deployed):
    n = deployed.facts.get("lodMeshes")
    assert n is not None, "prefabcheck read no m_LodMeshes length from the deployed prefab"
    assert n == _expected_lod_count(), (
        f"the deployed LOD0 prefab's LodProperties.m_LodMeshes has {n} entries but "
        f"Expectations.cs says {_expected_lod_count()}. If an LOD was added, the import "
        f"took a different number of them than the scenario is checking for."
    )


def test_expectation_reversed_tail_matches_deployed_prefab(deployed):
    declares = deployed.facts.get("addReversedEndCarriage")
    assert declares is not None, (
        "prefabcheck read no m_AddReversedEndCarriage from the deployed prefab"
    )
    assert declares == _expected_reversed_tail(), (
        f"the deployed prefab has m_AddReversedEndCarriage={declares} but Expectations.cs "
        f"says ExpectReversedTail={_expected_reversed_tail()}. This is the field that made "
        f"GOMP36PH ride at both ends of its own train (a template default of true); a "
        f"re-import resets it, so this comparison is the tripwire."
    )


def test_bbox_seed_agrees_between_the_two_checkers():
    """The two checkers must compute the same fallback, or 'not invented' means nothing.

    `tools/prefabcheck.py:BBOX_SEED` and `PrefabStateProbe.BboxSeed` both model
    `VehicleInitializeSystem.cs:230-234`. If they disagree, the offline tool can pass an
    asset whose bogie offsets an in-engine read would call invented, and neither report
    would say so.
    """
    m = re.search(r"BboxSeed\s*=\s*([0-9.]+)f?\s*;", source("PrefabStateProbe.cs"))
    assert m, "PrefabStateProbe has no BboxSeed constant"
    assert float(m.group(1)) == pc.BBOX_SEED, (
        f"PrefabStateProbe.BboxSeed={m.group(1)} but tools/prefabcheck.py:BBOX_SEED="
        f"{pc.BBOX_SEED}. Both model VehicleInitializeSystem.cs:230-234."
    )


# ------------------------------------- 2b. the category filter cannot select a save/load

# `Category` values, from the decompiled enum (`out/re/scenario/TestFramework.cs:789-806`).
CATEGORY_BITS = {
    "None": 0,
    "Debug": 2,
    "Serialization": 4,
    "Timings": 8,
    "General": 16,
    "Gameplay": 32,
    "QA": 64,
    "RunInAllCategories": 128,
    "AssetDatabase": 256,
    "AssetPipeline": 512,
    "IO": 1024,
    "Performance": 136,
    "Runtime": 1972,
    "Nightly": 128,
    "Default": 1980,
}

# Every `[TestDescriptor]` in the shipped `Game.TestScenarios.dll`, read from
# `ilspycmd -p` of the installed 1.7.0f1 (1452.d68f) build: 24 attributes across
# `Game.TestScenarios.dll` (23) and `AssetDatabase.TestScenarios.dll` (1). Re-derived and
# compared to this table by `test_vanilla_scenario_table_matches_the_installed_build`, so a
# game update that adds or recategorises a scenario fails here instead of silently widening
# what `-categoryFilter=QA` selects.
VANILLA_SCENARIOS = {
    "Test JSON": "General",
    "Test LongFile": "General",
    "Test MultiPartFileStream": "General",
    "Test JSON Diff": "General",
    "Test Sun Moon Data": "General",
    "Test Modding Toolchain": "General",
    "Test Variant Merge": "General",
    "Test AssetDatabase": "AssetDatabase",
    "Test AssetDatabase Search Filtering": "AssetDatabase",
    "Test AssetDataPath": "AssetDatabase",
    "Test AssetReferences": "AssetDatabase",
    "Test TextureAsset": "AssetDatabase",
    # From `AssetDatabase.TestScenarios.dll`, a SECOND shipped scenario assembly. The first
    # version of this table only decompiled `Game.TestScenarios.dll` (23 entries) and so
    # missed this one -- which is the whole risk the table is meant to cover, caught by
    # comparing against `Logs/TestScenarios.log` ("24 test scenario available").
    "Test AssetDatabase API": "AssetDatabase",
    "Start New Game and Save": "Serialization",
    "Start New Game, Save, Load and Save on top": "Serialization",
    "Test all maps": "Serialization",
    "Test Editor": "Serialization",
    "Profile Graphics Performance": "Timings",
    "Profile Memory Use": "Timings",
    "Profile Performances": "Timings",
    "Electricity": "Gameplay",
    "Water": "Gameplay",
    "Test AssetImporter Settings": "AssetPipeline",
    "PDX SDK Services": "RunInAllCategories",
}

# The scenarios that load or save a game. If the filter this lane registers under selects
# any of these, a `cs2_test` run would start touching save files -- including, on an operator
# machine, whatever the launcher last had open.
SAVE_LOAD_SCENARIOS = {
    "Start New Game and Save",
    "Start New Game, Save, Load and Save on top",
    "Test all maps",
    "Test Editor",
}


def _registered_category() -> str:
    m = re.search(r"RegisteredCategory\s*=\s*Category\.(\w+)", source("Mod.cs"))
    assert m, "Mod has no RegisteredCategory constant"
    return m.group(1)


def test_selected_category_selects_no_vanilla_scenario():
    """`-categoryFilter=<ours>` must select our two scenarios and nothing else.

    `AutomationClientSystem.Update` (`out/re/scenario/TestFramework.cs:574`) runs a scenario
    only when `(category & filter) == category` -- a SUBSET test, so a filter selects every
    scenario whose bits it CONTAINS, not only the exact match. This is the property that
    makes the obvious-looking choice wrong, and it is worth an explicit test because the
    wrong choice does not fail: it just quietly runs someone else's scenarios too.
    """
    ours = _registered_category()
    assert ours in CATEGORY_BITS, f"RegisteredCategory {ours} is not a known Category"
    filter_bits = CATEGORY_BITS[ours]

    selected = [name for name, cat in VANILLA_SCENARIOS.items()
                if (CATEGORY_BITS[cat] & filter_bits) == CATEGORY_BITS[cat]]
    save_load = sorted(SAVE_LOAD_SCENARIOS.intersection(selected))
    assert not selected, (
        f"registering under Category.{ours} ({filter_bits}) also selects the vanilla "
        f"scenario(s) {selected}. Because the filter is a subset test, a category is only "
        f"isolated if NO vanilla scenario's bits are contained in it."
        + (
            f" Of those, {save_load} load or save a game: on a machine whose launcher has an "
            f"operator's city in the continue slot, that is the operator-city rule in "
            f"AGENTS.md, not a style question."
            if save_load
            else ""
        )
    )


def test_category_runtime_would_have_selected_the_save_scenarios():
    """The rejected choice, kept as an executable record of why it was rejected.

    The first draft of `Mod.cs` registered under `Category.Runtime` on the reasoning that it
    "selects a set, so both scenarios run together". That reasoning is exactly right and the
    conclusion was still wrong: `Runtime` is 1972, which contains `Serialization` (4), so the
    filter also pulls in `Start New Game and Save`. This test fails if anyone reintroduces
    `Runtime`, and it documents the trap for the next reader better than a comment can.
    """
    assert (CATEGORY_BITS["Serialization"] & CATEGORY_BITS["Runtime"]) == CATEGORY_BITS["Serialization"], (
        "the encoding changed: Category.Runtime no longer contains Serialization"
    )
    selected = [name for name, cat in VANILLA_SCENARIOS.items()
                if (CATEGORY_BITS[cat] & CATEGORY_BITS["Runtime"]) == CATEGORY_BITS[cat]]
    assert SAVE_LOAD_SCENARIOS.issubset(set(selected)), (
        "Category.Runtime no longer selects the save/load scenarios; the reason recorded in "
        "Mod.cs for rejecting it needs re-checking against this build."
    )
    assert _registered_category() != "Runtime", (
        "the scenario is registered under Category.Runtime, which selects the vanilla "
        "save/load scenarios as well as ours."
    )


def test_debug_category_is_never_used():
    """`Debug` is skipped unconditionally, so registering there means never running."""
    assert _registered_category() != "Debug", (
        "Category.Debug scenarios are skipped by the client (`if (category == Category.Debug)`) "
        "regardless of filter, so a scenario registered there never runs and the green run "
        "means nothing."
    )


def test_vanilla_scenario_table_matches_the_installed_build():
    """Re-derive the vanilla table from the installed DLL, when a decompiler is available.

    `VANILLA_SCENARIOS` is the evidence that `Category.QA` is unoccupied. A table like that
    is only as good as the build it was read from, so this re-reads the installed
    `Game.TestScenarios.dll` and fails if the game has added or recategorised a scenario.
    Skips cleanly where `ilspycmd` or the game is absent -- a machine without the game cannot
    settle this question, and pretending otherwise would be the vacuous pass this lane exists
    to avoid.
    """
    import glob
    import shutil
    import subprocess

    tool = shutil.which("ilspycmd") or os.path.expanduser("~/bin/ilspycmd")
    if not (tool and os.path.exists(tool)):
        pytest.skip("ilspycmd not available; cannot re-derive the vanilla scenario table")
    # EVERY shipped scenario assembly, not just `Game.TestScenarios.dll`. A second one
    # (`AssetDatabase.TestScenarios.dll`) exists, and missing it would understate what a
    # filter selects -- which is the failure direction that matters here.
    managed = (r"C:/Program Files (x86)/Steam/steamapps/common/Cities Skylines II/"
               r"Cities2_Data/Managed")
    dlls = sorted(glob.glob(os.path.join(managed, "*TestScenarios.dll")))
    if not dlls:
        pytest.skip("*TestScenarios.dll not installed on this machine")

    # `-p` (project mode) writes a directory of .cs files; it does NOT print to stdout.
    # Reading stdout here yielded nothing, and the first version of this test turned that
    # into a SKIP -- which is a green result for a check that checked nothing, the exact
    # shape this lane exists to rule out. So: decompile to a temp dir, read the files, and
    # treat an empty result as a FAILURE with the decompiler output attached.
    import tempfile
    found = {}
    stderr_tail = ""
    for dll in dlls:
        with tempfile.TemporaryDirectory() as tmp:
            out = subprocess.run([tool, "-p", "-o", tmp, dll],
                                capture_output=True, text=True, timeout=600)
            stderr_tail += out.stderr[-200:]
            for root, _dirs, files in os.walk(tmp):
                for fname in files:
                    if not fname.endswith(".cs"):
                        continue
                    try:
                        text = open(os.path.join(root, fname), encoding="utf-8",
                                    errors="replace").read()
                    except OSError:
                        continue
                    for line in text.splitlines():
                        m = re.search(r'\[TestDescriptor\("((?:[^"\\]|\\.)*)",\s*'
                                      r'Category\.(\w+)', line)
                        if m:
                            found[m.group(1)] = m.group(2)

    assert found, (
        f"the decompiler produced no TestDescriptor lines, so this test would have passed "
        f"while comparing nothing. dlls={dlls} stderr: {stderr_tail!r}"
    )

    missing = set(VANILLA_SCENARIOS) - set(found)
    added = set(found) - set(VANILLA_SCENARIOS)
    changed = {k: (VANILLA_SCENARIOS[k], found[k]) for k in set(found) & set(VANILLA_SCENARIOS)
               if VANILLA_SCENARIOS[k] != found[k]}
    assert not (missing or added or changed), (
        f"the installed build's scenario set differs from the pinned table -- "
        f"removed={sorted(missing)} added={sorted(added)} recategorised={changed}. "
        f"Re-check whether Category.{_registered_category()} still selects nothing vanilla, "
        f"then update VANILLA_SCENARIOS."
    )
    # The claim the category choice rests on.
    ours = CATEGORY_BITS[_registered_category()]
    assert not [n for n, c in found.items() if (CATEGORY_BITS[c] & ours) == CATEGORY_BITS[c]], (
        f"Category.{_registered_category()} now selects a vanilla scenario in the installed build"
    )


# ------------------------------------------------------- 3. registration and naming

def test_positive_scenario_is_registered_under_its_own_description():
    """The dictionary key and the `[TestDescriptor]` description must be one string.

    `TestScenarioSystem.RegisterScenarios` keys the dictionary on
    `TestDescriptorAttribute.description`; this mod keys it by hand. Two spellings of the
    same name would register a scenario the class cannot answer to, or one that the log
    calls by a different name than the client asked for.
    """
    mod = strip_comments(source("Mod.cs"))
    scen = strip_comments(source("Scenarios.cs"))

    key = re.search(r'PositiveScenarioName\s*=\s*"([^"]+)"', mod)
    assert key, "Mod.PositiveScenarioName is not a string literal"
    desc = re.search(r"public\s+const\s+string\s+Description\s*=\s*\"([^\"]+)\";", scen)
    assert desc, "PrefabStateScenario.Description is not a string literal"
    assert key.group(1) == desc.group(1), (
        f"Mod.PositiveScenarioName is {key.group(1)!r} but the class's Description is "
        f"{desc.group(1)!r}."
    )

    # And the registration actually names the class that carries that description.
    assert re.search(r"Register\s*\(\s*PositiveScenarioName\s*,\s*"
                     r"typeof\s*\(\s*PrefabStateScenario\s*\)\s*\)", mod), (
        "Mod.OnLoad does not register PositiveScenarioName -> typeof(PrefabStateScenario)"
    )


def test_negative_control_is_registered_and_is_a_different_key():
    mod = strip_comments(source("Mod.cs"))
    scen = strip_comments(source("Scenarios.cs"))

    control = re.search(r'NegativeControlScenarioName\s*=\s*"([^"]+)"', mod)
    positive = re.search(r'PositiveScenarioName\s*=\s*"([^"]+)"', mod)
    assert control and positive
    assert control.group(1) != positive.group(1), (
        "the control and the positive scenario share a dictionary key; the second "
        "registration would be skipped as already-present and the control would never run."
    )
    # Both descriptions are prefixed, so neither can collide with a vanilla one silently.
    assert control.group(1).startswith("CS1CRP") and positive.group(1).startswith("CS1CRP"), (
        "a scenario key that does not carry the CS1CRP prefix could collide with a vanilla "
        "description, and `Dictionary.Add` throwing inside a mod load is reported by the game "
        "as a mod error, which the test framework then counts as a test error."
    )
    descriptions = re.findall(r'public\s+const\s+string\s+Description\s*=\s*"([^"]+)"', scen)
    assert control.group(1) in descriptions, (
        f"the control's registration key {control.group(1)!r} matches no class Description "
        f"(found {descriptions})."
    )
    assert re.search(r"Register\s*\(\s*NegativeControlScenarioName\s*,\s*"
                     r"typeof\s*\(\s*PrefabStateNegativeControlScenario\s*\)\s*\)", mod), (
        "Mod.OnLoad does not register the negative control"
    )


def test_registration_fails_closed_on_a_missing_framework():
    """A null `TestScenarioSystem.instance` must log an Error, not silently continue.

    The framework instance is created before mods load (`GameManager.cs:625` vs `:661`), so
    it should always exist. If that order ever changes, the mod would register into nothing,
    the run would complete with zero scenarios of ours, and a green automation result would
    be indistinguishable from a pass. The error line is what makes the difference visible.
    """
    mod = strip_comments(source("Mod.cs"))
    m = re.search(r"\bsystem\s*=\s*TestScenarioSystem\.instance\s*;(.{0,600})",
                  mod, flags=re.S)
    assert m, "Mod.OnLoad does not read TestScenarioSystem.instance"
    body = m.group(1)
    assert re.search(r"if\s*\(\s*system\s*==\s*null\s*\)", body), (
        "Mod.OnLoad does not null-check TestScenarioSystem.instance"
    )
    assert re.search(r"log\.Error\s*\(", body), (
        "the null-instance path does not log an Error. `log.Warn` would be invisible in a "
        "gate that reads for errors, and a comment saying 'this should not happen' is not a "
        "check."
    )
    # It must return before registering: an NRE here would abort the whole mod load.
    assert re.search(r"log\.Error\s*\(.*?\)\s*;\s*return\s*;", body, flags=re.S), (
        "the null-instance path does not return before registering"
    )


def test_registration_is_idempotent():
    """`ModManager.Initialize` can run twice (`GameManager.cs:1725`, reinitialize:true)."""
    mod = strip_comments(source("Mod.cs"))
    assert re.search(r"scenarios\.ContainsKey\s*\(", mod), (
        "Register does not check ContainsKey. A second add of the same key throws out of "
        "Dictionary.Add, and the game logs that as a mod error -- which the framework's "
        "UnityLogger.OnErrorOrHigher hook then counts against the running scenario."
    )


# ------------------------------------------------ 3b. the doc makes checkable claims

DOC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "docs", "SCENARIO-HARNESS.md",
)


def doc() -> str:
    if not os.path.isfile(DOC):
        pytest.skip("docs/SCENARIO-HARNESS.md not present")
    return open(DOC, encoding="utf-8").read()


def test_doc_names_the_six_facts_and_the_anti_vacuous_rule():
    """A runbook that omits the guard invites treating a partial probe as a pass."""
    text = doc()
    for fact in ["`LodMesh` buffer length", "parentless root", "straddling z=0",
                 "`m_AddReversedEndCarriage`", "`m_MaxSpeed`", "bbox fallback"]:
        assert fact in text, f"the doc does not name fact {fact!r}"
    assert "FactsEvaluated" in text and "== 6" in text, (
        "the doc does not state the anti-vacuous-pass rule (FactsEvaluated == 6)"
    )


def test_doc_says_registration_is_explicit_and_not_discovery():
    """The doc's whole reason for existing is the corrected discovery claim."""
    text = doc()
    assert "no registration call" in text and "false for a mod" in text.lower(), (
        "the doc does not correct the 'no registration call' claim"
    )
    for anchor in ["GameManager.cs:625", "GameManager.cs:648", "GameManager.cs:661",
                   "TestFramework.cs:1269", "TestFramework.cs:1217"]:
        assert anchor in text, (
            f"the doc cites no line for the boot-order argument ({anchor} missing), so the "
            f"claim cannot be re-checked by a reader"
        )


def test_doc_traces_why_the_main_menu_world_is_enough():
    """"Prefabs are already there at the main menu" is the load-bearing claim of the design.

    It is the kind of claim that gets asserted once, in a comment, and then quietly stops
    being true when someone adds a system. The doc must carry the trace: which load path runs,
    why the prefab-destroying query is empty on it, and what closes the UIReady/WorldReady
    window.
    """
    text = doc()
    for anchor in ["Purpose.Cleanup", "ResolvePrefabsSystem.cs:546", "LoadedIndex",
                   "GameManager.cs:667", "SystemOrder.cs:1068", "PrefabSystem.cs:757-766"]:
        assert anchor in text, (
            f"the main-menu-availability trace does not cite {anchor!r}, so the claim that the "
            f"prefab database survives to the main menu cannot be re-checked"
        )
    assert "5f" in text or "kFirstMainMenuHangTime" in text, (
        "the trace does not say what closes the UIReady-before-WorldReady window; without it "
        "the probe is reading prefabs that MeshSystem may not have touched yet"
    )


def test_doc_states_the_category_filter_is_a_subset_test():
    text = doc()
    assert "SUBSET" in text.upper(), "the doc does not call the filter a subset test"
    assert "`QA`" in text and "Runtime" in text, (
        "the doc does not record the rejected Category.Runtime choice and the QA choice"
    )


def test_doc_attributes_the_live_run_to_the_parent_and_cites_the_archive():
    """The live run happened, but this lane did not drive it.

    The previous version of this pin asserted the run was *unverified*, because it had not
    happened yet. Flipping the assertion to "the doc says it passed" would be the lazy edit
    and would let the doc claim a result with nothing behind it. What must be pinned is the
    weaker, checkable thing: the doc names who ran it, the commit, the archive, and a line
    number for each quoted log line.
    """
    text = doc()
    assert "ecd91a7" in text, "the doc does not name the commit the live run was made at"
    assert "asset-lab/20261214-171511" in text, (
        "the doc quotes log lines from a live run without naming the archive they came from, "
        "so no reader can check them"
    )
    assert "the parent" in text.lower(), (
        "the doc does not say the parent produced the live result; this lane cannot claim it"
    )
    # Attribution is the whole safety property: an unattributed first-person live claim is
    # exactly the lie this pin exists to stop.
    for banned in ["we observed the scenario pass", "the scenario passes in game",
                   "i ran the scenario"]:
        assert banned.lower() not in text.lower(), (
            f"the doc claims a live result this lane did not produce: {banned!r}"
        )


def test_doc_quotes_the_observed_lines_with_their_line_numbers():
    """A quoted log line is evidence only if a reader can find it again."""
    text = doc()
    for line_no in ["line 2", "line 23", "line 24", "line 45"]:
        assert line_no in text, (
            f"the live-run section does not cite TestScenarios.log {line_no}, so its quotes "
            f"cannot be re-checked"
        )
    for stamp in ["18:27:21.722", "18:27:24.308", "18:27:26.256", "18:27:26.295"]:
        assert stamp in text, (
            f"the live-run section omits timestamp {stamp}; the timings are what distinguish "
            f"a 4.5 s scenario run from a 4-minute hang"
        )


def test_doc_records_the_cs2_test_timeout_cause():
    """The tool reported a timeout on a passing run. That is the single most
    misinterpretable fact in this whole lane, so the explanation is pinned.

    A reader who does not know this will either accept the timeout as a failure or, worse,
    accept a later green as proof. Neither is true: the verdict lives in TestScenarios.log.
    """
    text = doc()
    assert "timeout" in text.lower(), (
        "the doc does not mention that cs2_test reports a timeout on this scenario"
    )
    assert "Automation.log" in text, (
        "the doc does not name Automation.log as the file carrying the completion line"
    )
    assert "TestFramework.cs:585" in text and "TestFramework.cs:479" in text, (
        "the doc does not cite the line that logs 'Finished test scenarios.' and the logger "
        "it is logged on, so the two-file explanation is unverifiable"
    )
    assert "tests.ts" in text, (
        "the doc does not cite the devkit parser that reads only one of the two logs"
    )


def test_doc_gives_a_parent_command_with_the_required_filter():
    text = doc()
    assert "-categoryFilter=QA" in text, (
        "the acceptance recipe does not pass -categoryFilter=QA; without a filter the client "
        "stays in State.Standby and runs nothing"
    )
    assert "cs2_build" in text, (
        "the acceptance recipe does not route the build through cs2_build, which is the path "
        "that verifies the deployed DLL"
    )


def test_doc_does_not_instruct_a_raw_dotnet_build():
    """This lane has no build permission, and a hand-driven `dotnet build` is how a previous
    attempt deleted the live test mod. The recipe must name the devkit path instead.

    `dotnet` may still appear as prose (this paragraph names it), but not as a command.
    """
    text = doc()
    for line in text.splitlines():
        stripped = line.strip().lstrip("$ ").lower()
        assert not stripped.startswith("dotnet build"), (
            f"the doc hands the parent a raw build command: {line.strip()!r}"
        )
        assert "dotnet build " not in stripped or stripped.startswith("do not"), (
            f"the doc hands the parent a raw build command: {line.strip()!r}"
        )


def test_doc_states_that_zero_scenarios_is_not_a_pass():
    text = doc()
    assert "not a pass" in text.lower(), (
        "the doc does not say that a run with no CS1CRP START line is not a pass"
    )


def test_doc_does_not_quote_a_log_line_as_observed():
    """START/FINISH lines in the doc are the SHAPE to expect, and must be labelled so."""
    text = doc()
    assert "START TEST SCENARIO: CS1CRP" in text
    idx = text.index("START TEST SCENARIO: CS1CRP")
    context = text[max(0, idx - 400):idx]
    assert ("expect" in context.lower() or "shape" in context.lower()
            or "passing run writes" in context.lower()), (
        "the sample START/FINISH lines are not introduced as an expectation rather than an "
        "observation"
    )


# ------------------------------- 3c. the shared docs now point at the truth


def _fast_loop() -> str:
    path = os.path.join(os.path.dirname(DOC), "FAST-LOOP.md")
    if not os.path.isfile(path):
        pytest.skip("docs/FAST-LOOP.md not present")
    return open(path, encoding="utf-8").read()


def _brief() -> str:
    path = os.path.join(os.path.dirname(DOC), "NEXT-WAVE-BRIEF.md")
    if not os.path.isfile(path):
        pytest.skip("docs/NEXT-WAVE-BRIEF.md not present")
    return open(path, encoding="utf-8").read()


@pytest.mark.parametrize("loader", [_fast_loop, _brief], ids=["FAST-LOOP", "NEXT-WAVE"])
def test_shared_docs_correct_the_auto_discovery_claim(loader):
    """Two shared docs asserted auto-discovery. Leaving that uncorrected sends the next
    agent at a door that does not open, so the correction is pinned here."""
    text = loader()
    assert "no registration call" not in text.lower().replace(
        "with an explicit registration call", ""
    ), "the doc still asserts auto-discovery with no registration call"
    assert "TestFramework.cs:1269" in text, (
        "the doc does not cite the single RegisterScenarios() call site"
    )
    assert "GameManager.cs:625" in text and "GameManager.cs:661" in text, (
        "the doc does not cite both sides of the ordering argument (625 creates the "
        "framework, 661 loads mods)"
    )


def _paragraph_containing(text: str, needle: str) -> str:
    """The paragraph that actually carries the registration correction.

    A whole-document substring check is not a check: an unrelated "not yet" elsewhere
    satisfies it and the test agrees with itself. Anchor to the paragraph.
    """
    idx = text.find(needle)
    assert idx != -1, f"the doc does not contain {needle!r} at all"
    start = text.rfind("\n\n", 0, idx)
    end = text.find("\n\n", idx)
    return text[start if start != -1 else 0:end if end != -1 else len(text)]


@pytest.mark.parametrize("loader", [_fast_loop, _brief], ids=["FAST-LOOP", "NEXT-WAVE"])
def test_shared_docs_distinguish_verified_order_from_the_observed_run(loader):
    """Both docs used to say the live run was unobserved. It is observed now, so the claim
    changed -- but the ORDER argument is still a source argument, and the observed run is
    evidence for it, not a replacement. A doc that drops the sources and keeps only "it
    worked once" has thrown away the reasoning that makes the next boot predictable."""
    text = loader()
    assert "SCENARIO-HARNESS.md" in text, (
        "the doc does not point at the runbook that carries the live record"
    )
    para = _paragraph_containing(text, "TestFramework.cs:1269")
    low = " ".join(para.lower().split())
    assert "observed" in low, (
        "the registration paragraph no longer says the run was observed, so it still reads "
        f"as pending. Paragraph:\n{para}"
    )
    assert "source" in low, (
        "the registration paragraph dropped the source-verified half of the argument; the "
        f"observed run is corroboration, not the proof. Paragraph:\n{para}"
    )
    assert "ecd91a7" in low, (
        "the registration paragraph claims an observation without naming the commit it was "
        f"made at. Paragraph:\n{para}"
    )
    _assert_no_first_person_observation_claim(para)


_FIRST_PERSON = ("we ", "we've", "i ", "i've", "our lane", "this lane ran",
                 "this lane observed", "i ran", "i observed")


def _assert_no_first_person_observation_claim(para: str) -> None:
    """The observation is real, but it was the parent's. This lane must never take it.

    The old version of this checker required every observation claim to sit under a
    negation, which was right when the run had not happened. Now that it has, the danger is
    the opposite one: the doc saying "we ran it and it passed" when this lane holds no lock,
    cannot launch the game and did not see the screen. So the claim is allowed -- the
    *first person* is not.
    """
    flat = " ".join(para.lower().split())
    for claim in ("observed running", "is observed", "has been observed", "were observed",
                  "verified in game", "seen in game", "ran the scenario"):
        start = 0
        while True:
            idx = flat.find(claim, start)
            if idx == -1:
                break
            start = idx + 1
            window = flat[max(0, idx - 120):idx]
            if any(fp in window for fp in _FIRST_PERSON):
                raise AssertionError(
                    f"the paragraph attributes a live observation to this lane, which has "
                    f"no game access ({claim!r} in {window!r}):\n{para}"
                )


@pytest.mark.parametrize("loader", [_fast_loop, _brief], ids=["FAST-LOOP", "NEXT-WAVE"])
def test_shared_docs_do_not_claim_a_scenario_count(loader):
    """A count in prose that nothing reads back is how a doc starts lying. The runbook
    takes the number from `system.scenarios.Count` instead."""
    text = loader()
    for banned in ["26 scenarios pass", "26 test scenarios available in game"]:
        assert banned.lower() not in text.lower()
    if "registered " in text and "scenario(s) total now" in text:
        assert "read back" in text.lower() or "not assumed" in text.lower(), (
            "the doc quotes a runtime count without saying it is read back at run time"
        )


# ------------------------------------------------------- 4. the probe's completeness

def test_probe_evaluates_six_distinct_facts():
    """Six `Fact(n, ...)` calls, one per fact number, plus the FailAll complement.

    `FactsEvaluated` is only a real measure if every fact passes through `Fact`. A fact
    written as a bare `if (!ok) Failures.Add(...)` would still be caught by the failure
    list, but it would not increment the counter -- and a probe that bailed out before
    reaching it would then look complete.
    """
    code = strip_comments(source("PrefabStateProbe.cs"))
    numbers = set(int(m.group(1)) for m in re.finditer(r"\bFact\s*\(\s*(\d+)\s*,", code))
    assert numbers == set(range(1, 7)), (
        f"the probe calls Fact() for numbers {sorted(numbers)}; the six council facts are "
        f"1..6. A missing number is a fact that is never evaluated but also never reported."
    )
    # FailAll must cover all six, so 'no prefab' cannot produce a partial pass.
    m = re.search(r"private\s+void\s+FailAll\s*\([^)]*\)\s*\{(.{0,400})", code, flags=re.S)
    assert m, "PrefabStateProbe has no FailAll"
    assert re.search(r"i\s*<=\s*6", m.group(1)), (
        "FailAll does not record all six facts as failed, so a missing prefab would leave "
        "FactsEvaluated short and Passed false -- which is correct -- but the run would name "
        "fewer than six reasons."
    )


def test_pass_requires_a_complete_evaluation():
    """`Passed` must demand both no failures AND all six facts."""
    code = strip_comments(source("PrefabStateProbe.cs"))
    m = re.search(r"public\s+bool\s+Passed\s*=>\s*([^;]+);", code)
    assert m, "PrefabStateProbe has no Passed expression body"
    expr = m.group(1)
    assert "Failures.Count == 0" in expr, f"Passed does not require an empty failure list: {expr}"
    assert "FactsEvaluated == 6" in expr, (
        f"Passed does not require all six facts: {expr}. This is THE anti-vacuous-pass guard: "
        f"every one of the six facts is trivially satisfiable by an empty input ('all bones "
        f"typed' is true of zero bones, 'all members agree' is true of zero members), so a "
        f"probe that gave up early would otherwise report success on nothing."
    )


def test_negative_control_perturbs_the_expectation_it_is_given():
    """The control must build a DIFFERENT `Expectations` than `Golden()`.

    If `Mismatched()` returned `Golden()`, or perturbed a field no fact reads, the control
    would assert that the probe fails and the probe would pass -- so the control would fail,
    or worse, a field nobody reads would let it pass while proving nothing.
    """
    code = strip_comments(source("Scenarios.cs"))
    m = re.search(r"private\s+static\s+Expectations\s+Mismatched\s*\([^)]*\)\s*\{(.{0,500})",
                  code, flags=re.S)
    assert m, "PrefabStateNegativeControlScenario has no Mismatched() builder"
    body = m.group(1)
    for field in ["LodMeshCount", "FrontBogieZ", "ExpectReversedTail"]:
        assert field in body, (
            f"Mismatched() does not perturb {field}. Each perturbed field is what proves the "
            f"fact that reads it is live; fact 4's shape check needs ExpectReversedTail, fact "
            f"1's count needs LodMeshCount, and facts 3 and 6 share FrontBogieZ."
        )
    # And it must be handed to the probe, not left on the floor.
    assert re.search(r"new\s+PrefabStateProbe\s*\(\s*Mismatched\s*\(\s*\)\s*\)", code), (
        "the control does not construct the probe with its mismatched expectations"
    )
    # The four expectation-driven facts are named, so a partially dead check is caught.
    must = re.search(r"int\[\]\s+mustFail\s*=\s*\{([^}]*)\}", code)
    assert must, "the control does not list the facts that must trip"
    got = set(int(x) for x in re.findall(r"\d+", must.group(1)))
    assert got == {1, 3, 4, 6}, (
        f"the control requires facts {sorted(got)} to trip; the expectation-driven ones are "
        f"1 (LodMeshCount), 3 (FrontBogieZ), 4 (ExpectReversedTail) and 6 (FrontBogieZ again, "
        f"via m_BogieOffsets). Facts 2 and 5 read no expectation, so they must NOT be required "
        f"here -- on a genuinely broken asset they would fail for real reasons and the control "
        f"would stop being about the checks."
    )


def test_control_reports_its_expected_failure_below_error_level():
    """The control's expected failure must be logged `Warn`, not `Error`.

    `TestScenario.InitializeTestScenario` subscribes `UnityLogger.OnErrorOrHigher`, and its
    handler appends to `m_ErrorsDetected` for every Error/Fatal emitted while a test method
    runs. A control that reports its deliberate mismatch at Error level therefore fails
    itself -- a control that cannot pass, which is the same defect as a check that cannot
    fail.
    """
    code = strip_comments(source("Scenarios.cs"))
    start = code.index("class PrefabStateNegativeControlScenario")
    control = code[start:]
    assert "log.Warn(" in control, "the control does not log its summary at Warn level"
    assert not re.search(r"log\.Error\s*\(", control), (
        "the control logs at Error level. TestScenario's UnityLogger.OnErrorOrHigher hook "
        "counts any Error during a test method against that test, so the control would fail "
        "itself before its own assertions were reached."
    )


def test_scenario_test_methods_are_zero_arg_and_void_or_task():
    """What `CollectTestMethods` accepts, and nothing else.

    `TestScenario.CollectTestMethods` asks
    `GetMethodsWithAttributeAndSignature<TestAttribute>(typeof(void), typeof(Task),
    Array.Empty<Type>())`: a `[Test]` method with a parameter, or returning something else,
    is silently NOT collected. The scenario then starts, runs zero tests, and finishes --
    reported by the framework as a success.
    """
    code = strip_comments(source("Scenarios.cs"))
    found = set()
    # `[\s\S]{0,200}?` rather than `\s*`: the attribute and the method are separated by a
    # blank line and a doc comment in these files, so an anchored whitespace pattern would
    # find nothing and the test would pass by finding nothing to check.
    for m in re.finditer(r"\[Test\]([\s\S]{0,200}?)public\s+([\w<>.\[\]]+)\s+(\w+)\s*\(([^)]*)\)",
                         code):
        found.add((m.group(2), m.group(3), m.group(4).strip()))
    assert found, "no [Test] methods found in Scenarios.cs"
    for ret, name, params in found:
        assert ret in ("void", "Task", "System.Threading.Tasks.Task"), (
            f"[Test] method {name} returns {ret}; CollectTestMethods only accepts void or Task, "
            f"so it would be silently dropped and the scenario would run zero tests."
        )
        assert params == "", (
            f"[Test] method {name} takes ({params}); CollectTestMethods requires zero "
            f"parameters, so it would be silently dropped."
        )
