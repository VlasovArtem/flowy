#!/usr/bin/env python3
"""Check results recorded per tree, and the required steps without a full pass on the current code.

  flowy_evidence.py start --task-dir D --step S --scope full|narrowed --command C [--package P]...
      drop the step's old result, record the tree the check starts on, print the run id
  flowy_evidence.py finish --task-dir D --step S --scope full|narrowed --run ID --exit N
      add the tree after the run and the exit code, when the record is still that run's

flowy-run calls both, from the repo; a result is <task-dir>/validate/results/<step>[.narrowed].json.
"""
import argparse, datetime, functools, json, os, pathlib, re, shutil, subprocess, sys, tempfile, uuid

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import flowy_scope  # noqa: E402
import flowy_paths  # noqa: E402

CHECKS = ("lint", "build", "unit", "integration")


class EvidenceError(Exception):
    pass


def git(cwd, *args, env=None):
    r = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, stdin=subprocess.DEVNULL)
    if r.returncode:
        raise EvidenceError(f"git {args[0]} failed: {os.fsdecode(r.stderr or r.stdout)}")
    return os.fsdecode(r.stdout)


def tree_id(repo_dir, paths) -> str:
    """The tree a commit of the working tree would have: tracked changes plus the untracked files in `paths`.

    paths maps a Files row to its kind. It works on a copy of the index, so the repo's own is not touched.
    """
    top = pathlib.Path(git(repo_dir, "rev-parse", "--show-toplevel").removesuffix("\n"))
    index = top / git(top, "rev-parse", "--git-path", "index").removesuffix("\n")
    with tempfile.TemporaryDirectory() as tmp:
        copy = pathlib.Path(tmp) / "index"
        if index.exists():
            shutil.copy2(index, copy)  # keeps the mtime git needs to notice a racy same-size edit
        env = {**os.environ, "GIT_INDEX_FILE": str(copy)}

        def names(*args):
            return set(git(top, *args, env=env).split("\0")) - {""}

        staged_gone = names("diff", "--cached", "--name-only", "--no-renames", "--diff-filter=D", "-z")
        git(top, "add", "-u", env=env)
        untracked = names("ls-files", "--others", "--exclude-standard", "-z")
        add = [p for p, kind in paths.items()
               if p in untracked and os.path.lexists(top / p) and not (p in staged_gone and "delete" in kind)]
        if add:
            git(top, "--literal-pathspecs", "add", "--", *add, env=env)
        return git(top, "write-tree", env=env).strip()


def scope_paths(task_dir):
    """Files rows of the task plan; its errors are reported by `flowy-task-step commit`."""
    try:
        text = (pathlib.Path(task_dir) / "0_plan.md").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return {}
    return flowy_scope.parse_scope(text)[0]


def task_id(task_dir):
    task_dir = pathlib.Path(task_dir).resolve()
    return f"{task_dir.parent.parent.name}/{task_dir.name}"  # feature name: workspace-name-ok


def result_path(task_dir, step, scope):
    suffix = ".narrowed" if scope == "narrowed" else ""
    return pathlib.Path(task_dir) / "validate" / "results" / f"{step}{suffix}.json"


def write_result(task_dir, record):
    path = result_path(task_dir, record["step"], record["scope"])
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def start(task_dir, step, scope, command, packages):
    result_path(task_dir, step, scope).unlink(missing_ok=True)  # first: a run that dies leaves no old pass
    run = uuid.uuid4().hex
    write_result(task_dir, {"task": task_id(task_dir), "step": step, "scope": scope,
                            "command": flowy_paths.to_portable(command, flowy_paths.task_roots(task_dir)),
                            "packages": packages, "tree_before": tree_id(os.getcwd(), scope_paths(task_dir)),
                            "time": now(), "run": run})
    return run


def finish(task_dir, step, scope, run, code):
    try:
        record = json.loads(result_path(task_dir, step, scope).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    if record.get("run") != run:  # a later run of this step owns the record
        return
    record.update(tree_after=tree_id(os.getcwd(), scope_paths(task_dir)), exit=code)
    write_result(task_dir, record)


def load_commands(flowy_yaml):
    """`.commands` of a flowy.yaml; {} without the file or the key."""
    path = pathlib.Path(flowy_yaml)
    if not path.exists():
        return {}
    r = subprocess.run(["yq", "-o=json", ".commands", str(path)], capture_output=True, text=True)
    if r.returncode:
        raise EvidenceError(f"cannot read commands of {path}: {r.stderr}")
    commands = json.loads(r.stdout or "null")
    if commands is None:
        return {}
    if not isinstance(commands, dict):
        raise EvidenceError(f"commands of {path} is not a map")
    return commands


def entry(commands, step):
    """The {run, pkgs, when} of a step, as flowy-run looks it up; {} when the step is not configured."""
    e = commands.get(step) if step != "generate" else None
    if e is None:
        e = next((g for g in commands.get("generate") or [] if g.get("name") == step), None)
    if isinstance(e, str):
        e = {"run": e}
    return e if e and (e.get("run") or e.get("pkgs")) else {}


def glob_regex(pattern):
    """`*` crosses `/`; `**/` matches zero or more folders."""
    parts = re.split(r"(\*\*/|\*+|\?)", pattern)
    wild = {"**/": "(?:.*/)?", "?": "."}
    return "".join(wild.get(p, ".*") if i % 2 else re.escape(p) for i, p in enumerate(parts))


def matches(when, changed):
    patterns = [when] if isinstance(when, str) else when
    return any(re.fullmatch(glob_regex(str(p)), f, re.S) for p in patterns for f in changed)


def required_steps(commands, changed):
    steps = []
    for g in commands.get("generate") or []:
        e = entry(commands, g.get("name"))
        if not e:
            continue
        when = e.get("when")
        if matches(when, changed) if when else e.get("run"):
            steps.append(g["name"])
    return steps + [s for s in CHECKS if entry(commands, s)]


def step_reason(task_dir, tree, working_tree, step, command):
    """Why the step has no full pass on `tree`, or None. working_tree() gives the current working tree."""
    path = result_path(task_dir, step, "full")
    if not path.exists():
        return "narrowed run only" if result_path(task_dir, step, "narrowed").exists() else "no result"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        recorded = record.get("command")
    except (OSError, ValueError, AttributeError):
        return "unreadable result"
    if record.get("task") != task_id(task_dir):
        return "other task"
    if not flowy_paths.same_command(str(recorded), str(command), flowy_paths.task_roots(task_dir)):
        return "command changed"
    if "exit" not in record or "tree_after" not in record:
        return "not finished"
    if record["exit"] != 0:
        return f"failed (exit {record['exit']})"
    after = record["tree_after"]
    if record.get("tree_before") != after:
        return "changed during the run"
    if after != tree:
        working = working_tree()
        if working != tree and after == working:
            return "not committed: run flowy-task-step commit"
        return f"other code ({str(after)[:7]}, now {tree[:7]})"
    return None


def evaluate(task_dir, repo_dir, tree, base, commands) -> list:
    """[(step, reason)] for each required step without a full pass on `tree`."""
    missing, changed = [], []
    working_tree = functools.cache(lambda: tree_id(repo_dir, scope_paths(task_dir)))  # once, and only if needed
    if commands.get("generate"):
        try:
            merge_base = git(repo_dir, "merge-base", f"origin/{base}", "HEAD").strip()
        except EvidenceError:
            missing.append(("generate", f"no merge base with origin/{base}"))
            commands = {k: v for k, v in commands.items() if k != "generate"}
        else:
            diff = git(repo_dir, "diff", "-z", "--no-renames", "--name-only", merge_base, tree)
            changed = [f for f in diff.split("\0") if f]
    for step in required_steps(commands, changed):
        e = entry(commands, step)
        if step in CHECKS and not e.get("run"):
            reason = "no run command (add run in flowy.yaml)"
        else:
            reason = step_reason(task_dir, tree, working_tree, step, e.get("run") or e.get("pkgs"))
        if reason:
            missing.append((step, reason))
    return missing


def main():
    ap = argparse.ArgumentParser(prog="flowy_evidence.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("start", "finish"):
        p = sub.add_parser(name)
        p.add_argument("--task-dir", required=True)
        p.add_argument("--step", required=True)
        p.add_argument("--scope", required=True, choices=("full", "narrowed"))
        if name == "start":
            p.add_argument("--command", required=True)
            p.add_argument("--package", action="append", default=[])
        else:
            p.add_argument("--run", required=True)
            p.add_argument("--exit", type=int, required=True)
    a = ap.parse_args()
    task_dir = pathlib.Path(a.task_dir).resolve()
    try:
        if a.cmd == "start":
            print(start(task_dir, a.step, a.scope, a.command, a.package))
        else:
            finish(task_dir, a.step, a.scope, a.run, a.exit)
    except Exception as e:  # flowy-run shows the one line
        print(" ".join(str(e).split()) or type(e).__name__, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
