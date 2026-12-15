"""One canonical "the pinned test city is loaded" answer, for every test that stubs it.

`live_shot.require_test_city()` refuses unless the city gate can name *five* facts:
the phase, the identity (`SaveGameMetadata:<pinned GUID>`), the mode and purpose of
the load that produced it (`Game` / `LoadGame`), how many loads this session has
performed, and the session that performed them. A test that hands in only
`{"asset": ..., "is_test_city": True, "phase": "in-city"}` is therefore refused --
correctly, because that is exactly the shape a caller would produce if it could not
say *why* the city is loaded.

The fix belongs here, not in the guard: a stub that cannot state the load is a stub
that would pass in a session that had autoloaded a map as a new game. So this helper
builds the full, honest answer once, and every test that wants "the good city" asks
for it. A test that wants a *bad* city overrides one field

    city_info.in_test_city(is_test_city=False)
    city_info.in_test_city(foreign_session={"lane": "asset-proof", "since": 1.0})

so that the failure it provokes is the field it changed.
"""
from __future__ import annotations

PINNED = "c51c00000000000000000000000000a1"
ASSET = f"CS1CRP Test City (SaveGameMetadata:{PINNED} $334 [assetdb://user/Saves/x/y.cok])"


def in_test_city(**over) -> dict:
    """The full answer for the pinned save, loaded as a save in game mode."""
    info = {
        "asset": ASSET,
        "asset_kind": "SaveGameMetadata",
        "asset_guid": PINNED,
        "is_test_city": True,
        "phase": "in-city",
        "last_load": {"mode": "Game", "purpose": "LoadGame", "is_save_load": True},
        # Repeated flat, because a caller may report either shape and the gate reads
        # both; keeping them consistent here is what makes the fixture honest.
        "mode": "Game",
        "purpose": "LoadGame",
        "loads": 1,
        "session": "31:0123456789ab",
        "log_offset": 31,
        "foreign_session": None,
    }
    info.update(over)
    for key in ("mode", "purpose"):
        if key in over:
            info["last_load"] = {**info["last_load"], key: over[key]}
    return info
