"""Extract the reference wire shape from the third-party MetroRusich train.

The point is to answer, from real shipped artefacts rather than from guesswork:
* which fields a MultipleUnitTrainFrontPrefab must carry
* how a carriage list is expressed (refs? direction? counts)
* what the Mesh prefabs look like (bones, LOD chain, colour channels)

Run with `python tools/refshape.py`.
"""

from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REF = os.path.join(HERE, "samples", "reference_train")

FRONT = "MetroRusichx5_e2e31bc8e5ab1066356de4b1c74c0515.Prefab"


def load(name: str) -> str:
    with open(os.path.join(REF, name), encoding="utf-8-sig") as f:
        return f.read()


def refs(text: str) -> list:
    """Every `$fstrref:"..."` token, in document order."""
    return re.findall(r'\$fstrref:"([^"]*)"', text)


def main() -> int:
    text = load(FRONT)
    print(f"== {FRONT}")
    print(f"   bytes={len(text)}  refs={len(refs(text))}")

    # The prefab's own scalar fields, read positionally off the text: the dialect
    # is not strict JSON (unquoted $fstrref, positional value-type members), so
    # json.loads cannot be used and regex is the honest tool.
    for key in ("m_MinMultipleUnitCount", "m_MaxMultipleUnitCount",
                "m_AddReversedEndCarriage", "m_MaxSpeed", "m_Acceleration",
                "m_Braking", "m_TrackType", "m_EnergyType"):
        m = re.search(rf'"{key}":\s*([-0-9.eE+]+|true|false)', text)
        print(f"   {key} = {m.group(1) if m else '<absent>'}")

    # Carriage wiring: each entry is a carriage prefab ref plus a direction and
    # a min/max count. This is the whole multiple-unit mechanism.
    body = text[text.index('"m_Carriages"'):]
    entries = re.findall(
        r'"m_Carriage":\s*\$fstrref:"([^"]+)"\s*,'
        r'\s*"m_Direction":\s*(\d+)\s*,'
        r'\s*"m_MinCount":\s*(\d+)\s*,'
        r'\s*"m_MaxCount":\s*(\d+)', body)
    print(f"   carriage entries: {len(entries)}")
    seen = {}
    for cid, direction, lo, hi in entries:
        seen.setdefault(cid, []).append((direction, lo, hi))
        print(f"     {cid} dir={direction} {lo}..{hi}")

    # Distinct carriage prefabs are the real content requirement: a port must
    # supply one Mesh prefab per distinct carriage, plus its own LOD chain.
    print(f"   distinct carriages: {len(seen)}")

    # Which prefab files exist here at all, and what type each declares.
    print("\n== prefabs in the reference package")
    for name in sorted(os.listdir(REF)):
        if not name.endswith(".Prefab"):
            continue
        t = load(name)
        m = re.search(r'"\$type":\s*"0\|([^",]+)', t)
        n = re.search(r'"name":\s*"([^"]*)"', t)
        print(f"   {n.group(1) if n else '?':<34} {m.group(1).split(',')[0] if m else '?'}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
