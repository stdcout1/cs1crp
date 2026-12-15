"""The MP36PH physics decision must hold in every place the values are written.

`docs/MP36PH-PHYSICS.md` explains *why* the numbers are what they are; this test
keeps the explanation and the code from drifting apart. Three artefacts have to
agree:

  1. `tests/test_port_mp36ph.py:STATS` — what the editor run applies with
     `/prefab/set` (read live by `test_port_mp36ph.py::TestPortLive`).
  2. the decision table in `docs/MP36PH-PHYSICS.md` — the "Chosen" column.
  3. the `.cok` route — `tools/build_cs2_train.cs1_vehicle_to_spec`, which is
     also exercised through the assembled `out/MP36PH_Bombardier.cok`.

The values cannot live in `ProjectFiles/GOMP36PH/settings.json`: that file's
schema is `Colossal.AssetPipeline.Settings`, which has no physics fields and is
closed with `additionalProperties = false`. See the doc for the evidence.

    pytest tests/test_mp36ph_physics.py -q
"""
from __future__ import annotations

import os
import re

import pytest

import build_cs2_train as B
from test_port_mp36ph import STATS

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
PHYSICS_DOC = os.path.join(ROOT, "docs", "MP36PH-PHYSICS.md")

# The decision, stated once. Everything else must match these.
DECIDED = {
    "m_MaxSpeed": 86.4,
    "m_Acceleration": 1.0,
    "m_Braking": 2.0,
    "m_EnergyType": "Fuel",
}

# CS1's own `VehicleInfo` on `GO MP36 Classic 8-Car`, read out of
# out/GO_MP36_Classic_8-Car/manifest.json.
CS1_ASSET = {"m_maxSpeed": 24.0, "m_acceleration": 1.0, "m_braking": 2.0}

# EnergyTypes: Fuel = 1, Electricity = 2 (Game.Vehicles/EnergyTypes.cs).
ENERGY_TYPES = {"Fuel": 1, "Electricity": 2}


def _cells(line: str) -> list:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _unquote(cell: str) -> str:
    """Drop the markdown code ticks a table cell wraps a value in."""
    return cell.strip().strip("`").strip()


def doc_table() -> dict:
    """Parse the decision table: `CS2 key -> chosen value` from its columns.

    The columns are fixed by a marker comment above the table so a reformat is a
    test failure rather than a silent mismatch.
    """
    with open(PHYSICS_DOC, encoding="utf-8") as f:
        lines = f.read().splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith("<!-- Keep the columns"))
    header = next(i for i in range(start, len(lines)) if lines[i].startswith("| CS2 key"))
    keys = [_unquote(c) for c in _cells(lines[header])]
    rows = {}
    for line in lines[header + 2:]:
        if not line.startswith("|"):
            break
        cells = _cells(line)
        rows[_unquote(cells[0])] = dict(zip(keys, cells))
    return rows


class TestDocTable:
    def test_table_covers_exactly_the_decided_keys(self):
        assert set(doc_table()) == set(DECIDED)

    @pytest.mark.parametrize("key", sorted(DECIDED))
    def test_chosen_column_matches_the_decision(self, key):
        got = _unquote(doc_table()[key]["Chosen"])
        want = DECIDED[key]
        if isinstance(want, str):
            assert got == want, f"{key}: doc says {got!r}, decided {want!r}"
        else:
            assert float(got) == want, f"{key}: doc says {got!r}, decided {want!r}"

    def test_every_row_states_a_unit_and_a_reason(self):
        for key, row in doc_table().items():
            assert row["Unit"], f"{key}: no unit"
            assert len(row["Reason"].split()) >= 6, f"{key}: reason is a stub"

    def test_cs1_column_is_the_asset_value(self):
        """The CS1 column must quote the asset, so a re-dump cannot quietly diverge."""
        rows = doc_table()
        for cs2_key, cs1_key in (("m_MaxSpeed", "m_maxSpeed"),
                                 ("m_Acceleration", "m_acceleration"),
                                 ("m_Braking", "m_braking")):
            got = _unquote(rows[cs2_key]["CS1 asset"])
            assert float(got) == CS1_ASSET[cs1_key], \
                f"{cs2_key}: doc CS1 value {got!r} != manifest {CS1_ASSET[cs1_key]!r}"


class TestPortStats:
    """`STATS` is what the live test applies to the imported prefab."""

    def test_stats_are_the_decision(self):
        assert STATS == DECIDED

    def test_stats_carry_a_unit_bearing_max_speed(self):
        # A straight copy of CS1's 24 would be a 24 km/h train: the 3.6 error.
        assert STATS["m_MaxSpeed"] == pytest.approx(CS1_ASSET["m_maxSpeed"] * 3.6)


class TestCokRoute:
    """The `.cok` route must bake the same numbers, energy type included."""

    def test_spec_from_cs1_manifest_is_the_decision(self):
        spec = B.cs1_vehicle_to_spec("MP36PH", CS1_ASSET, energy_type=ENERGY_TYPES["Fuel"])
        assert spec.max_speed == DECIDED["m_MaxSpeed"]
        assert spec.acceleration == DECIDED["m_Acceleration"]
        assert spec.braking == DECIDED["m_Braking"]
        assert spec.energy_type == ENERGY_TYPES[DECIDED["m_EnergyType"]]

    def test_energy_type_is_caller_supplied_because_cs1_has_no_such_field(self):
        """CS1's `VehicleInfo` has no energy field, so this must be a parameter.

        If it defaulted, a diesel would silently import as an electric -- which is
        exactly the drift this test exists to catch.
        """
        default = B.cs1_vehicle_to_spec("MP36PH", CS1_ASSET)
        diesel = B.cs1_vehicle_to_spec("MP36PH", CS1_ASSET,
                                       energy_type=ENERGY_TYPES["Fuel"])
        assert (diesel.energy_type, default.energy_type) == (1, 2), \
            "Fuel must be 1 and the electric default 2, or the port ships the wrong energy"


class TestAssembledPackage:
    """`out/MP36PH_Bombardier.cok` is committed, so it can drift on its own.

    It did: the packager defaulted `m_EnergyType` to Electricity, so a diesel
    shipped as an electric until the caller had to say otherwise.
    """

    COK = os.path.join(ROOT, "out", "MP36PH_Bombardier.cok")

    @pytest.fixture(scope="module")
    def prefabs(self):
        import cok
        if not os.path.isfile(self.COK):
            pytest.skip(f"assembled package missing: {self.COK}")
        package = cok.read_package(self.COK)
        # Only the prefab entries that declare the train physics fields.
        return {name: entry.data.decode("utf-8")
                for name, entry in package.entries.items()
                if name.endswith(".Prefab") and b"m_MaxSpeed" in entry.data}

    @pytest.mark.parametrize("key", sorted(DECIDED))
    def test_packaged_prefabs_carry_the_decided_values(self, prefabs, key):
        want = DECIDED[key]
        want_n = ENERGY_TYPES[want] if isinstance(want, str) else want
        seen = 0
        for name, text in prefabs.items():
            m = re.search(rf'"{key}":\s*([-0-9.eE+]+)', text)
            if not m:
                continue
            got = float(m.group(1))
            assert got == want_n, f"{name}.{key} is {got}, decided {want_n}"
            seen += 1
        assert seen, f"no packaged prefab declares {key}"


class TestSettingsJsonCannotHoldPhysics:
    def test_settings_json_has_no_physics_keys(self):
        """The task pointed at settings.json; this records why it cannot apply."""
        import json
        path = os.path.join(ROOT, "ProjectFiles", "GOMP36PH", "settings.json")
        with open(path, encoding="utf-8") as f:
            settings = json.load(f)
        assert set(settings) == {"sharedAssets"}
        assert not any(re.search(r"speed|accel|brak|energy",
                                 k, re.IGNORECASE) for k in settings)
