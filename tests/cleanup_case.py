"""Fixture for the cleanup tests: a real git repo with a bare origin, a flowy workspace and a fake gh."""
import contextlib
import gc
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from unittest import mock

from tests.helpers import BIN, clone_fixture, write_exec
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_cleanup  # noqa: E402

SCRIPT = str(BIN / "flowy-state")
REPO = "o/r"
ORIGIN_URL = f"https://github.com/{REPO}.git"
AGENT_VARS = ("CLAUDECODE", "CODEX_SANDBOX", "CODEX_THREAD_ID", "FLOWY_AGENT_SESSION")
ALL_ON = {"delete_worktree": True, "delete_local_branch": True, "delete_remote_branch": True}

# data-driven from gh.json: {"default_branch": b, "prs": {n: {...}}, "open": [{number, headRefName, baseRefName}],
# "protected": [b], "reject": [b] (updateRefs of these is refused), "hang": "<substring>" (waits for the file `release`), "fail": {"<substring of the joined args>": stderr, "$TOKEN" is replaced by GH_TOKEN}}
FAKE_GH = """#!@PY@ -IS
import json, os, sys, time
d = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "gh.log"), "a") as f:
    f.write(json.dumps(args) + "\\n")
if os.environ.get("GH_HOST", "github.com") != "github.com":
    print("gh: Not Found (HTTP 404)", file=sys.stderr)
    sys.exit(1)
cfg = json.load(open(os.path.join(d, "gh.json")))
joined = " ".join(args)
if cfg.get("hang") and cfg["hang"] in joined:
    open(os.path.join(d, "hanging"), "w").close()
    deadline = time.time() + 30
    while not os.path.exists(os.path.join(d, "release")) and time.time() < deadline:
        time.sleep(0.02)
for key, message in cfg.get("fail", {}).items():
    if joined.endswith(key[:-1]) if key.endswith("$") else key in joined:
        print(message.replace("$TOKEN", os.environ.get("GH_TOKEN", "")), file=sys.stderr)
        sys.exit(1)

def opt(name):
    for i, a in enumerate(args):
        if a == name:
            return args[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None

if args[:2] == ["pr", "view"]:
    pr = cfg.get("prs", {}).get(args[2].rstrip("/").rsplit("/", 1)[-1])
    if pr is None:
        print("GraphQL: Could not resolve to a PullRequest", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(pr))
elif args[:2] == ["pr", "list"]:
    head, base = opt("--head") or opt("-H"), opt("--base") or opt("-B")
    print(json.dumps([p for p in cfg.get("open", [])
                      if (head is None or p["headRefName"] == head) and (base is None or p["baseRefName"] == base)]))
elif args[:2] == ["api", "graphql"]:
    import subprocess
    body = sys.stdin.read()
    with open(os.path.join(d, "graphql.log"), "a") as f:
        f.write(json.dumps(body) + "\\n")
    update = json.loads(body)["variables"]["input"]
    ok = update["repositoryId"] == "R_node"
    for ref in update["refUpdates"]:
        branch = ref["name"].removeprefix("refs/heads/")
        ok = ok and branch not in cfg.get("reject", []) and ref["afterOid"] == "0" * 40 and subprocess.run(
            ["git", "-C", cfg["origin"], "update-ref", "-d", ref["name"], ref["beforeOid"]],
            capture_output=True).returncode == 0
    if not ok:
        print("gh: Ref update refused (updateRefs)", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"data": {"updateRefs": {"clientMutationId": None}}}))
elif args[0] == "api":
    path = next(a for a in args[1:] if a.startswith("repos/"))
    if path == "repos/o/r" and opt("--jq") == ".node_id":
        print("R_node")
    elif path == "repos/o/r":
        print(json.dumps({"default_branch": cfg["default_branch"]}))
    elif path.startswith("repos/o/r/branches/"):
        import subprocess, urllib.parse
        name = urllib.parse.unquote(path[len("repos/o/r/branches/"):])
        r = subprocess.run(["git", "-C", cfg["origin"], "rev-parse", "--verify", "-q", "--end-of-options",
                            "refs/heads/" + name], capture_output=True, text=True)
        if r.returncode != 0:
            print("gh: Branch not found (HTTP 404)", file=sys.stderr)
            sys.exit(1)
        print(json.dumps({"name": name, "protected": name in cfg.get("protected", []),
                          "commit": {"sha": r.stdout.strip()}}))
    else:
        sys.exit(1)
else:
    sys.exit(1)
""".replace("@PY@ -IS", f"{sys.executable} -IS" if not any(c.isspace() for c in sys.executable) else "/usr/bin/env python3")

_gh_code = None


def _fake_gh_code():
    global _gh_code
    if _gh_code is None:
        _gh_code = compile(FAKE_GH, "fake-gh", "exec")
    return _gh_code


# `flowy ws <key>` answered from ws.json; a missing key fails like bin/flowy does
FAKE_FLOWY = """#!/usr/bin/env python3
import json, os, sys
d, name = os.environ["FAKE_DIR"], os.environ.get("FLOWY_WS", "")
val = json.load(open(os.path.join(d, "ws.json"))).get(sys.argv[-1])
if not val:
    print(f"flowy: {sys.argv[-1]} not set in {name}/flowy.yaml", file=sys.stderr)
    sys.exit(2)
print(val)
"""


class CleanupCase(unittest.TestCase):
    """`self.base` is git.base and the repo default branch; the main checkout stays on it."""

    base = "main"

    @classmethod
    def setUpClass(cls):
        """The fake tools, both repos and the workspace folder, built once per class (ADR 0025)."""
        super().setUpClass()
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls._template = pathlib.Path(tmp.name).resolve()
        builder = cls()
        builder._paths(cls._template)
        builder._build()

    def setUp(self):
        self.fresh()

    def fresh(self):
        """This test's own copy of the template."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name).resolve() / "root"
        clone_fixture(self._template, root)
        self._paths(root)
        alternates = self.origin / "objects" / "info" / "alternates"  # `branch` stores its commit once, in the repo
        alternates.parent.mkdir(parents=True, exist_ok=True)
        alternates.write_text(str(self.repo / ".git" / "objects") + "\n")
        self.configure()
        self.xdg = root / "xdg"  # a developer's real global settings never reach the tests
        self.home = root / "home"  # one device for the fixture and the engine
        self.home.mkdir(exist_ok=True)
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.xdg), "HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.env["XDG_CONFIG_HOME"] = str(self.xdg)
        self.env["HOME"] = str(self.home)
        self.tasks = {}
        self.feature_pr = None  # the number of the feature PR, as `pr` in state.json
        self.gh_cfg = {"default_branch": self.base, "origin": str(self.origin), "prs": {}, "open": [],
                       "protected": [], "fail": {}}
        self.ws_values = {"github.repo": REPO}
        self.save()

    def _paths(self, root):
        self.tmp = root
        self.fake = root / "fake"
        self.origin = root / "origin.git"
        self.repo = root / "repo"
        self.ws = root / "workspaces" / "ws"
        self.fdir = self.ws / "features" / "F"
        self.env = {k: v for k, v in os.environ.items()
                    if k not in AGENT_VARS and k != "XDG_CONFIG_HOME"
                    and not k.startswith(("GIT_", "AGTERM", "FLOWY_", "GH_", "GITHUB_"))}
        self.env.update(PATH=f"{self.fake}{os.pathsep}{os.environ['PATH']}", FAKE_DIR=str(self.fake),
                        HOME=str(root / "home"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@example.com",
                        # no background maintenance: it holds objects/maintenance.lock while the template is cloned
                        GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="maintenance.auto", GIT_CONFIG_VALUE_0="false",
                        GIT_CONFIG_KEY_1="gc.auto", GIT_CONFIG_VALUE_1="0")

    def _build(self):
        (self.tmp / "home").mkdir()
        self.fake.mkdir()
        for name, text in (("gh", FAKE_GH), ("flowy", FAKE_FLOWY)):
            write_exec(self.fake / name, text)
        self.git("init", "-q", "--bare", "-b", self.base, str(self.origin), cwd=self.tmp)
        self.git("init", "-q", "-b", self.base, str(self.repo), cwd=self.tmp)
        self.git("remote", "add", "origin", ORIGIN_URL)
        self.git("config", f"url.{self.origin}.insteadOf", ORIGIN_URL)
        self.commit("init")
        self.push(self.base)
        self.git("branch", "epic/F", self.base)
        self.push("epic/F")
        self.fdir.mkdir(parents=True)

    # git

    def git(self, *args, cwd=None):
        r = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {r.stderr}")
        return r.stdout.strip()

    def commit(self, name):
        (self.repo / name.replace("/", "_")).write_text(name + "\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)
        return self.git("rev-parse", "HEAD")

    def push(self, branch):
        self.git("push", "-q", "-f", "origin", f"refs/heads/{branch}:refs/heads/{branch}")

    def branch(self, name, start="epic/F", push=True):
        """A branch with one commit of its own (one file, as `commit` writes it); returns its tip.
        One `git fast-import` makes it without touching the checkout, which stays on the base branch."""
        message = f"work on {name} {len(self.tasks)}"
        data = (f"commit refs/heads/{name}\nmark :1\ncommitter t <t@example.com> {int(time.time())} +0000\n"
                f"data {len(message.encode())}\n{message}\nfrom refs/heads/{start}^0\n"
                f"M 100644 inline {message.replace('/', '_')}\ndata {len(message.encode()) + 1}\n{message}\n\n"
                + (f"reset refs/remotes/origin/{name}\nfrom :1\n" if push else "") + "get-mark :1\n")
        r = subprocess.run(["git", "fast-import", "--quiet", "--cat-blob-fd=1"], cwd=self.repo, env=self.env,
                           input=data, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"git fast-import for {name}: {r.stderr}")
        sha = r.stdout.strip()
        if push:  # what `push` does, in one call: the origin reads its objects from the repo (see `fresh`)
            self.git("update-ref", f"refs/heads/{name}", sha, cwd=self.origin)
        return sha

    def merge(self, head, into):
        """`git merge --no-ff head` on `into`, pushed; returns the merge commit."""
        self.git("switch", "-q", into)
        self.git("merge", "-q", "--no-ff", "-m", f"merge {head}", head)
        sha = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", self.base)
        self.push(into)
        return sha

    def refs(self):
        return (self.git("for-each-ref"), self.git("for-each-ref", cwd=self.origin),
                self.git("worktree", "list", "--porcelain"))

    # workspace, state and GitHub data

    def configure(self, cleanup=None, git=None):
        cfg = {"engine": "model", "git": git or {"base": self.base}, "github": {"repo": REPO}, "repo": str(self.repo)}
        if cleanup is not None:
            cfg["cleanup"] = cleanup
        (self.ws / "flowy.yaml").write_text(json.dumps(cfg))  # JSON is YAML

    def global_file(self):
        return self.xdg / "flowy" / "config.yaml"

    def write_global(self, text):
        """The global settings file; `text` is YAML (JSON works)."""
        path = self.global_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def pr(self, n, head, sha, base="epic/F", **extra):
        self.gh_cfg["prs"][str(n)] = {
            "state": "MERGED", "headRefName": head, "headRefOid": sha, "baseRefName": base,
            "mergeCommit": {"oid": sha}, "isCrossRepository": False,
            "url": f"https://github.com/{REPO}/pull/{n}", **extra}

    def task(self, n, branch, stage="merged", pr=None, **fields):
        self.tasks[str(n)] = {"stage": stage, "branch": branch, **({"pr": str(pr)} if pr else {}), **fields}

    def merged_task(self, n, branch=None, stage="merged", pr_extra=None, **fields):
        """A task whose branch tip is the head of its merged PR into epic/F."""
        branch = branch or f"feature/F/{n}"
        sha = self.branch(branch)
        self.pr(10 + n, branch, sha, **(pr_extra or {}))
        self.task(n, branch, stage=stage, pr=10 + n, **fields)
        return sha

    def state(self):
        return {"feature": "F", "stage": "in-progress", "repo": str(self.repo), "github_repo": REPO,
                "branch": "epic/F", "tasks": self.tasks,
                **({"pr": str(self.feature_pr)} if self.feature_pr else {})}

    def save(self):
        (self.fake / "gh.json").write_text(json.dumps(self.gh_cfg))
        (self.fake / "ws.json").write_text(json.dumps(self.ws_values))
        write_state(self.fdir, self.state())

    def worktree_path(self, n):
        """The expected path of task `n`'s worktree."""
        return self.ws.parent / ".worktrees" / f"ws-F-{n}"

    def worktree(self, n, path=None):
        """A worktree on the branch of task `n`, recorded in the task."""
        path = path or self.worktree_path(n)
        self.git("worktree", "add", "-q", str(path), self.tasks[str(n)]["branch"])
        self.tasks[str(n)]["worktree"] = str(path)
        return path

    def ignore(self, *patterns):
        info = self.repo / ".git" / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").unlink(missing_ok=True)  # a cloned fixture may share or protect the file (CI: EACCES)
        (info / "exclude").write_text("".join(p + "\n" for p in patterns))

    # running

    def deps(self):
        def gh(argv, body=None):
            if not json.loads((self.fake / "gh.json").read_text()).get("hang"):
                return self.fake_gh_inproc(argv, body)  # the fake's own code, without starting an interpreter
            r = subprocess.run([str(self.fake / "gh"), *argv], input=body, env=self.env, capture_output=True,
                               text=True, timeout=30)
            return r.returncode == 0, r.stdout, r.stderr.strip()

        def git(argv):
            r = subprocess.run(["git", *argv], cwd=self.repo, env=self.env, capture_output=True, text=True,
                               timeout=30)
            return r.returncode, r.stdout, r.stderr

        def update_state(fn):
            path = self.fdir / "state.json"
            st = read_state(self.fdir)
            fn(st)
            write_state(self.fdir, st)

        return flowy_cleanup.Deps(gh, git, None, update_state)

    def fake_gh_inproc(self, argv, body=None):
        """FAKE_GH run in this process with its own argv, environment and streams, as `deps` gh answers; same
        (ok, stdout, stderr) as the process. Nothing of it outlives the call. A `hang` config stays a process."""
        out, err, code = io.StringIO(), io.StringIO(), 0
        with mock.patch.object(sys, "argv", [str(self.fake / "gh"), *argv]), \
                mock.patch.object(sys, "stdin", io.StringIO(body or "")), \
                mock.patch.dict(os.environ, self.env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", ResourceWarning)  # the fake leaves its files to the exit of its process
                namespace = {"__name__": "__main__"}
                try:
                    exec(_fake_gh_code(), namespace)
                except SystemExit as e:
                    code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
                namespace.clear()
                gc.collect()
        return code == 0, out.getvalue(), err.getvalue().strip()

    def settings(self, **cleanup):
        self.configure(cleanup=cleanup or dict(ALL_ON))
        return flowy_cleanup.load_settings(self.fdir)

    def plan(self, settings=None, deps=None):
        settings = settings or self.settings()
        self.save()
        return flowy_cleanup.plan(self.fdir, self.state(), settings, deps or self.deps())

    def items(self, plan, task):
        """{kind: item} of one task; both branch kinds must be there."""
        found = {i.kind: i for i in plan.items if i.task == str(task)}
        self.assertEqual({"local_branch", "remote_branch"}, set(found), f"task {task}: {plan.items}")
        return found

    def assert_actions(self, plan, task, action, reason=None):
        for item in self.items(plan, task).values():
            self.assertEqual(action, item.action, f"task {task}: {item}")
            if action == "blocked":
                self.assertTrue(item.reason, item)
            if reason:
                self.assertIn(reason, item.reason)

    def feature(self, name, pr, stage="released", task_stage="released", pr_state="MERGED"):
        """Another feature of the workspace: one task whose branch is the head of PR `pr` into epic/<name>.

        Returns its folder. Call `save` first: it writes gh.json from `gh_cfg`."""
        epic, branch = f"epic/{name}", f"feature/{name}/1"
        self.git("branch", epic, self.base)
        self.push(epic)
        sha = self.branch(branch, start=epic)
        self.pr(pr, branch, sha, base=epic, state=pr_state)
        (self.fake / "gh.json").write_text(json.dumps(self.gh_cfg))
        fdir = self.ws / "features" / name
        fdir.mkdir(parents=True)
        write_state(fdir, {
            "feature": name, "stage": stage, "repo": str(self.repo), "github_repo": REPO, "branch": epic,
            "tasks": {"1": {"stage": task_stage, "branch": branch, "pr": str(pr)}}})
        return fdir

    def read_state(self, fdir=None):
        return read_state((fdir or self.fdir))

    def cli(self, *args, fdir=None, save=True):
        """`flowy-state <fdir> cleanup`; `save=False` keeps what an earlier run wrote to state.json."""
        if save:
            self.save()
        return subprocess.run([SCRIPT, str(fdir or self.fdir), "cleanup", *args], cwd=self.tmp, env=self.env,
                              capture_output=True, text=True, timeout=60)
