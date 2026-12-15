"""Pin the in-game identity gate (`tools/testcity/mod/CityGate.cs`).

This lane is offline, so nothing here runs the mod. What these tests *can* do is
hold the gate to the two facts it is easy to get subtly wrong -- the identity it
compares against, and the purpose it will accept -- against the values in
`tools/testcity.py`, which is the other half of the same contract.

The interesting one is the purpose. The obvious implementation is
`context.purpose == Purpose.LoadGame`, and it is wrong for a real class of saves
because the engine rewrites the purpose during deserialization. A gate that
refuses forever is not a safe gate: the lane's symptom is "the builder quietly
stopped" and the cause is far away. See the comment in `PinnedCity.IsLive`.
"""
import re

import testcity


def _gate() -> str:
    return (testcity.mod_source_dir() / "CityGate.cs").read_text(encoding="utf-8")


def _code_only(src: str) -> str:
    """Source with comment lines removed (the doc comments quote the trap on purpose)."""
    out = []
    for line in src.splitlines():
        s = line.strip()
        if s.startswith("//") or s.startswith("///") or s.startswith("*"):
            continue
        out.append(line)
    return "\n".join(out)


def test_the_gate_reads_the_live_instigator_guid_not_a_filename():
    """A filename is a guess; `LoadGameSystem.context.instigatorGuid` is the provider's answer.

    `MapPanelSystem.cs:584` reads the same field
    (`m_CurrentSourceDataGuid = serializationContext.instigatorGuid`), and
    `GameManager.cs:1159` sets it to the asset the session was started from.
    """
    code = _code_only(_gate())
    assert "LoadGameSystem" in code, "the gate no longer reads the live load context"
    assert "instigatorGuid" in code, (
        "the gate does not compare the loaded context's instigator GUID"
    )
    # The comparison is against the pinned GUID, not against the arm file's text.
    assert re.search(r"guid\s*!=\s*kSaveGuid", code), (
        "the gate does not compare the loaded GUID to the pinned one"
    )


def test_the_gate_accepts_the_purpose_the_engine_leaves_behind():
    """`SerializerSystem` rewrites a save's purpose on deserialize; the gate must allow it.

    `Game.Serialization/SerializerSystem.cs:139-152`:

        Purpose purpose = context.purpose switch
        {
            Purpose.LoadMap  => Purpose.NewMap,
            Purpose.LoadGame => Purpose.NewGame,
            _ => context.purpose,
        };
        ...
        m_LoadGameSystem.context = context;   // :154

    so on a save without `FormatTags` the *live* context reports `NewGame` after a
    `Purpose.LoadGame` load (`GameManager.cs:1302`). Refusing that is refusing the
    pinned save on alternate boots -- the worst kind of flake, because it depends
    on which save format the game last wrote back.

    The identity does not rest on the purpose at all: a map autoload carries the
    map's GUID and a main-menu cleanup carries none, so only a load of the pinned
    `.cok` can carry `kSaveGuid`.
    """
    code = _code_only(_gate())
    accept = re.search(r"if \(context\.purpose != Purpose\.(\w+)(.*?)\)\s*\{", code, re.S)
    assert accept, "could not find the purpose check in CityGate.cs"
    allowed = {accept.group(1)} | set(re.findall(r"context\.purpose != Purpose\.(\w+)",
                                               accept.group(2)))
    assert "LoadGame" in allowed
    assert "NewGame" in allowed, (
        "the gate refuses Purpose.NewGame, which is what the engine rewrites a "
        "LoadGame context to when the save carries no FormatTags "
        "(SerializerSystem.cs:141)"
    )
    assert "NewMap" in allowed, "the same rewrite exists for LoadMap -> NewMap"
    # And the purposes that can never be this save stay refused.
    for never in ("Cleanup", "SaveGame", "LoadMap"):
        assert never not in allowed, f"the gate accepts Purpose.{never}"


def test_the_python_guard_and_the_c_sharp_gate_read_different_evidence_on_purpose():
    """They must differ here, and the difference is not an inconsistency to "fix".

    The tool reads the *log*: `GameManager.cs:1097` logs the purpose `Load` was
    called with, which is `LoadGame` (`:1302`). The mod reads the *live context*,
    which the engine may have rewritten by the time a system sees it. So the tool
    can require `LoadGame` strictly (`SAVE_LOAD_PURPOSE`), and the mod has to admit
    the rewrite. Pinning this keeps a future reader from unifying the two.
    """
    assert testcity.SAVE_LOAD_PURPOSE == "LoadGame"
    code = _code_only(_gate())
    assert "Purpose.NewGame" in code, (
        "if the gate now matches the tool exactly, it has re-introduced the "
        "never-opens bug; check SerializerSystem.cs:139-152 before changing this"
    )


def test_the_gate_is_read_only_apart_from_discarding_a_bad_arm():
    """The gate judges; it does not edit the city, the save or the settings.

    The only writes it is allowed are deleting an arm file it has decided is not
    an arm (expired / future-dated), because leaving that file in place would let
    every later check judge it fresh forever.
    """
    code = _code_only(_gate())
    for forbidden in ("File.Write", "blockingPopups", "UnlockAllMilestones",
                      "SaveGameSystem", "File.Copy", "Directory.Delete"):
        assert forbidden not in code, f"the gate writes something it should not: {forbidden}"
    deletes = re.findall(r"DeleteQuietly\(", code)
    assert len(deletes) >= 2, "expected the future-dated and expired arm discards"
