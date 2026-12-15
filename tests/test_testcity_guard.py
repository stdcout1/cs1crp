"""The test-city rule has to be enforced where shots are taken, not just documented.

The operator's standing instruction is "from now on dont load my cities, use a test
city". That arrived as a convention: nothing in the tooling refused to operate on a
save that was not the test city, so a lane that booted the wrong save would happily
screenshot it and report confident evidence about a world it was told not to touch.
Worse, the game autosaves every 60 s while a city is open.

The guard has since been tightened twice, and both tightenings are pinned here:

  * **there is no override.** The old `require_test_city(strict=False)` "deliberate"
    escape hatch is gone. Placing an object in a loaded city writes it into that
    city's in-memory world and the autosave persists it, so "just this once" is a
    write to someone else's save. A keyword that lowers the guard is how a lane ends
    up persuaded it is allowed.
  * **unknown refuses.** The old behaviour was to warn and continue when it could
    not name the loaded city, on the theory that an env gap is not a wrong city. But
    the failure it fails to distinguish is "test city, logging gap" from "DemoCity",
    and the cost of guessing wrong is a mutated save, not a bad screenshot.

`--boot` is not a way past any of this: `shot()` runs the gate on every path. The
historic bug was skipping the check *because* `--boot` was passed, which also skipped
it when a city was already loaded.

No game, no Blender, no bridge: `require_test_city` reads the SceneFlow log through
`testcity.status()` and both are monkeypatched.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import live_shot  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import city_info  # noqa: E402

PINNED = live_shot.TEST_CITY_GUID


def test_the_pinned_guid_is_the_one_testcity_installs():
    """A typo here would silently disable the guard in the permissive direction."""
    from tools import testcity

    assert testcity.PINNED_GUIDS["SaveGameMetadata"] == PINNED
    assert testcity.START_GAME_GUID == PINNED


@pytest.mark.parametrize("asset,expected", [
    (f"CS1CRP Test City (SaveGameMetadata:{PINNED} $334 [assetdb://user/Saves/x/y.cok])", True),
    ("DemoCity (SaveGameMetadata:aaaabbbbccccddddeeeeffff00001111 $9 [assetdb://user/Saves/x/b.cok])", False),
])
def test_is_test_city_reads_the_guid_out_of_the_asset_string(monkeypatch, asset, expected):
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(
                            asset=asset, asset_kind=None, asset_guid=None,
                            is_test_city=PINNED in asset))
    info = live_shot.loaded_city()
    assert info["is_test_city"] is expected


def test_a_non_test_city_refuses(monkeypatch):
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(
                            asset="DemoCity (...)", asset_kind=None, asset_guid=None,
                            is_test_city=False))
    with pytest.raises(SystemExit) as e:
        live_shot.require_test_city()
    assert "not the test city" in str(e.value)


def test_there_is_no_override_keyword():
    """The escape hatch must not come back: no `strict`, no `force`, no `allow`.

    A guard that accepts a flag to ignore itself is a guard that gets flagged.
    """
    import inspect

    params = set(inspect.signature(live_shot.require_test_city).parameters)
    assert params == set(), f"require_test_city grew parameters {params}; a guard takes none"
    assert not hasattr(live_shot, "Override") and not hasattr(live_shot, "ALLOW_OVERRIDE")


def test_the_refusal_is_an_identity_exit_not_a_visual_one(monkeypatch):
    """A caller must be able to tell "refused to touch the world" from "bad picture"."""
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(
                            asset="DemoCity (...)", asset_kind=None, asset_guid=None,
                            is_test_city=False))
    with pytest.raises(live_shot.Refusal) as e:
        live_shot.require_test_city()
    assert e.value.exit_code == live_shot.EXIT_IDENTITY
    assert live_shot.EXIT_IDENTITY != live_shot.EXIT_VISUAL


def test_unknown_state_refuses(monkeypatch):
    """An unnameable city is a refusal. "Warn and carry on" is how a save gets written.

    The old test asserted the opposite ("if it cannot tell, warn rather than block").
    That reasoning treats the two worlds as equally cheap to get wrong; they are not.
    """
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: {"asset": None, "is_test_city": None, "error": "no env",
                                 "mode": None, "purpose": None, "loads": None,
                                 "session": None, "log_offset": None})
    with pytest.raises(SystemExit) as e:
        live_shot.require_test_city()
    assert "cannot confirm which city" in str(e.value)


@pytest.mark.parametrize("phase", ["stopped", "booting", "loading", "main-menu", "in-editor"])
def test_a_phase_that_is_not_in_city_refuses(monkeypatch, phase):
    """A prefab can only be placed into a loaded world, so any other phase is a no."""
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(phase=phase))
    with pytest.raises(SystemExit) as e:
        live_shot.require_test_city()
    assert "not in a city" in str(e.value)


def test_the_test_city_in_city_is_accepted(monkeypatch):
    monkeypatch.setattr(live_shot, "loaded_city", city_info.in_test_city)
    info = live_shot.require_test_city()
    assert info["is_test_city"] is True


def test_boot_does_not_skip_the_city_gate(monkeypatch, tmp_path):
    """The regression that matters: `--boot` with someone's city already open.

    testcity.boot() says "already in a city, nothing to do"; the run must then
    still refuse, because the city it found is the operator's.

    This test *once launched the game*. `live_shot` does `import testcity`, which
    Python resolves against `tools/` on `sys.path`, giving a different module object
    than `from tools import testcity`. Patching the latter was a silent no-op, so
    the real `boot()` ran. `tests/conftest.py` now aliases the two names onto one
    module; the assertion below is what makes that aliasing load-bearing rather than
    decorative, and the autouse sandbox means a future miss fails instead of
    launching.
    """
    import testcity as imported_flat
    from tools import testcity

    assert testcity is imported_flat, (
        "the two import names must be one module object or a monkeypatch on "
        "`tools.testcity` misses the object `live_shot` actually calls")

    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(
                            asset="DemoCity (SaveGameMetadata:ffff)", asset_kind=None,
                            asset_guid=None, is_test_city=False))
    monkeypatch.setattr(imported_flat, "status",
                        lambda: {"process": True, "phase": "in-city",
                                 "asset": "DemoCity (SaveGameMetadata:ffff)"})
    monkeypatch.setattr(live_shot, "alive", lambda *a, **k: True)

    launched = []
    monkeypatch.setattr(imported_flat, "boot",
                        lambda *a, **k: launched.append(1) or {"pid": 0})

    rep = live_shot.shot("GOMP36PH", out=str(tmp_path / "s.png"), boot=True)
    assert rep["verdict"] == "refused", rep
    # `--boot` must not even be attempted when a city is already loaded and is not
    # the test city: booting on top of a loaded city cannot help, and the refusal
    # must come from the identity gate.
    assert not launched, "the run booted before deciding the city was wrong"
    assert "not the test city" in rep["error"]
    # and it must not have asked the bridge for anything at all
    assert rep["steps"].get("gate") is None
    assert not (tmp_path / "s.png").exists()
