"""The game lock must be one lock for the installation, and must not honour a dead owner.

Two defects are pinned here, both measured on 2026-12-14:

1. **It was not shared.** `LOCKDIR` was `<repo>/scratch/locks/game.lock`, i.e. one
   lock *per worktree*. Eighteen worktrees of this repo exist and each lane works
   in its own, so every lane held its own private "lock" and two lanes could boot
   the single shared `Cities2.exe` while each was told it owned it. The lock now
   lives outside the repo (`%LOCALAPPDATA%/cs1crp/game.lock`, override with
   `CS1CRP_GAMELOCK_DIR`), and `test_two_worktrees_contend_for_one_lock` proves
   exclusion across directories.

2. **Its liveness was meaningless.** The record stored `os.getpid()` -- the pid of
   the one-shot CLI, which exits the moment `take` returns. Every later "is the
   holder alive" check therefore asked about a process that could not exist, so
   either a live lane looked dead (and its lock was stolen) or a dead lane looked
   live for 45 minutes. Four vehicle lanes each burned a whole 30-minute budget
   waiting for pid 22560, which had died 28 minutes earlier. The record now names
   a long-lived *owner* process, plus that process's start time (so a recycled pid
   cannot impersonate it), and the lease never overrules a live owner.

The remaining tests are the contract around that: re-entry is per owner process,
contention is decided atomically (two takers that read the same stale record
cannot both win), a crashed lane leaves nothing that blocks the next one, and the
CLI's exit codes and messages are what a lane actually reads.
"""

import datetime
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import gamelock  # noqa: E402


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


@pytest.fixture()
def lockdir(tmp_path, monkeypatch):
    """Point the whole lock module at a temp directory.

    Only `LOCKDIR` is patched: every path is derived from it at call time, so one
    override moves the record *and* the claim file. A second constant to patch is
    how the claim stayed in the real `%LOCALAPPDATA%` while the record went to
    tmp, and every take failed on a missing directory.
    """
    d = tmp_path / "game.lock"
    monkeypatch.setattr(gamelock, "LOCKDIR", str(d))
    # Tests must be deterministic whether or not the operator has the game open.
    monkeypatch.setattr(gamelock, "_game_running", lambda: False)
    return d


def _write_holder(d, lane, pid, *, owner=True, age_minutes=0.0, extra=None):
    d.mkdir(parents=True, exist_ok=True)
    ts = (datetime.datetime.now(datetime.timezone.utc)
          - datetime.timedelta(minutes=age_minutes)).isoformat()
    rec = {"lane": lane, "since": ts, "heartbeat": ts, "why": "test"}
    if owner:
        rec["owner"] = {"pid": pid, "started": gamelock._process_start_time(pid) if pid else None}
        rec["version"] = 2
    # A v1 record has only a top-level pid; both shapes must keep working.
    rec["pid"] = pid
    rec.update(extra or {})
    (d / "owner.json").write_text(json.dumps(rec), encoding="utf-8")
    return rec


def _run(argv):
    """Run the CLI in-process, capturing its exit code."""
    return gamelock.main(argv)


# ---------------------------------------------------------------------------
# _pid_alive: the primitive, in both directions
# ---------------------------------------------------------------------------


def test_a_clearly_dead_pid_is_not_alive():
    """pid 999999 is above every platform's pid ceiling, so it cannot exist."""
    assert gamelock._pid_alive(999999) is False


def test_this_process_is_alive():
    assert gamelock._pid_alive(os.getpid()) is True


@pytest.mark.parametrize("bogus", [None, 0, -1, "12345", 3.5, True])
def test_a_record_with_no_usable_pid_is_not_alive(bogus):
    """A corrupt owner.json must fail toward 'free', not 'live'.

    Failing toward live stalls every other lane for the whole lease. Failing
    toward free risks two lanes sharing the game -- but an unreadable pid cannot
    identify either lane, so waiting buys nothing. Note `True` in the list: bool
    is an int in Python, and `OpenProcess(True)` is pid 1, which exists.
    """
    assert gamelock._pid_alive(bogus) is False


def test_a_child_process_is_alive_while_it_runs():
    """A real live pid, to prove the check is not simply always False."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert gamelock._pid_alive(p.pid) is True
    finally:
        p.kill()
        p.wait()


def test_a_recycled_pid_does_not_impersonate_the_old_owner():
    """Liveness is 'the process that took the lock is still there', not 'the pid is taken'.

    Pids are recycled. A record that stores only a number keeps a lock alive forever
    if the number comes back, so the start time is stored beside it and compared.
    """
    rec = {"lane": "x", "owner": {"pid": os.getpid(), "started": 0.0}}   # wrong start
    assert gamelock._owner_alive(rec) is False
    rec["owner"]["started"] = gamelock._process_start_time(os.getpid())
    assert gamelock._owner_alive(rec) is True


# ---------------------------------------------------------------------------
# One lock for the installation, not one per worktree
# ---------------------------------------------------------------------------


def test_the_lock_is_outside_any_worktree(monkeypatch):
    """The default location must not be under the repo: that is what made it per-checkout."""
    monkeypatch.delenv("CS1CRP_GAMELOCK_DIR", raising=False)
    monkeypatch.setattr(gamelock, "ROOT", r"C:\work\cs1crp-ds-testguard")
    import importlib

    fresh = importlib.reload(gamelock)
    try:
        assert not os.path.abspath(fresh.LOCKDIR).lower().startswith(
            os.path.abspath(r"C:\work\cs1crp-ds-testguard").lower())
        assert "cs1crp" in fresh.LOCKDIR.lower()
    finally:
        importlib.reload(gamelock)


def test_the_override_is_honoured(monkeypatch):
    monkeypatch.setenv("CS1CRP_GAMELOCK_DIR", r"D:\shared\game.lock")
    import importlib

    fresh = importlib.reload(gamelock)
    try:
        assert fresh.LOCKDIR == r"D:\shared\game.lock"
    finally:
        monkeypatch.delenv("CS1CRP_GAMELOCK_DIR")
        importlib.reload(gamelock)


def test_two_worktrees_contend_for_one_lock(lockdir, monkeypatch, capsys):
    """The defect, stated as a test: two checkouts, one installation."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        monkeypatch.setenv("CS1CRP_WORKTREE", r"C:\work\checkout-a")
        assert _run(["take", "--lane", "lane-a", "--why", "a"]) == 0
        assert _read_lane() == "lane-a"

        # The other checkout: same lock directory, different lane, different tree.
        monkeypatch.setenv("CS1CRP_WORKTREE", r"C:\work\checkout-b")
        rc = _run(["take", "--lane", "lane-b", "--why", "b"])
        assert rc == 2, "a second worktree must not be able to take a live lane's lock"
        assert _read_lane() == "lane-a"
    finally:
        p.kill()
        p.wait()


def _read_lane():
    return gamelock._read().get("lane")


# ---------------------------------------------------------------------------
# The CLI consequence: the bug that cost four lanes its budget
# ---------------------------------------------------------------------------


def test_a_dead_holder_is_taken_over_without_really_force(lockdir, capsys):
    """Dead owner, modest heartbeat age: takeable. The old rule made lanes wait 45 min.

    The pid asserted here is the *owner* pid. It used to be the CLI's own process
    (`os.getpid()`), which is the bug: that process exits the moment `take` returns.
    """
    _write_holder(lockdir, "ghost-lane", 999999, age_minutes=1)
    rc = _run(["take", "--lane", "gap", "--why", "should not need --really-force"])
    assert rc == 0, "a lock held by a dead pid must be takeable without an override flag"
    rec = gamelock._read()
    assert rec["lane"] == "gap"
    assert gamelock._owner_alive(rec) is True, "the taker must record an owner that is alive"
    assert rec["owner"]["pid"] == gamelock._default_owner_pid()
    assert rec["taker"]["pid"] == os.getpid(), "the CLI's own pid is kept only as a trace"
    assert "holder pid is dead" in capsys.readouterr().out


def test_a_dead_owner_with_the_game_still_running_is_not_taken(lockdir, monkeypatch):
    """A dead owner *and* a live game is the one combination where a takeover does damage.

    The taker cannot see that session: it may be mid-import, and a second boot would
    either fail on the existing instance or restart it under the session that is
    running. The record cannot say this, so the game process is checked directly.
    """
    monkeypatch.setattr(gamelock, "_game_running", lambda: True)
    _write_holder(lockdir, "ghost-lane", 999999, age_minutes=50)
    assert _run(["take", "--lane", "gap"]) == 2
    assert _read_lane() == "ghost-lane"
    # The explicit override still exists, and it is explicit.
    assert _run(["take", "--lane", "gap", "--force"]) == 0
    assert _read_lane() == "gap"


def test_a_live_holder_still_refuses(lockdir):
    """The fix must not make the lock grab-anything: a live lane keeps its turn."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write_holder(lockdir, "real-lane", p.pid)
        rc = _run(["take", "--lane", "gap", "--why", "must be refused"])
        assert rc == 2
        assert _read_lane() == "real-lane"
    finally:
        p.kill()
        p.wait()


def test_an_expired_lease_on_a_live_owner_is_not_taken(lockdir):
    """This replaces an older test that asserted the opposite, and the reason matters.

    It used to assert that a 50-minute-old heartbeat with a *live* pid may be taken
    over (`age > STALE_SECONDS`). That rule is what makes the lock unsafe: a live
    owner may be mid-boot (95-126 s is normal here), wedged in an import, or simply
    doing offline work while holding the game -- none of which a timestamp can see.
    The lease now only reports freshness, and no flag overrules a live owner.
    """
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write_holder(lockdir, "wedged", p.pid, age_minutes=50)
        assert _run(["take", "--lane", "gap", "--why", "stale takeover"]) == 2
        assert _read_lane() == "wedged"
    finally:
        p.kill()
        p.wait()


@pytest.mark.parametrize("flag", ["--force", "--really-force"])
def test_no_flag_steals_a_live_owner(lockdir, capsys, flag):
    """`--really-force` used to take a live owner. It must not any more.

    The evidence a taker has is its own belief that the other lane is dead, and the
    cost of being wrong is restarting Cities2.exe under a lane that is mid-boot or
    mid-import. So the flag was demoted to an alias for `--force` (dead holders
    only). The deliberate override is `drop --force`, which is a separate and
    visible act against the record rather than a hidden extra on `take`.
    """
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write_holder(lockdir, "wedged", p.pid, age_minutes=50)
        assert _run(["take", "--lane", "gap", flag]) == 2
        assert _read_lane() == "wedged"
    finally:
        p.kill()
        p.wait()
    err = capsys.readouterr().err
    assert "no flag overrides it" in err


def test_really_force_still_accepts_the_flag_so_old_scripts_do_not_crash(lockdir, capsys):
    """Deprecating a flag must not turn a script's override into an argparse error."""
    _write_holder(lockdir, "ghost", 999999, age_minutes=50)
    assert _run(["take", "--lane", "gap", "--really-force"]) == 0
    assert _read_lane() == "gap"
    assert "deprecated" not in capsys.readouterr().out.lower()


def test_drop_force_is_the_deliberate_override(lockdir):
    """What replaces `--really-force` on a live owner: release it, on purpose.

    Two visible steps, each of which a human can see in a log, instead of one flag
    that silently takes a process that is still running.
    """
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write_holder(lockdir, "wedged", p.pid, age_minutes=50)
        assert _run(["take", "--lane", "gap"]) == 2
        assert gamelock._read().get("lane") == "wedged", "drop --force is a separate step"
        assert _run(["drop", "--lane", "gap", "--force"]) == 0
        assert _run(["take", "--lane", "gap"]) == 0
        assert _read_lane() == "gap"
    finally:
        p.kill()
        p.wait()


# ---------------------------------------------------------------------------
# Re-entry belongs to the owning process, not to a lane name
# ---------------------------------------------------------------------------


def test_the_same_owner_refreshes_instead_of_fighting_itself(lockdir, capsys):
    """A lane calls `take` repeatedly as it works; that must be a heartbeat, not a refusal."""
    assert _run(["take", "--lane", "same", "--why", "first"]) == 0
    first = gamelock._read()["heartbeat"]
    assert _run(["take", "--lane", "same", "--why", "second"]) == 0
    rec = gamelock._read()
    assert rec["heartbeat"] >= first
    assert rec["why"] == "second"
    assert "heartbeat refreshed" in capsys.readouterr().out


def test_the_same_lane_name_from_another_process_is_a_competitor(lockdir, monkeypatch):
    """A lane slug is not an identity: two checkouts can pick the same one.

    If a name were enough to re-enter, either of them could silently renew (or
    adopt) a lock the other one is driving the game with -- which is the per-worktree
    bug wearing a different hat.
    """
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write_holder(lockdir, "shared-slug", p.pid)
        rc = _run(["take", "--lane", "shared-slug", "--why", "different process"])
        assert rc == 2, "same lane name, different owner process -> must not be re-entry"
    finally:
        p.kill()
        p.wait()


def test_a_lane_adopts_its_own_dead_record(lockdir):
    """A one-shot CLI wrote the record and its parent exited; the same lane must recover it."""
    _write_holder(lockdir, "mine", 999999, age_minutes=1)
    assert _run(["take", "--lane", "mine"]) == 0
    rec = gamelock._read()
    assert gamelock._owner_alive(rec) is True


# ---------------------------------------------------------------------------
# Atomic contention: two takers cannot both win
# ---------------------------------------------------------------------------


def test_two_takers_racing_one_stale_record_produce_one_winner(lockdir):
    """Read-decide-write without a claim lets both readers decide they won.

    The claim file (O_EXCL) serialises the decision, and the loser re-reads and
    sees the winner's record. This test drives the race from two threads against
    one stale record and asserts that exactly one lock owner exists afterwards.
    """
    import threading

    _write_holder(lockdir, "dead-lane", 999999, age_minutes=10)
    results = {}

    def take(lane):
        results[lane] = _run(["take", "--lane", lane, "--why", "race"])

    threads = [threading.Thread(target=take, args=(name,)) for name in ("racer-1", "racer-2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    winners = [name for name, rc in results.items() if rc == 0]
    assert len(winners) == 1, results
    assert _read_lane() == winners[0], (results, gamelock._read())
    assert sorted(results.values()) == [0, 2]


def test_a_stale_claim_does_not_wedge_the_lock(lockdir):
    """A lane killed mid-claim leaves the claim file; the next lane must recover.

    Without breaking a dead claim, one crashed `take` would lock every lane out of
    the *lock* -- the exact failure mode this file exists to prevent.
    """
    import time

    lockdir.mkdir(parents=True, exist_ok=True)
    claim = lockdir / "claim"
    claim.write_text("999999 deadbeef", encoding="ascii")
    old = time.time() - (gamelock.CLAIM_STALE_SECONDS + 5)
    os.utime(claim, (old, old))

    assert _run(["take", "--lane", "next", "--why", "after a crash"]) == 0
    assert _read_lane() == "next"
    assert not claim.exists(), "the claim must be released after the take"


def test_a_fresh_claim_is_respected(lockdir, monkeypatch):
    """The claim is a real mutex: a live claimer inside the window must not be broken."""
    lockdir.mkdir(parents=True, exist_ok=True)
    claim = lockdir / "claim"
    claim.write_text("%d live" % os.getpid(), encoding="ascii")
    # The default argument already captured the production value at import.
    claim_type = gamelock._Claim
    monkeypatch.setattr(gamelock, "_Claim", lambda: claim_type(timeout=0.3))
    assert _run(["take", "--lane", "next"]) == 2
    assert claim.exists()


# ---------------------------------------------------------------------------
# Drop and cleanup
# ---------------------------------------------------------------------------


def test_drop_releases_and_leaves_nothing_behind(lockdir, capsys):
    assert _run(["take", "--lane", "mine"]) == 0
    assert _run(["drop", "--lane", "mine"]) == 0
    assert not (lockdir / "owner.json").exists()
    assert not (lockdir / "claim").exists()
    assert sorted(os.listdir(lockdir)) == [], "a dropped lock must not leave stray files"
    assert "released" in capsys.readouterr().out


def test_drop_refuses_another_lanes_lock(lockdir):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write_holder(lockdir, "theirs", p.pid)
        assert _run(["drop", "--lane", "mine"]) == 2
        assert _read_lane() == "theirs"
        assert _run(["drop", "--lane", "mine", "--force"]) == 0
        assert not (lockdir / "owner.json").exists()
    finally:
        p.kill()
        p.wait()


def test_drop_of_a_free_lock_is_not_an_error(lockdir, capsys):
    """A lane that crashes and is told to drop must not fail on retry."""
    assert _run(["drop", "--lane", "mine"]) == 0
    assert "not held" in capsys.readouterr().out


def test_stray_temp_records_are_cleaned_up(lockdir):
    """`_write_record` writes a temp file then renames; a crash between leaves it."""
    lockdir.mkdir(parents=True, exist_ok=True)
    stray = lockdir / "owner.deadbeef.tmp"
    stray.write_text("{}", encoding="utf-8")
    assert _run(["take", "--lane", "mine"]) == 0
    assert _run(["drop", "--lane", "mine"]) == 0
    assert not stray.exists()


# ---------------------------------------------------------------------------
# status: what a lane reads before deciding to wait
# ---------------------------------------------------------------------------


def test_status_reports_a_dead_holder_as_free_to_take(lockdir, capsys):
    """The wording is load-bearing: 'live' here is what told four lanes to sit idle."""
    _write_holder(lockdir, "ghost-lane", 999999)
    assert _run(["status"]) == 0
    out = capsys.readouterr().out
    assert "holder pid is gone" in out
    assert "free to take" in out


def test_status_reports_a_live_holder_as_live(lockdir, capsys):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write_holder(lockdir, "real-lane", p.pid)
        assert _run(["status"]) == 0
        out = capsys.readouterr().out
        assert "live" in out
        assert "holder pid is gone" not in out
        assert "free to take" not in out
    finally:
        p.kill()
        p.wait()


def test_status_json_is_machine_readable(lockdir, capsys):
    """`status --json` is what another tool would branch on; it must parse."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write_holder(lockdir, "real-lane", p.pid)
        assert _run(["status", "--json"]) == 0
        d = json.loads(capsys.readouterr().out)
        assert d["lane"] == "real-lane"
        assert d["held"] is True
        assert d["owner_alive"] is True
        assert d["game_running"] is False
    finally:
        p.kill()
        p.wait()


def test_status_of_a_free_lock(lockdir, capsys):
    assert _run(["status"]) == 0
    assert "free" in capsys.readouterr().out


def test_status_does_not_create_the_lock_directory(lockdir):
    """Reading must not have a side effect: `status` runs from every lane."""
    assert not lockdir.exists()
    assert _run(["status"]) == 0
    assert not lockdir.exists()


# ---------------------------------------------------------------------------
# "Mine" is transitive: a long-lived ancestor of the caller owns the record too
# ---------------------------------------------------------------------------
#
# Measured: an agent's owner process is a `node.exe` several generations above
# the one-shot CLI, with short-lived `bash -c` wrappers in between. Comparing
# only `os.getppid()` made the lane's own lock look like a stranger's, so
# `tools/testcity.py guard` refused the session its own lane had taken.


def test_the_ancestor_chain_walks_up_past_a_short_lived_wrapper():
    """The chain must contain a real grandparent, not just the direct parent."""
    chain = gamelock._ancestor_chain()
    assert chain, "no ancestors were readable; the chain reader is broken"
    assert os.getppid() == chain[0], "the chain must start at the direct parent"
    # pytest under a shell is at least two levels deep; either way it must not loop.
    assert len(chain) == len(set(chain))
    assert os.getpid() not in chain, "a process is not its own ancestor"


def test_a_grandparent_counts_as_my_owner(lockdir, monkeypatch):
    """A record naming a genuine ancestor is *mine*, so `take` refreshes it.

    Linux path only in the sense that it needs a readable ancestor chain; the
    reader is implemented for Windows too (`_parent_map_windows`).
    """
    chain = gamelock._ancestor_chain()
    if not chain:
        pytest.skip("no readable ancestor chain on this platform")
    grandparent = chain[min(1, len(chain) - 1)]
    _write_holder(lockdir, "lane", grandparent)
    assert _run(["take", "--lane", "lane", "--why", "same lane, deeper shell"]) == 0
    rec = gamelock._read()
    assert gamelock._owner_of(rec)["pid"] in (grandparent, gamelock._default_owner_pid())


def test_a_strangers_live_process_is_still_a_stranger(lockdir):
    """Transitivity must not become "any live pid is mine".

    A live process that did not spawn us is not an ancestor, so the lock stays
    held. Without this test, "is my owner" could be relaxed to `_owner_alive`
    and every test above would still pass.
    """
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert gamelock._is_ancestor(p.pid) is False
        _write_holder(lockdir, "lane", p.pid)
        assert _run(["take", "--lane", "lane"]) == 2
    finally:
        p.kill()
        p.wait()


def test_a_recycled_pid_is_not_mine_even_if_it_is_now_an_ancestor(lockdir, monkeypatch):
    """Start time still gates it: an ancestor pid whose clock does not match is refused.

    This is the case the start-time field exists for. A pid in the chain whose
    recorded start time is wrong cannot be the process that took the lock.
    """
    chain = gamelock._ancestor_chain()
    if not chain:
        pytest.skip("no readable ancestor chain on this platform")
    pid = chain[0]
    lockdir.mkdir(parents=True, exist_ok=True)
    rec = {"lane": "lane", "since": _now_iso(), "heartbeat": _now_iso(),
           "owner": {"pid": pid, "started": (gamelock._process_start_time(pid) or 0) - 999},
           "pid": pid, "version": 2}
    (lockdir / "owner.json").write_text(json.dumps(rec), encoding="utf-8")
    assert gamelock._is_my_owner(rec) is False


def test_ownership_is_false_for_a_dead_owner_even_if_the_pid_is_in_the_chain(lockdir):
    """Liveness is decided first; ancestry cannot resurrect a dead process."""
    rec = {"lane": "lane", "since": _now_iso(), "heartbeat": _now_iso(),
           "owner": {"pid": 999999, "started": None}, "pid": 999999, "version": 2}
    assert gamelock._is_my_owner(rec) is False
