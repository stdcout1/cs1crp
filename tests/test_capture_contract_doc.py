"""`docs/CAPTURE-CONTRACT.md` says what the tool promises; this checks it still does.

A contract doc that drifts from the code is worse than no doc -- a caller reads the
table, trusts it, and gets the old behaviour. So every number and every table row in
the doc that is *checkable from the code* is checked here, by reading the doc as
data and comparing against `live_shot`.

What is deliberately not tested here: the prose, and the measurements. The
measurements live in `tests/test_subject_gate_calibration.py`, which measures them on
real frames; repeating them here would just encode the same numbers twice.
"""
from __future__ import annotations

import inspect
import os
import re
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(REPO, "tools"))
sys.path.insert(0, HERE)

import live_shot  # noqa: E402
import city_info  # noqa: E402

DOC = os.path.join(REPO, "docs", "CAPTURE-CONTRACT.md")


@pytest.fixture(scope="module")
def doc():
    assert os.path.exists(DOC), f"the contract doc is missing: {DOC}"
    with open(DOC, encoding="utf-8") as f:
        return f.read()


FAST_LOOP = os.path.join(REPO, "docs", "FAST-LOOP.md")


class TestTheTwoDocsDoNotContradictEachOther:
    """FAST-LOOP is the one people read first; it must not teach the old behaviour.

    The flag was documented for months as "do not fail just because a centred UI
    panel covers the subject", which reads as a pass. Both docs now have to say
    exit 5, because a fix that lives in one doc and not the other is a fix that
    gets reverted by the next person who reads the other one.
    """

    def test_fast_loop_does_not_teach_a_pass_for_allow_occluded(self):
        with open(FAST_LOOP, encoding="utf-8") as f:
            text = f.read()
        assert "framed-occluded" in text, (
            "FAST-LOOP must name the verdict a skipped overlay gate produces")
        assert re.search(r"exits \*\*5\*\*", text), (
            "FAST-LOOP must state the exit code, or a reader keeps the old mental "
            "model that the flag turns a failure into a pass")

    def test_the_old_help_string_is_gone_from_the_cli(self):
        """The literal promise that made the flag look like a pass."""
        src = inspect.getsource(live_shot)
        assert "do not fail just because a centred UI panel" not in src, (
            "the flag's help text must describe what it does now (report and exit 5, "
            "never pass), not what it used to do")


class TestTheExitCodeTableIsTrue:
    """The table a caller branches on. If it is wrong, automation does the wrong thing."""

    def test_the_documented_exit_codes_are_the_real_ones(self, doc):
        assert live_shot.EXIT_PASS == 0
        assert live_shot.EXIT_ERROR == 1
        assert live_shot.EXIT_VISUAL == 2
        assert live_shot.EXIT_IDENTITY == 3
        assert live_shot.EXIT_TRANSPORT == 4
        assert live_shot.EXIT_UNVERIFIED == 5

    def test_the_visual_and_identity_codes_are_distinct(self):
        """The whole point of 2 vs 3: our picture is wrong, vs we declined to act."""
        assert live_shot.EXIT_VISUAL != live_shot.EXIT_IDENTITY
        assert live_shot.EXIT_VISUAL != 0 and live_shot.EXIT_IDENTITY != 0

    def test_every_verdict_in_the_doc_is_one_the_tool_emits(self, doc):
        """`verdict` strings are compared by callers, so a typo in the doc is a bug."""
        documented = set(re.findall(
            r"`(pass|framed-only|framed-occluded|failed|visual-fail|refused)`", doc))
        verdicts = ("pass", "framed-only", "framed-occluded", "failed", "visual-fail",
                    "refused")
        assert set(verdicts) <= documented, documented
        src = inspect.getsource(live_shot)
        for v in verdicts:
            assert f'"{v}"' in src, f"the doc names verdict {v!r} but the tool never sets it"

    def test_the_non_zero_exit_for_an_unrun_gate_is_promised_by_the_doc(self, doc):
        """The one row a caller is most likely to miss, and the one that matters.

        Exit 5 is what stops a CI job that tests `rc != 0` from accepting a frame
        produced with `--allow-occluded`. If the doc stops saying so, or the tool
        stops doing it, an unverified frame becomes a green build.
        """
        assert "| 5 | `framed-occluded` |" in doc, (
            "the contract doc must carry the exit-5 row; a caller reads the table")
        assert re.search(r"skipped gate is not a passed gate", doc, re.IGNORECASE)
        assert '"framed-occluded"' in inspect.getsource(live_shot)


class TestTheSubjectBoundsInTheDocAreTheRealOnes:
    def test_the_documented_bound_values_match_the_constants(self, doc):
        """Parse the bounds table and compare, so editing a constant flags the doc."""
        rows = re.findall(r"^\|\s*([a-z][a-z -]+?)\s*\|([^|]*)\|[^|]*\|",
                          doc, re.MULTILINE)
        table = {}
        for name, cell in rows:
            m = re.search(r"([\d.]+)\s*%", cell)
            if m:
                table[name.strip()] = float(m.group(1))
        assert table, "no bounds rows found in the doc's table"
        assert table["presence floor"] == pytest.approx(live_shot.SUBJECT_MIN_FRAC * 100,
                                                        abs=0.05)
        assert table["volume ceiling"] == pytest.approx(live_shot.SUBJECT_MAX_FRAC * 100,
                                                        abs=0.05)
        assert table["extent ceiling"] == pytest.approx(
            live_shot.SUBJECT_MAX_BBOX_FRAC * 100, abs=0.05)
        assert table["fill floor"] == pytest.approx(live_shot.SUBJECT_MIN_FILL * 100, abs=0.05)
        assert table["outside-bbox"] == pytest.approx(
            live_shot.SUBJECT_MAX_OUTSIDE_FRAC * 100, abs=0.05)

    def test_the_doc_says_the_bounds_are_calibrated_and_names_the_test(self, doc):
        """An uncalibrated threshold is a guess; the doc must point at the measurement."""
        assert "tests/test_subject_gate_calibration.py" in doc
        assert "calibrat" in doc.lower()


class TestTheClaimsContractIsEnforcedByTheTool:
    """The doc's promises about `claims` are the ones a reader relies on most."""

    def test_visual_acceptance_is_false_on_a_pass(self, tmp_path):
        """`pass` must never mean "accepted": a static shot cannot certify a livery."""
        import bridge_stub

        live = live_shot.loaded_city
        try:
            live_shot.loaded_city = city_info.in_test_city
            with bridge_stub.StubBridge() as stub:
                monkey_once = live_shot.BRIDGE
                live_shot.BRIDGE = stub.base_url
                try:
                    stub.world.shot_delay = 0.1
                    rep = live_shot.shot("GOMP36PH", out=str(tmp_path / "s.png"),
                                         view="right")
                finally:
                    live_shot.BRIDGE = monkey_once
        finally:
            live_shot.loaded_city = live

        assert rep["verdict"] == "pass", rep.get("error")
        assert rep["claims"]["visual_acceptance"] is False, (
            "the doc promises visual_acceptance is always false, and review_required "
            "always true: a static shot is permission to look, not acceptance")
        assert rep["review_required"] is True
        assert rep["claims"]["captured"] is True
        assert rep["claims"]["subject_proven_present"] is True

    def test_the_doc_names_the_city_guid_that_the_tool_pins(self, doc):
        assert live_shot.TEST_CITY_GUID in doc

    def test_the_doc_states_there_is_no_override(self, doc):
        """The single most important sentence in the doc for anyone in a hurry."""
        assert re.search(r"no override", doc, re.IGNORECASE)
        assert re.search(r"`require_test_city\(\)`[^.]*\bno arguments\b", doc) or \
               "takes **no arguments**" in doc


class TestTheNoOverrideRuleIsStructural:
    """The doc promises the signature has no override; the signature is the proof."""

    def test_require_test_city_takes_no_parameters(self):
        sig = inspect.signature(live_shot.require_test_city)
        assert list(sig.parameters) == [], (
            "require_test_city grew a parameter; the contract says there is no override, "
            "and any parameter here is one (see tests/test_testcity_guard.py)")

    def test_the_schema_string_matches_the_doc(self, doc):
        assert live_shot.SCHEMA in doc, (
            f"the report schema is {live_shot.SCHEMA!r} but the doc does not say so; a "
            "caller parsing reports reads the doc for the version")


class TestTheDocDoesNotClaimWhatTheToolCannotDo:
    def test_the_limitations_section_exists(self, doc):
        assert "cannot tell you" in doc.lower()
        for limitation in ("livery", "behaviour", "routing"):
            assert limitation in doc.lower(), (
                f"the doc must name {limitation!r} as out of scope; a verified capture "
                "tool that over-claims is the failure mode this section prevents")
