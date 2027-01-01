"""The state of a feature of this device, as tests read and write it.

Machine values (session, worktree, need `to`, repo, orchestrator) live in state.local.json beside state.json
(ADR 0076); tests never parse state.json themselves (except raw-content checks marked `# raw-state-ok`).
"""
import json
import os
import pathlib
import pwd
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "bin"))
import flowy_statefile  # noqa: E402

_FALLBACK_HOME = []


def state_path(fdir):
    return pathlib.Path(fdir) / "state.json"


def _test_home(home):
    """`home`, else the HOME the test patched; never the developer's real home."""
    chosen = str(home) if home is not None else os.environ.get("HOME", "")
    real = pwd.getpwuid(os.getuid()).pw_dir
    if not chosen or os.path.realpath(chosen) == os.path.realpath(real):
        if not _FALLBACK_HOME:
            _FALLBACK_HOME.append(tempfile.mkdtemp(prefix="flowy-test-home-"))
        return _FALLBACK_HOME[0]
    return chosen


def read_shared(fdir):
    """The raw content of state.json."""
    return json.loads(state_path(fdir).read_text(encoding="utf-8"))


def read_local(fdir):
    """The raw content of state.local.json, or None when there is none."""
    try:
        return json.loads(flowy_statefile.local_path(fdir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def read_state(fdir, *, home=None):
    """The state of the feature folder `fdir`: both files merged, without the device check (what is on disk)."""
    return flowy_statefile.merge(read_shared(fdir), read_local(fdir) or {})


def write_state(fdir, data, *, home=None):
    """Write `data` as the state of the feature folder `fdir` of this device (both files, by tmp and rename)."""
    fdir = pathlib.Path(fdir)
    fdir.mkdir(parents=True, exist_ok=True)
    device = flowy_statefile.device_id(create=True, home=_test_home(home))
    shared, local = flowy_statefile.split(data, fdir=fdir, device=device)
    for path, part in ((flowy_statefile.local_path(fdir), local), (state_path(fdir), shared)):
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(part, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)


def play_coordinator(fdir, now="2027-01-01T00:00:00"):
    """A fake coordinator: apply `flowy_step.step` to each input of the inbox, write the state and the outcome file,
    delete the input. Returns the inputs taken (events), oldest first."""
    import flowy_inbox
    import flowy_step
    fdir = pathlib.Path(fdir)
    taken = []
    for path in flowy_inbox.list_inputs(fdir / "inbox"):
        event = flowy_inbox.read(path, None)
        try:
            state, commands = flowy_step.step(read_state(fdir), event, now)
        except ValueError as exc:
            body = {"ok": False, "reason": str(exc)}
        else:
            write_state(fdir, state)
            out = next((c for c in commands if c.get("type") == "outcome"), None)
            body = {"ok": True} if out is None else {"ok": out["ok"], **({"reason": out["reason"]} if out.get("reason") else {})}
        (fdir / "outcome").mkdir(exist_ok=True)
        (fdir / "outcome" / f"{event['id']}.json").write_text(json.dumps(body) + "\n", encoding="utf-8")
        flowy_inbox.delete(path)
        taken.append(event)
    return taken
