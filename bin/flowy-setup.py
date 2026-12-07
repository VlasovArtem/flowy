#!/usr/bin/env python3
"""flowy setup: `flowy init`, `flowy workspace add`, `flowy doctor` (see `flowy help`).

Interactive on a terminal; with --yes (or without a terminal) it takes the flags and the
detected defaults, so an agent can run it too. Nothing is written before the summary is
confirmed. Requires Python 3.11+, git and yq."""
import argparse, datetime, json, os, pathlib, re, shutil, subprocess, sys

HOME = pathlib.Path.home()
FL = pathlib.Path(__file__).resolve().parent.parent
WSROOT = FL / "workspaces"
sys.path.insert(0, str(FL / "bin"))
import flowy_version  # noqa: E402
SETTINGS = HOME / ".claude" / "settings.json"
TTY = sys.stdin.isatty()

DEFAULT_AGENTS = {
    "orchestrator": ("claude", "claude-opus-5-5"),
    "coordinator": ("claude", "claude-sonnet-5-5"),
    "implementer": ("claude", "claude-sonnet-5-5"),
    "fixer": ("claude", "claude-sonnet-5-5"),
    "escalation": ("claude", "claude-opus-5-5"),
    "reviewer": ("claude", "claude-sonnet-5-5"),
    "reviewer_heavy": ("claude", "claude-opus-5-5"),
    "second_reviewer": ("codex", ""),
    "judge": ("claude", "claude-haiku-5-5"),
    "spec_lint": ("claude", "claude-haiku-5-5"),
}
ROLE_NOTES = {
    "orchestrator": "the session you start /flowy-feature in",
    "escalation": "fixer after ESCALATE",
    "second_reviewer": "standard and heavy review; none to skip",
    "judge": "flowy-judge yes/no checks; jev = TypeSafe Jev (sends context to TypeSafe)",
    "spec_lint": "flowy-spec-lint: Haiku check of 0_specs.md before planning; none to skip",
}


# ---------------------------------------------------------------- helpers
def run(*cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def ask(question, default="", yes=False):
    if yes or not TTY:
        return default
    d = f" [{default}]" if default else ""
    a = input(f"{question}{d}: ").strip()
    return a or default


def confirm(question, yes=False, default=True):
    if yes or not TTY:
        return default
    a = input(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not a else a.startswith("y")


def q(s):
    """YAML scalar: quoted when needed."""
    s = str(s)
    if s == "" or re.search(r"[:#{}\[\],&*!|>'\"%@`]|^\s|\s$|^(true|false|null|yes|no|~)$", s, re.I):
        return json.dumps(s)
    return s


def expand(p):
    return pathlib.Path(os.path.expanduser(p)).resolve()


def tilde(p):
    p = str(p)
    return "~" + p[len(str(HOME)):] if p.startswith(str(HOME) + "/") else p


# ---------------------------------------------------------------- detection
def detect_github(repo):
    url = run("git", "remote", "get-url", "origin", cwd=repo)
    m = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else ""


def detect_base(repo):
    head = run("git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD", cwd=repo)
    if head:
        return head.split("/", 1)[1]
    for b in ("main", "master"):
        if run("git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{b}", cwd=repo):
            return b
    return "main"


def make_targets(d):
    mk = d / "Makefile"
    if not mk.exists():
        return set()
    return set(re.findall(r"^([A-Za-z0-9][\w.-]*):", mk.read_text(errors="replace"), re.M))


def detect_commands(d):
    """Commands for one directory, or {} when no known stack is found."""
    t = make_targets(d)
    pick = lambda *names: next((f"make {n}" for n in names if n in t), None)
    c = {}
    if (d / "go.mod").exists():
        c = {"stack": "go",
             "lint": pick("lint.local", "lint") or "golangci-lint run ./...",
             "unit": {"run": pick("test.unit", "test") or "go test ./... -race -short",
                      "pkgs": "go test {pkgs} -race -short"},
             "integration": {"run": pick("test.integration", "test.integration.full", "test.full") or "",
                             "pkgs": "go test -v {pkgs} -count=1 -p 1"},
             "build": "go build ./... && go vet ./...", "test_one": "go test {pkgs} -run {name}",
             "packages": "Go packages, e.g. ./internal/foo/...",
             "permissions": ["Bash(go build *)", "Bash(go vet *)", "Bash(go test *)", "Bash(gofmt *)"]}
        gen = []
        if "generate.openapi" in t:
            gen.append({"name": "openapi", "run": "make generate.openapi", "when": ["api/*.yaml"]})
        if "generate" in t:
            gen.append({"name": "mocks", "run": "make generate", "when": ["**/*.go"]})
        gen.append({"name": "gogen", "pkgs": "go generate {pkgs}"})
        c["generate"] = gen
    elif (d / "pubspec.yaml").exists():
        c = {"stack": "flutter", "lint": "flutter analyze", "unit": {"run": "flutter test", "pkgs": "flutter test {pkgs}"},
             "build": "flutter analyze", "test_one": "flutter test {pkgs} --plain-name {name}",
             "packages": "test files, e.g. test/features/foo_test.dart",
             "permissions": ["Bash(flutter analyze*)", "Bash(flutter test*)", "Bash(dart format*)"]}
        if "build_runner" in (d / "pubspec.yaml").read_text(errors="replace"):
            c["generate"] = [{"name": "build_runner", "run": "dart run build_runner build --delete-conflicting-outputs",
                              "when": ["lib/**/*.dart"]}]
    elif (d / "package.json").exists():
        scripts = (json.loads((d / "package.json").read_text() or "{}").get("scripts") or {})
        pm = "pnpm" if (d / "pnpm-lock.yaml").exists() else "yarn" if (d / "yarn.lock").exists() else "npm"
        r = lambda s: f"{pm} run {s}" if s in scripts else ""
        c = {"stack": "node", "lint": r("lint"), "unit": {"run": r("test"), "pkgs": f"{pm} run test -- {{pkgs}}"},
             "build": r("typecheck") or r("build"), "test_one": f"{pm} run test -- {{pkgs}} -t {{name}}",
             "packages": "test files or folders", "permissions": [f"Bash({pm} run *)", "Bash(npx tsc*)"]}
    elif (d / "pyproject.toml").exists():
        c = {"stack": "python", "lint": "ruff check .", "unit": {"run": "pytest -q", "pkgs": "pytest -q {pkgs}"},
             "build": "python -m compileall -q .", "test_one": "pytest -q {pkgs} -k {name}",
             "packages": "test paths, e.g. tests/test_foo.py", "permissions": ["Bash(pytest *)", "Bash(ruff *)"]}
    elif (d / "Cargo.toml").exists():
        c = {"stack": "rust", "lint": "cargo clippy --all-targets -- -D warnings",
             "unit": {"run": "cargo test", "pkgs": "cargo test -p {pkgs}"}, "build": "cargo check",
             "test_one": "cargo test -p {pkgs} {name}", "packages": "crate names",
             "permissions": ["Bash(cargo check*)", "Bash(cargo test*)", "Bash(cargo clippy*)"]}
    return c


def detect_all(repo):
    """Root stack, or the stacks of first-level folders (a monorepo such as api/ + app/)."""
    root = detect_commands(repo)
    if root:
        return root, []
    comps = []
    for d in sorted(p for p in repo.iterdir() if p.is_dir() and not p.name.startswith(".")):
        c = detect_commands(d)
        if c:
            comps.append((d.name, c))
    return {}, comps


def merge_components(comps):
    """One command set from several components: run each from its folder, all must pass."""
    if not comps:
        return {}
    def both(key, sub=None):
        parts = []
        for name, c in comps:
            v = c.get(key)
            v = v.get(sub) if isinstance(v, dict) and sub else v
            if v and not isinstance(v, (dict, list)):
                parts.append(f"(cd {name} && {v})")
        return " && ".join(parts)
    out = {"stack": "+".join(f"{n}:{c['stack']}" for n, c in comps),
           "lint": both("lint"), "unit": {"run": both("unit", "run")}, "build": both("build"),
           "packages": "; ".join(f"{n}/: {c.get('packages', '')}" for n, c in comps) + " (paths from the repo root)",
           "permissions": sorted({p for _, c in comps for p in c.get("permissions", [])}),
           "generate": [dict(g, name=f"{n}-{g['name']}", run=f"cd {n} && {g['run']}" if g.get("run") else None,
                             when=[f"{n}/{w}" for w in g.get("when", [])])
                        for n, c in comps for g in c.get("generate", []) if g.get("run")]}
    integ = both("integration", "run")
    if integ:
        out["integration"] = {"run": integ}
    return out


# ---------------------------------------------------------------- yaml
def yaml_cmd(key, v, ind="  "):
    if not v:
        return [f"{ind}{key}: \"\"   # TODO"]
    if isinstance(v, str):
        return [f"{ind}{key}: {q(v)}"]
    lines = [f"{ind}{key}:"]
    for k in ("run", "pkgs", "note"):
        if v.get(k):
            lines.append(f"{ind}  {k}: {q(v[k])}")
    return lines


def render_yaml(a):
    L = ["# flowy workspace config. Workflow facts only: code style stays in the repo's CLAUDE.md /",
         "# AGENTS.md, secret values in .env.* next to this file (gitignored). Schema: ~/git/flowy/docs/config.md",
         "version: 1", f"name: {q(a['name'])}", f"repo: {q(a['repo'])}", ""]
    if a.get("github"):
        L += ["github:", f"  repo: {q(a['github'])}"]
        if a.get("gh_account"):
            L.append(f"  token_cmd: {q('gh auth token -u ' + a['gh_account'])}")
        L.append("")
    L.append("trackers:" if a["trackers"] else "trackers: []   # ideas only")
    for t in a["trackers"]:
        L.append(f"  - type: {t['type']}")
        for k in ("site", "project", "repo", "match"):
            if t.get(k):
                L.append(f"    {k}: {q(t[k])}")
    L += ["", "git:", f"  base: {q(a['base'])}"]
    if a.get("integration"):
        L.append(f"  integration: {q(a['integration'])}")
    L += [f"  branch: {q(a['branch'])}", ""]
    c = a["commands"]
    L.append(f"commands:            # detected stack: {c.get('stack') or 'none - fill these in'}")
    gen = c.get("generate") or []
    if gen:
        L.append("  generate:          # in order; flowy-validate runs the steps whose `when` globs match a changed file")
        for g in gen:
            L.append(f"    - name: {q(g['name'])}")
            for k in ("run", "pkgs"):
                if g.get(k):
                    L.append(f"      {k}: {q(g[k])}")
            if g.get("when"):
                L.append("      when: [" + ", ".join(q(w) for w in g["when"]) + "]")
    else:
        L.append("  generate: []")
    L += yaml_cmd("lint", c.get("lint"))
    L += yaml_cmd("unit", c.get("unit"))
    if c.get("integration") and (c["integration"].get("run") if isinstance(c["integration"], dict) else c["integration"]):
        L += yaml_cmd("integration", c["integration"])
    L += yaml_cmd("build", c.get("build"))
    if c.get("test_one"):
        L += yaml_cmd("test_one", c["test_one"])
    L += [f"  packages: {q(c.get('packages') or 'how to name a test package or path')}", ""]
    perms = c.get("permissions") or []
    L += ["permissions:         # added to the engine's allowlists of Claude companions",
          "  implementer: [" + ", ".join(q(p) for p in perms) + "]",
          "  fixer: [" + ", ".join(q(p) for p in perms if "test" not in p or "flutter" in p) + "]", ""]
    L.append("agents:              # role -> provider (claude | codex | openai | none), model, effort")
    for role, (prov, model) in a["agents"].items():
        note = f"   # {ROLE_NOTES[role]}" if role in ROLE_NOTES else ""
        extra = ", yes: 0.7, no: 0.3" + (", fallback: claude, fallback_model: claude-haiku-5-5" if prov == "jev" else "") if role == "judge" else ""
        L.append(f"  {role}: {{provider: {prov}, model: {q(model)}{extra}}}{note}")
    L += ["", "runtime: auto          # auto (agterm companions if inside agterm, else harness subagents) | agterm | harness",
          "review:", "  default: standard", "  engine: auto         # auto (revmux if installed, else builtin) | revmux | builtin",
          "budget:", f"  default_usd: {a['budget']}", "  stop_factor: 1.5",
          "read_guard:", "  max_lines: 300       # 0 turns the hook off", "  models: [opus, sonnet]", ""]
    return "\n".join(L)


COMPLETION_MARK = "# flowy completion"


def zshrc_path():
    return pathlib.Path(os.environ.get("ZDOTDIR") or HOME) / ".zshrc"


def completion_block():
    d = FL / "completions"
    ds = "$HOME/" + str(d.relative_to(HOME)) if str(d).startswith(str(HOME) + os.sep) else str(d)
    return "\n".join([COMPLETION_MARK, f"fpath=({ds} $fpath)", "autoload -Uz _flowy",
                      "(( $+functions[compdef] )) && compdef _flowy flowy", ""])


def completion_pending():
    """The .zshrc to edit when zsh is installed and the completion is not set up yet, else None."""
    if not shutil.which("zsh") or not (FL / "completions" / "_flowy").exists():
        return None
    rc = zshrc_path()
    return None if rc.exists() and COMPLETION_MARK in rc.read_text() else rc


def install_completion(rc):
    old = rc.read_text() if rc.exists() else ""
    if old:
        bak = rc.with_name(f"{rc.name}.bak-flowy-{datetime.datetime.now():%Y%m%d%H%M%S}")
        shutil.copy2(rc, bak)
        print(f"  backup {tilde(bak)}")
    rc.write_text(old + ("" if not old or old.endswith("\n") else "\n") + "\n" + completion_block())
    print(f"  updated {tilde(rc)} (open a new shell to use it)")


# ---------------------------------------------------------------- commands
def cmd_init(o):
    print(f"flowy engine: {FL}")
    links = []
    for d in sorted((FL / "skills").iterdir()):
        if d.is_dir():
            links.append((d, HOME / ".claude/skills" / d.name))
    for d in sorted(WSROOT.glob("*/skills/*/")):
        links.append((d, HOME / ".claude/skills" / d.name))
    for f in sorted((FL / "agents").glob("*.md")):
        links.append((f, HOME / ".claude/agents" / f.name))
    todo = [(s, t) for s, t in links if not (t.is_symlink() and t.resolve() == s.resolve())]
    clash = [t for s, t in todo if t.exists() and not t.is_symlink()]

    st = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    new = json.loads(json.dumps(st))
    hooks = new.setdefault("hooks", {})
    def add_hook(event, matcher, command, timeout):
        groups = hooks.setdefault(event, [])
        if any(command.split()[-2 if command.endswith("record") else -1] in h.get("command", "")
               for g in groups for h in g.get("hooks", [])):
            return
        g = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
        if matcher:
            g = {"matcher": matcher, **g}
        groups.append(g)
    fl = "$HOME/" + str(FL.relative_to(HOME)) if str(FL).startswith(str(HOME)) else str(FL)
    add_hook("PreToolUse", "Read", f"python3 -I {fl}/bin/flowy-read-guard.py", 5)
    add_hook("UserPromptSubmit", None, f"python3 -I {fl}/bin/flowy-fresh-guard.py", 5)
    add_hook("Stop", None, f"python3 -I {fl}/bin/flowy-cost.py record", 10)
    add_hook("SessionEnd", None, f"python3 -I {fl}/bin/flowy-cost.py record", 10)
    dirs = new.setdefault("permissions", {}).setdefault("additionalDirectories", [])
    if str(FL) not in dirs:
        dirs.append(str(FL))
    changed = new != st

    print(f"- links to create: {len(todo)}" + (f" ({len(clash)} blocked by real files: " + ", ".join(map(str, clash)) + ")" if clash else ""))
    print(f"- {SETTINGS}: " + ("add the flowy hooks (read guard, fresh guard, cost) and the engine to additionalDirectories" if changed else "already set up"))
    rc = completion_pending()
    want_comp = False
    if rc:
        print(f"- {rc}: zsh completion for flowy is not set up (optional)")
    if not todo and not changed and not rc:
        print("Nothing to do.")
        return 0
    if (todo or changed) and not confirm("Apply?", o.yes):
        return 1
    if rc:
        want_comp = o.zsh_completion or confirm(f"Add zsh completion to {tilde(rc)}?", o.yes, default=False)
    for s, t in todo:
        if t.exists() and not t.is_symlink():
            continue
        t.parent.mkdir(parents=True, exist_ok=True)
        if t.is_symlink():
            t.unlink()
        t.symlink_to(s)
        print(f"  link {tilde(t)} -> {tilde(s)}")
    if changed:
        if SETTINGS.exists():
            bak = SETTINGS.with_name(f"settings.json.bak-flowy-{datetime.datetime.now():%Y%m%d%H%M%S}")
            shutil.copy2(SETTINGS, bak)
            print(f"  backup {tilde(bak)}")
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(new, indent=2) + "\n")
        print(f"  updated {tilde(SETTINGS)}")
    if want_comp:
        install_completion(rc)
    print(f"Done. Optional: add {FL / 'bin'} to PATH. Next: `flowy workspace add` in a service repo.")
    return 0


def parse_tracker(spec):
    """jira:PROJ[@site] | github[:owner/repo] | none"""
    kind, _, rest = spec.partition(":")
    if kind == "jira":
        proj, _, site = rest.partition("@")
        if not proj:
            sys.exit("flowy: --tracker jira:<PROJECT>[@site.atlassian.net]")
        return {"type": "jira", "project": proj.upper(), "site": site, "match": f"^{proj.upper()}-\\d+$"}
    if kind == "github":
        return {"type": "github", "repo": rest, "match": "^#?\\d+$"}
    if kind == "none":
        return None
    sys.exit(f"flowy: unknown tracker {spec} (jira:<PROJECT> | github[:owner/repo] | none)")


def cmd_workspace_add(o):
    top = run("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=o.repo or None)
    if not top:
        sys.exit("flowy: run this inside the service repo, or pass --repo <path>")
    repo = pathlib.Path(top).parent.resolve()
    print(f"Service repo: {repo}")
    for y in WSROOT.glob("*/flowy.yaml"):
        r = run("yq", "-r", ".repo", str(y))
        if r and expand(r) == repo:
            sys.exit(f"flowy: {repo} already has the workspace {y.parent.name} ({y})")
    a = {"repo": tilde(repo)}
    a["name"] = o.name or ask("Workspace name", repo.name, o.yes)
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", a["name"]):
        sys.exit("flowy: the name may use a-z, 0-9, '.', '_' and '-'")
    if (WSROOT / a["name"]).exists():
        sys.exit(f"flowy: {WSROOT / a['name']} exists")

    gh = detect_github(repo)
    a["github"] = o.github if o.github is not None else ask("GitHub repo (owner/name, empty if none)", gh, o.yes)
    a["gh_account"] = o.gh_account if o.gh_account is not None else (
        ask("gh account to use (empty = the active one)", "", o.yes) if a["github"] else "")

    if o.tracker:
        specs = o.tracker
    else:
        default = "github" if a["github"] else "none"
        specs = ask("Trackers, comma-separated (jira:<PROJECT>[@site] | github | none)", default, o.yes).split(",")
    a["trackers"] = [t for t in (parse_tracker(s.strip()) for s in specs if s.strip()) if t]
    for t in a["trackers"]:
        if t["type"] == "github" and not t.get("repo"):
            t["repo"] = a["github"]

    a["base"] = o.base or ask("PR base branch", detect_base(repo), o.yes)
    has_dev = bool(run("git", "rev-parse", "--verify", "--quiet", "refs/remotes/origin/develop", cwd=repo))
    a["integration"] = o.integration if o.integration is not None else ask(
        "Integration branch (empty if none)", "develop" if has_dev else "", o.yes)
    a["branch"] = o.branch or ask("Branch pattern", "feature/{ticket}/{slug}" if a["trackers"] else "feature/{slug}", o.yes)

    root, comps = detect_all(repo)
    a["commands"] = root or merge_components(comps)
    print(f"Detected stack: {a['commands'].get('stack') or 'none (edit commands in flowy.yaml)'}")

    agents = dict(DEFAULT_AGENTS)
    have_codex = bool(shutil.which("codex"))
    second = o.second_reviewer or ask("Second reviewer (codex | openai | claude | none)",
                                      "codex" if have_codex else "none", o.yes)
    if second not in ("codex", "openai", "claude", "none"):
        sys.exit("flowy: --second-reviewer codex | openai | claude | none")
    smodel = o.second_model if o.second_model is not None else ask(
        f"Model for the second reviewer ({second}; empty = provider default)",
        {"claude": "claude-opus-5-5", "openai": "gpt-5.5"}.get(second, ""), o.yes or second == "none")
    agents["second_reviewer"] = (second, smodel)
    judge = o.judge or ask("Judge for yes/no checks (claude | jev)", "claude", o.yes)
    if judge not in ("claude", "jev"):
        sys.exit("flowy: --judge claude | jev")
    if judge == "jev":
        agents["judge"] = ("jev", "jev-1.14.0")
    if o.implementer:
        prov, _, model = o.implementer.partition(":")
        agents["implementer"] = agents["fixer"] = (prov, model)
    a["agents"] = agents
    a["budget"] = o.budget or ask("Default budget per feature, USD", "15", o.yes)

    text = render_yaml(a)
    d = WSROOT / a["name"]
    print(f"\n--- {d / 'flowy.yaml'} ---\n{text}")
    if o.print_only:
        return 0
    if not confirm("Create this workspace?", o.yes):
        return 1
    for sub in ("features", "templates", "scripts", "sessions"):
        (d / sub).mkdir(parents=True, exist_ok=True)
        (d / sub / ".gitkeep").touch()
    (d / "flowy.yaml").write_text(text)
    (d / ".gitignore").write_text((FL / "examples/workspace.gitignore").read_text())
    (d / "README.md").write_text(f"# flowy workspace: {a['name']}\n\nFeature folders, templates and scripts for `{a['repo']}`. "
                                 "Config: `flowy.yaml`. The workflow is the flowy engine; see its README.\n")
    run("git", "init", "-q", cwd=d)
    run("git", "add", "-A", cwd=d)
    run("git", "commit", "-q", "-m", f"workspace {a['name']}", cwd=d)
    print(f"Created {d}. Check the TODO lines in flowy.yaml, then run `flowy doctor` and /flowy-feature in {repo.name}.")
    return 0


def cmd_doctor(o):
    ok = True
    def check(name, good, hint=""):
        nonlocal ok
        ok &= bool(good)
        print(f"{'ok  ' if good else 'FAIL'} {name}" + ("" if good else f"  - {hint}"))
    check("python >= 3.11", sys.version_info >= (3, 11), "install a newer python3")
    for b, hint in (("git", ""), ("yq", "brew install yq (mikefarah)"), ("jq", "brew install jq"),
                    ("gh", "brew install gh; gh auth login"), ("claude", "install Claude Code")):
        check(b, shutil.which(b), hint)
    has_agterm = bool(shutil.which("agtermctl")) and os.environ.get("AGTERM_ENABLED") == "1"
    forced = (os.environ.get("FLOWY_RUNTIME") or "").lower()
    if forced == "agterm":
        check("agtermctl on PATH", shutil.which("agtermctl"), "agterm: Help > Install Command Line Tool")
        check("inside agterm (AGTERM_ENABLED=1)", os.environ.get("AGTERM_ENABLED") == "1", "run flowy sessions in agterm")
    else:
        print(f"note runtime: {'agterm companions' if has_agterm and forced != 'harness' else 'harness subagents (agterm not installed or not inside agterm); see docs/harness-mode.md'}")
    dirs = [os.environ.get("FLOWY_ANNOTATE")] if os.environ.get("FLOWY_ANNOTATE") else []
    dirs += [HOME / ".claude/skills/annotate-document", HOME / ".claude/skills/webrev"]
    ad = next((pathlib.Path(d) for d in dirs if (pathlib.Path(d) / "scripts/webrev.py").is_file()), None)
    if ad:
        print(f"note plan review: annotate-document ({tilde(ad)}){'' if has_agterm else ', used only inside agterm'}")
    else:
        print("note plan review: AskUserQuestion (install the agterm cookbook recipe annotate-document in"
              " ~/.claude/skills/annotate-document to annotate plans in a page)")
    st = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    cmds = json.dumps(st.get("hooks", {}))
    check("cost hook", "flowy-cost.py record" in cmds, "flowy init")
    check("read-guard hook", "flowy-read-guard.py" in cmds, "flowy init")
    check("fresh-guard hook", "flowy-fresh-guard.py" in cmds, "flowy init")
    check("skills linked", (HOME / ".claude/skills/flowy-feature").exists(), "flowy init")
    wss = sorted(WSROOT.glob("*/flowy.yaml"))
    check("at least one workspace", wss, "flowy workspace add (in a service repo)")
    for y in wss:
        cfg = json.loads(run("yq", "-o=json", ".", str(y)) or "{}")
        n = y.parent.name
        check(f"[{n}] repo {cfg.get('repo')}", cfg.get("repo") and expand(cfg["repo"]).is_dir(), "fix repo: in flowy.yaml")
        provs = {(v or {}).get("provider") for v in (cfg.get("agents") or {}).values()}
        if "codex" in provs:
            check(f"[{n}] codex CLI", shutil.which("codex"), "install Codex CLI, or change the provider")
        if "jev" in provs:
            check(f"[{n}] TYPESAFE_API_KEY", os.environ.get("TYPESAFE_API_KEY"), "export TYPESAFE_API_KEY (console.typesafe.ai/keys), or use judge provider claude")
        if "openai" in provs:
            check(f"[{n}] OPENAI_API_KEY", os.environ.get("OPENAI_API_KEY"), "export OPENAI_API_KEY, or change the provider")
        rt = str(cfg.get("runtime") or "auto").lower()
        if rt == "agterm" and not forced:
            check(f"[{n}] runtime agterm: agtermctl + inside agterm", has_agterm, "run in agterm, or set runtime: auto|harness")
        elif rt == "harness" and provs & {"codex", "openai"}:
            print(f"note [{n}] runtime harness: codex/openai roles run as Claude subagents (sessions need agterm)")
        rev_engine = ((cfg.get("review") or {}).get("engine") or "auto").lower()
        has_revmux = bool(shutil.which("revmux"))
        if rev_engine == "revmux":
            check(f"[{n}] revmux CLI", has_revmux, "install revmux, or set review.engine: auto|builtin")
        elif rev_engine == "auto":
            print(f"note [{n}] review engine: {'revmux (installed)' if has_revmux else 'builtin (revmux not on PATH)'}")
        for t in cfg.get("trackers") or []:
            if t.get("type") == "jira":
                print(f"note [{n}] jira {t.get('project')}: needs the Atlassian MCP server in Claude Code (/mcp)")
        todo = "TODO" in y.read_text()
        check(f"[{n}] no TODO left in flowy.yaml", not todo, f"edit {y}")
    root = flowy_version.ROOT()
    check("version", flowy_version.read_version_ok(root), "restore VERSION (MAJOR.MINOR.PATCH)")
    check("changelog", flowy_version.read_changelog_ok(root), "restore CHANGELOG.md")
    for line in flowy_version.doctor_notes(ok, root, flowy_version.state_path()):
        print(line)
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(prog="flowy")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("init"); p.add_argument("--yes", action="store_true")
    p.add_argument("--zsh-completion", action="store_true", help="add zsh completion to .zshrc without asking")
    w = sp.add_parser("workspace-add")
    w.add_argument("--yes", action="store_true"); w.add_argument("--repo"); w.add_argument("--name")
    w.add_argument("--github"); w.add_argument("--gh-account")
    w.add_argument("--tracker", action="append", help="jira:<PROJECT>[@site] | github[:owner/repo] | none (repeatable)")
    w.add_argument("--base"); w.add_argument("--integration"); w.add_argument("--branch")
    w.add_argument("--second-reviewer"); w.add_argument("--second-model")
    w.add_argument("--implementer", help="provider:model for implementer and fixer, e.g. codex:gpt-5.5")
    w.add_argument("--budget")
    w.add_argument("--judge", help="claude | jev (TypeSafe Jev; needs TYPESAFE_API_KEY)")
    w.add_argument("--print", dest="print_only", action="store_true", help="show the config, write nothing")
    sp.add_parser("doctor")
    o = ap.parse_args()
    sys.exit({"init": cmd_init, "workspace-add": cmd_workspace_add, "doctor": cmd_doctor}[o.cmd](o))


if __name__ == "__main__":
    main()
