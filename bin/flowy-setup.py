#!/usr/bin/env python3
"""flowy setup: `flowy init`, `flowy workspace add`, `flowy doctor` (see `flowy help`).

Interactive on a terminal; with --yes (or without a terminal) it takes the flags and the
detected defaults, so an agent can run it too. Nothing is written before the summary is
confirmed. Requires Python 3.11+, git and yq."""
import argparse, datetime, json, os, pathlib, re, shlex, shutil, subprocess, sys, tempfile

HOME = pathlib.Path.home()
FL = pathlib.Path(__file__).resolve().parent.parent
WSROOT = FL / "workspaces"
sys.path.insert(0, str(FL / "bin"))
import flowy_version  # noqa: E402
import flowy_accounts  # noqa: E402
import flowy_agterm  # noqa: E402
import flowy_agents  # noqa: E402
import flowy_config  # noqa: E402
import flowy_links  # noqa: E402
import flowy_models  # noqa: E402
import flowy_picker  # noqa: E402
import flowy_skills  # noqa: E402
import flowy_trust  # noqa: E402
import flowy_wscmds  # noqa: E402
import flowy_design  # noqa: E402
import flowy_review_gap  # noqa: E402
from flowy_launch import script_argv  # noqa: E402
SETTINGS = HOME / ".claude" / "settings.json"
TTY = sys.stdin.isatty()

DEFAULT_AGENTS = flowy_agents.DEFAULT_AGENTS
ROLE_NOTES = flowy_agents.ROLE_NOTES
ROLE_PROVIDERS = flowy_agents.ROLE_PROVIDERS
ROLE_FIELDS = flowy_agents.ROLE_FIELDS
ROLE_PROVIDER_GUIDANCE = flowy_agents.ROLE_PROVIDER_GUIDANCE
SECOND_REVIEWER_MODELS = flowy_agents.SECOND_REVIEWER_MODELS
ROLE_MODEL_HINTS = flowy_agents.ROLE_MODEL_HINTS


# ---------------------------------------------------------------- helpers
def run(*cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def ask(question, default="", yes=False):
    if yes or not TTY:
        return default
    if sys.stdout.isatty():
        d = f" {flowy_picker.dim(f'({default})')}" if default else ""
        a = input(f"{flowy_picker.cyan('◆')}  {flowy_picker.bold(question)}{d}\n{flowy_picker.dim('│')}  {flowy_picker.cyan('❯')} ").strip()
        ans = a or default
        sys.stdout.write("\x1b[2F\x1b[J")
        flowy_picker.print_done(question, ans or "(empty)")
        return ans
    d = f" ({default})" if default else ""
    a = input(f"{question}{d}: ").strip()
    return a or default


def confirm(question, yes=False, default=True):
    if yes or not TTY:
        return default
    if sys.stdout.isatty():
        ans = flowy_picker.confirm_toggle(question, default=default)
        flowy_picker.print_done(question, "Yes" if ans else "No")
        return ans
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
                      "pkgs": "go test {pkgs} -race -short",
                      "json": "go test -json {pkgs} -race -short"},
             "integration": {"run": pick("test.integration", "test.integration.full", "test.full") or "",
                             "pkgs": "go test -v {pkgs} -count=1 -p 1",
                             "json": "go test -v -json {pkgs} -count=1 -p 1"},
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
    for k in ("run", "pkgs", "json", "note"):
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
    if a["agents"]:
        L.append("agents:              # workflow role -> provider, model and optional effort (omitted roles inherit ~/.config/flowy/agents.json)")
        for role, settings in a["agents"].items():
            note = f"   # {ROLE_NOTES[role]}" if role in ROLE_NOTES else ""
            if not isinstance(settings, dict):
                provider, model = settings
                settings = {"provider": provider, "model": model}
            fields = ", ".join(f"{key}: {q(value) if isinstance(value, str) else json.dumps(value)}"
                               for key, value in settings.items())
            L.append(f"  {role}: {{{fields}}}{note}")
    else:
        L.append("agents: {}           # inherits ~/.config/flowy/agents.json; add role overrides here")
    if accounts := a.get("agent_accounts"):
        L += ["", "agent_accounts:      # first account per provider is primary, followed by backups"]
        for provider in flowy_accounts.PROVIDERS:
            if provider in accounts:
                selectors = ", ".join(json.dumps(tilde(p), ensure_ascii=False) for p in accounts[provider])
                L.append(f"  {provider}: [{selectors}]")
    L += ["", "runtime: auto          # auto (agterm companions if inside agterm, else harness subagents) | agterm | harness",
          "review:", "  default: standard", "  engine: auto         # auto (revmux if installed, else builtin) | revmux | builtin",
          "budget:", f"  default_usd: {a['budget']}", "  stop_factor: 1.5",
          "read_guard:", "  max_lines: 300       # 0 turns the hook off", "  models: [opus, sonnet]", ""]
    return "\n".join(L)


COMPLETION_MARK = "# flowy completion"
COMPLETION_MANAGED_PREFIXES = (
    "fpath=",
    "autoload -Uz _flowy",
    "(( $+functions[compdef] )) && compdef _flowy",
)


def zshrc_path():
    return pathlib.Path(os.environ.get("ZDOTDIR") or HOME) / ".zshrc"


def completion_block():
    d = FL / "completions"
    ds = "$HOME/" + str(d.relative_to(HOME)) if str(d).startswith(str(HOME) + os.sep) else str(d)
    return "\n".join([
        COMPLETION_MARK,
        f"fpath=({ds} $fpath)",
        "autoload -Uz _flowy _flowy-state",
        "(( $+functions[compdef] )) && compdef _flowy flowy && compdef _flowy-state flowy-state",
        "",
    ])


def completion_pending():
    """The .zshrc to edit when zsh is installed and the completion is not set up yet, else None."""
    if not shutil.which("zsh") or not (FL / "completions" / "_flowy").exists():
        return None
    rc = zshrc_path()
    if rc.exists():
        text = rc.read_text()
        if COMPLETION_MARK in text and "_flowy-state" in text:
            return None
    return rc


def upsert_completion_text(old_text, block):
    if COMPLETION_MARK in old_text:
        lines = old_text.splitlines(keepends=True)
        idx = next((i for i, line in enumerate(lines) if line.strip() == COMPLETION_MARK), None)
        if idx is not None:
            end = idx + 1
            while end < len(lines) and lines[end].strip().startswith(COMPLETION_MANAGED_PREFIXES):
                end += 1
            lines[idx:end] = block.splitlines(keepends=True)
            return "".join(lines)
    if not old_text:
        return block
    sep = "\n" if old_text.endswith("\n") else "\n\n"
    return old_text + sep + block


def apply_completion(rc):
    logs = []
    old = rc.read_text() if rc.exists() else ""
    if old:
        bak = rc.with_name(f"{rc.name}.bak-flowy-{datetime.datetime.now():%Y%m%d%H%M%S}")
        shutil.copy2(rc, bak)
        logs.append(f"  backup {tilde(bak)}")
    rc.parent.mkdir(parents=True, exist_ok=True)
    rc.write_text(upsert_completion_text(old, completion_block()))
    logs.append(f"  updated {tilde(rc)} (open a new shell to use it)")
    return logs


def install_completion(rc):
    logs = apply_completion(rc)
    for line in logs:
        print(line)
    return logs


# ---------------------------------------------------------------- commands
def account_flags(o):
    selections = {provider: ([] if values == ["none"] else values) for provider in flowy_accounts.PROVIDERS
                  if (values := getattr(o, f"{provider}_account", None)) is not None}
    return flowy_accounts.normalize_accounts(selections, HOME)


def known_accounts(*account_lists):
    known = list(account_lists)
    if shutil.which("yq"):
        for ws_path in sorted(flowy_config.workspaces(WSROOT).values()):
            path = ws_path / "flowy.yaml"
            try:
                configured = json.loads(run("yq", "-o=json", ".agent_accounts // {}", str(path)) or "{}")
                known.append(flowy_accounts.normalize_accounts(configured, HOME))
            except (OSError, ValueError):
                continue  # doctor reports malformed workspace configuration
    return flowy_accounts.merge_accounts(*known)


def pick_accounts(current, overrides, statuses):
    selected = {**current, **overrides}
    for provider, (label, *_) in flowy_accounts.PROVIDERS.items():
        if provider in overrides:
            continue
        previous = current.get(provider, [])
        paths = list(dict.fromkeys(previous + [
            path for (kind, path), status in statuses.items()
            if kind == provider and status == flowy_accounts.SIGNED_IN
        ]))
        if not paths:
            continue

        def display(path):
            return flowy_accounts.display_profile(provider, path, HOME)

        def option(path):
            status = statuses[provider, path]
            return display(path) if status == flowy_accounts.SIGNED_IN else f"{display(path)} ({status})"

        primary = previous[0] if previous else None
        default = paths.index(primary) + 1 if primary else 0
        prompt = f"Primary {label} ({display(primary) if primary else 'none'})"
        choice = flowy_picker.pick(prompt, ["None", *map(option, paths)], cursor=default)
        if choice == 0:
            print(f"{prompt}: none")
            selected.pop(provider, None)
            continue
        primary = paths.pop(choice - 1)
        print(f"{prompt}: {display(primary)}")
        backups = [path for path in previous[1:] if path != primary]
        if paths:
            saved = ", ".join(map(display, backups)) or "none"
            prompt = f"Additional {label} accounts ({saved})"
            checked = flowy_picker.pick(prompt, list(map(option, paths)),
                                       checked=[paths.index(path) for path in backups])
            backups = [paths[index] for index in checked]
            print(f"{prompt}: {', '.join(map(display, backups)) or 'none'}")
        selected[provider] = [primary, *backups]
    return {provider: paths for provider, paths in selected.items() if paths}


def choose_workspace_accounts(o, current):
    overrides = account_flags(o)
    if getattr(o, "inherit_agent_accounts", False):
        if overrides:
            raise ValueError("--inherit-agent-accounts cannot be combined with account flags")
        return {}
    if o.yes or not TTY:
        return {p: paths for p, paths in {**current, **overrides}.items() if paths}
    global_accounts = flowy_accounts.load_accounts(flowy_accounts.account_path(HOME), HOME)
    pretty = sys.stdout.isatty()
    if pretty:
        statuses = flowy_picker.run_with_spinner(
            "Scanning local agent accounts...",
            lambda: flowy_accounts.scan(known_accounts(global_accounts, current, overrides), HOME),
        )
        for (provider, path), status in statuses.items():
            label = flowy_accounts.PROVIDERS[provider][0]
            disp = flowy_accounts.display_profile(provider, path, HOME)
            styled = (
                flowy_picker.green(status) if status == flowy_accounts.SIGNED_IN
                else flowy_picker.dim(status) if status == "CLI not installed"
                else flowy_picker.yellow(status)
            )
            flowy_picker.print_info(f"{flowy_picker.bold(label)} ({disp}): {styled}")
    else:
        statuses = flowy_accounts.scan(known_accounts(global_accounts, current, overrides), HOME)
        flowy_accounts.report_inventory(statuses, HOME)
        for provider, (label, *_) in flowy_accounts.PROVIDERS.items():
            if any(kind == provider and status != "CLI not installed" for (kind, _), status in statuses.items()):
                print(f"  {label} — {flowy_models.PROVIDER_GUIDANCE[provider]}")
    if not any(current.values()) and not overrides and flowy_accounts.SIGNED_IN not in statuses.values():
        return {}
    if not overrides and not confirm(
            f"Choose workspace accounts (current: {'workspace' if any(current.values()) else 'global'})",
            default=any(current.values())):
        return {}
    return pick_accounts(current, overrides, statuses)


def pick_model(prompt, options, current, default_label):
    if current:
        try:
            flowy_models.model_id(current, prompt)
        except ValueError as err:
            print(f"  {err}")
            current = None
    available = dict(options)
    if current and current not in available:
        available[current] = "Saved selection, absent from the model list"
    values = ["default", *available]
    menu = [default_label, *(f"{model} — {hint}" for model, hint in available.items()), "Enter a custom model ID"]
    cursor = values.index(current) if current else 0
    while True:
        index = flowy_picker.pick(prompt, menu, cursor=cursor)
        choice = values[index] if index < len(values) else ask("Model ID", current or "default")
        try:
            return flowy_models.model_id(choice, prompt)
        except ValueError as err:
            print(f"  {err}")
            cursor = index


def role_model_default(role, provider):
    return flowy_agents.role_model_default(role, provider)


def role_issues(roles):
    return flowy_agents.role_issues(roles)


ROLE_NAMES = tuple(role for role in DEFAULT_AGENTS if role not in flowy_agents.READ_ALIASES)


def normalized_layer(raw, inherited=None, stored=None, fill_verifier=True):
    """A raw roles layer in the planner/orchestrator layout, as setup edits and saves it.

    A legacy layer (orchestrator, no planner, no runner) keeps its run model: the layer's coordinator
    becomes its orchestrator unless the other layer (`inherited`) already sets one.
    A layer with `code_reviewer` and no `verifier` gets a copy of it as `verifier` unless the other layer as
    stored (`stored`, default `inherited`) sets a `verifier`; `reviewer` is never kept.
    """
    layer = flowy_agents.normalize_layer(raw)
    if (isinstance(raw, dict) and "orchestrator" in raw and "planner" not in raw and "runner" not in raw
            and "orchestrator" not in layer and not (inherited and "orchestrator" in inherited)
            and isinstance(raw.get("coordinator"), dict)):
        layer["orchestrator"] = {key: value for key, value in raw["coordinator"].items()
                                 if key in ("provider", "model", "effort", "models")}
    other = inherited if stored is None else stored
    if fill_verifier and isinstance(layer.get("code_reviewer"), dict) and "verifier" not in layer and not (other and "verifier" in other):
        layer["verifier"] = dict(layer["code_reviewer"])
    return layer


def implicit_verifier(raw, edited=()):
    """True when a saved layer has no explicit verifier of its own and none was edited: it stays unset."""
    if "verifier" in edited or "reviewer" in edited:
        return False
    return "verifier" not in flowy_agents.normalize_layer(raw)


def follow_code_reviewer(roles, implicit, *, keep=False):
    """An implicit verifier follows the final code_reviewer (keep=False drops it instead)."""
    if implicit:
        if keep and isinstance(roles.get("code_reviewer"), dict):
            roles["verifier"] = dict(roles["code_reviewer"])
        else:
            roles.pop("verifier", None)
    return roles


def ensure_planner(layer, planner):
    """Never leave a layer with `orchestrator` and no `planner`: add the planner in use."""
    if "orchestrator" in layer and "planner" not in layer and isinstance(planner, dict):
        layer["planner"] = dict(planner)
    return layer


def load_global_roles():
    try:
        return normalized_layer(flowy_agents.load_agents(flowy_agents.agents_path(HOME)))
    except (OSError, ValueError):
        return {}


def apply_role_update(roles, defaults, role, provider, model=None):
    if role == "runner":
        role = "orchestrator"  # alias
    if role == "reviewer":
        apply_role_update(roles, defaults, "code_reviewer", provider, model)
        apply_role_update(roles, defaults, "verifier", provider, model)
        return
    if role not in ROLE_PROVIDERS or provider not in flowy_agents.native_providers(role):
        allowed = ", ".join(flowy_agents.native_providers(role) if role in ROLE_PROVIDERS else ())
        raise ValueError(f"{role}: choose one of {allowed}" if allowed else f"unknown workflow role {role!r}")
    previous = roles.get(role, defaults[role])
    if model is None:
        if previous.get("provider") == provider:
            model = previous.get("model", "")
        else:
            model = role_model_default(role, provider)
    if provider in ("claude", "openai", "jev"):
        model = model or role_model_default(role, provider)
    flowy_models.model_id(model, f"agents.{role}.model", allow_empty=True)
    roles[role] = {**previous, "provider": provider, "model": "" if provider == "none" else model}
    if previous.get("provider") != provider:
        roles[role].pop("effort", None)
    if role == "orchestrator":
        ensure_planner(roles, defaults.get("planner"))
    if role == "judge":
        roles[role].setdefault("yes", 0.7)
        roles[role].setdefault("no", 0.3)
        if provider == "jev":
            roles[role].setdefault("fallback", "claude")
            roles[role].setdefault("fallback_model", DEFAULT_AGENTS["judge"][1])


def pick_workspace_roles_interactive(current, global_roles, effective_accounts, *, new=False):
    """Interactive workspace role selector: inherits global roles and only saves overrides."""
    allowed = [p for p in flowy_accounts.PROVIDERS if effective_accounts.get(p)]
    base_defaults = flowy_agents.default_roles(enabled_providers=allowed, has_codex="codex" in allowed or None)
    inherited = flowy_agents.effective_roles({}, {**base_defaults, **global_roles}, allowed_providers=allowed)
    inherited.pop("runner", None)
    inherited.pop("reviewer", None)
    overrides = {role: dict(settings) for role, settings in current.items() if isinstance(settings, dict)}
    has_global = bool(global_roles)

    if has_global:
        flowy_picker.print_info(f"Global workflow roles ({tilde(flowy_agents.agents_path(HOME))}) apply to any role not overridden here.")
    if allowed:
        flowy_picker.print_info(f"Workspace providers: {', '.join(allowed)}" + (" (inherited roles adapt automatically)" if has_global else ""))

    want_edit = flowy_picker.confirm_toggle(
        "Customize workflow roles for this workspace?",
        default=bool(overrides),
        hint="Leave No to inherit global roles (you can override just one role, e.g. orchestrator)",
    )
    flowy_picker.print_done("Customize workspace roles", "Yes" if want_edit else "No (inherit global)")
    if not want_edit:
        return ensure_planner(overrides, inherited["planner"]) if has_global or not new else inherited

    catalog_targets = {p: effective_accounts[p] for p in allowed if p != "claude" and effective_accounts.get(p)}
    catalogs = (
        flowy_picker.run_with_spinner(
            "Fetching model catalogs for autocomplete...",
            lambda: flowy_models.catalogs(catalog_targets, HOME),
        )
        if catalog_targets
        else {}
    )
    enabled = set(allowed)
    names = list(ROLE_NAMES)

    while True:
        menu = ["Continue →"]
        for role in names:
            is_override = role in overrides
            info = overrides[role] if is_override else inherited[role]
            prov = info.get("provider", "")
            model = info.get("model") or ("disabled" if prov == "none" else "profile default")
            eff = f" [{info['effort']}]" if info.get("effort") else ""
            src = "[workspace]" if is_override else "[global]"
            fallbacks = [
                f"{p}={m}"
                for p, m in (info.get("models") or {}).items()
                if p != prov and p in enabled and m
            ]
            fb_str = f" (fallback: {', '.join(fallbacks)})" if fallbacks else ""
            menu.append(f"{role:<16} {src:<11} {prov} / {model}{eff}{fb_str}")
        choice = flowy_picker.pick("Workspace workflow roles (select to override, or Continue)", menu)
        if choice == 0:
            break
        role = names[choice - 1]
        is_override = role in overrides
        current_info = overrides[role] if is_override else inherited[role]
        permitted = flowy_agents.native_providers(role)
        cur_prov = current_info.get("provider", permitted[0])

        prov_items = []
        if is_override and has_global:
            prov_items.append(("inherit", f"Reset {role} to global ({inherited[role]['provider']} / {inherited[role].get('model') or 'default'})"))
        for p in permitted:
            desc = ROLE_PROVIDER_GUIDANCE.get(p, "")
            if p in flowy_accounts.PROVIDERS:
                tag = "[enabled]" if p in enabled else "[not in workspace]"
                desc = f"{tag} {desc}".strip()
            prov_items.append((p, desc))

        provider = flowy_picker.autocomplete(
            f"{role} provider",
            prov_items,
            current=cur_prov,
            allow_custom=False,
            hint=ROLE_NOTES.get(role, ""),
        )
        if provider is None:
            continue
        if provider == "inherit":
            overrides.pop(role, None)
            if role == "planner" and "orchestrator" in overrides:
                overrides["planner"] = dict(inherited["planner"])
            flowy_picker.print_done(role, "inherited from global")
            continue
        if provider == "none":
            overrides[role] = {"provider": "none", "model": ""}
            flowy_picker.print_done(role, "none (disabled) [workspace]")
            continue

        cur_model = current_info.get("model", "") if provider == cur_prov else ""
        model_items, default_model = _role_model_items(role, provider, effective_accounts, catalogs)
        hint = ROLE_MODEL_HINTS.get((provider, role), "Type to filter models or enter any custom model ID")
        model = flowy_picker.autocomplete(
            f"{role} model ({provider})",
            model_items,
            current=cur_model or default_model,
            allow_custom=True,
            hint=hint,
            validator=lambda v: flowy_models.model_id(v, f"agents.{role}.model", allow_empty=True),
        )
        if model is None:
            continue

        updated = dict(current_info)
        apply_role_update({role: updated}, {role: inherited[role]}, role, provider, model)
        # Re-apply cleanly into overrides
        temp = {role: dict(current_info)}
        apply_role_update(temp, {role: inherited[role]}, role, provider, model)
        updated = temp[role]

        if role not in ("judge", "spec_lint", "stats"):
            efforts = ["", "low", "medium", "high"]
            if provider in ("codex", "agy"):
                efforts.append("xhigh")
            cur_eff = updated.get("effort") or ""
            if cur_eff not in efforts and isinstance(cur_eff, str) and cur_eff.isprintable():
                efforts.append(cur_eff)
            idx = flowy_picker.pick(
                f"{role} effort",
                ["default", *efforts[1:]],
                cursor=efforts.index(cur_eff) if cur_eff in efforts else 0,
            )
            if efforts[idx]:
                updated["effort"] = efforts[idx]
            else:
                updated.pop("effort", None)

        other_providers = [p for p in allowed if p != provider and p in permitted]
        if other_providers:
            models_map = dict(updated.get("models") or {})
            if model:
                models_map[provider] = model
            for other in other_providers:
                other_items, other_default = _role_model_items(role, other, effective_accounts, catalogs)
                cur_other = models_map.get(other) or other_default
                other_model = flowy_picker.autocomplete(
                    f"{role} fallback model for {other}",
                    other_items,
                    current=cur_other,
                    allow_custom=True,
                    hint=f"Used if {provider} runs out of usage and {other} resumes this role",
                    validator=lambda v, _o=other: flowy_models.model_id(v, f"agents.{role}.models.{_o}", allow_empty=True),
                )
                if other_model is not None:
                    if other_model:
                        models_map[other] = other_model
                    else:
                        models_map.pop(other, None)
            if models_map:
                updated["models"] = models_map
        else:
            updated.pop("models", None)

        overrides[role] = updated
        eff_disp = f" [{updated['effort']}]" if updated.get("effort") else ""
        flowy_picker.print_done(role, f"{provider} / {updated.get('model') or 'profile default'}{eff_disp} [workspace]")

    if "orchestrator" in overrides:
        ensure_planner(overrides, inherited["planner"])
    result = overrides if has_global or not new else {**inherited, **overrides}
    if "verifier" not in overrides:
        result.pop("verifier", None)
    return result


def workspace_roles(o, current, *, new=False, accounts=None):
    """Return all role settings, retaining fields beyond provider, model and effort."""
    if not isinstance(current, dict) or any(not isinstance(settings, dict) for settings in current.values()):
        raise ValueError("agents must map workflow role names to settings objects")
    global_roles = load_global_roles()
    try:
        stored_global = flowy_agents.normalize_layer(flowy_agents.load_agents(flowy_agents.agents_path(HOME)))
    except (OSError, ValueError):
        stored_global = {}
    roles = {role: dict(settings or {})
             for role, settings in normalized_layer(current, global_roles, stored_global, fill_verifier=False).items()}
    verifier_implicit = "verifier" not in roles and "verifier" not in stored_global
    interactive = TTY and not o.yes
    effective_accounts = flowy_accounts.workspace_accounts({"agent_accounts": accounts or {}}, HOME)
    allowed_providers = [p for p in flowy_accounts.PROVIDERS if effective_accounts.get(p)]
    base_defaults = flowy_agents.default_roles(
        enabled_providers=allowed_providers or None,
        has_codex=("codex" in allowed_providers) if allowed_providers else None,
    )
    defaults = flowy_agents.effective_roles(
        {},
        {**base_defaults, **global_roles},
        allowed_providers=allowed_providers or None,
    )
    defaults.pop("runner", None)
    defaults.pop("reviewer", None)

    has_role_flags = bool(
        o.second_reviewer is not None
        or o.second_model is not None
        or o.implementer
        or o.judge
        or getattr(o, "agent_role", None)
    )
    if interactive and sys.stdout.isatty() and not has_role_flags:
        roles = pick_workspace_roles_interactive(roles, global_roles, effective_accounts, new=new)
        follow_code_reviewer(roles, verifier_implicit and "verifier" not in roles, keep=True)
        problems = list(role_issues(roles))
        if problems:
            field, hint = problems[0]
            raise ValueError(f"{field}: {hint}")
        return roles

    if new or interactive:
        for role, settings in defaults.items():
            if (role == "orchestrator" and role not in roles and "orchestrator" not in global_roles
                    and "coordinator" in current):
                # Existing workspaces use the coordinator when no orchestrator is set.
                settings = {key: current["coordinator"][key] for key in ("provider", "model", "effort")
                            if key in current["coordinator"]}
            if role in roles and roles[role].get("provider", settings["provider"]) != settings["provider"]:
                settings = {**settings, "model": ""}
            roles[role] = {**settings, **roles.get(role, {})}

    def set_role(role, provider, model=None):
        nonlocal verifier_implicit
        if role in ("verifier", "reviewer"):
            verifier_implicit = False
        apply_role_update(roles, defaults, role, provider, model)

    if o.second_reviewer is not None or o.second_model is not None:
        current_second = roles.get("second_reviewer", defaults["second_reviewer"])
        set_role("second_reviewer", o.second_reviewer or current_second["provider"], o.second_model)
    if o.implementer:
        provider, separator, model = o.implementer.partition(":")
        if not separator:
            raise ValueError("--implementer expects provider:model")
        for role in ("implementer", "fixer"):
            set_role(role, provider, model)
    if o.judge:
        set_role("judge", o.judge)
    for entry in getattr(o, "agent_role", None) or []:
        role, separator, spec = entry.partition(":")
        provider, model_separator, model = spec.partition(":")
        if not separator or not provider:
            raise ValueError("--agent-role expects role:provider[:model]")
        set_role(role, provider, model if model_separator else None)

    if interactive:
        names = list(ROLE_NAMES)
        catalogs = {}
        while True:
            menu = ["Done", *(f"{role} — {roles[role]['provider']} / {roles[role].get('model') or 'profile default'}"
                               for role in names)]
            choice = flowy_picker.pick("Workflow roles (agents)", menu)
            if choice == 0:
                break
            role = names[choice - 1]
            permitted = flowy_agents.native_providers(role)
            current_provider = roles[role]["provider"]
            options = [f"{provider} — {ROLE_PROVIDER_GUIDANCE[provider]}"
                       for provider in permitted]
            index = permitted.index(current_provider) if current_provider in permitted else 0
            provider = permitted[flowy_picker.pick(f"{role} provider ({current_provider})", options, cursor=index)]
            if provider != "none":
                current_model = roles[role].get("model") if provider == current_provider else None
                hint = ROLE_MODEL_HINTS.get((provider, role))
                if hint:
                    print(f"  {hint}")
                default_model = role_model_default(role, provider)
                options = {}
                if provider in flowy_accounts.PROVIDERS:
                    effective = flowy_accounts.workspace_accounts({"agent_accounts": accounts or {}}, HOME)
                    profiles = effective.get(provider) or ["default"]
                    if provider not in catalogs:
                        catalogs[provider] = flowy_models.catalogs({provider: profiles}, HOME)
                    options = flowy_models.model_options(provider, profiles, catalogs[provider])
                title = f"{role} model ({current_model if current_model and str(current_model).isprintable() else 'default'})"
                model = pick_model(title, options, current_model,
                                   f"Use role default ({default_model or 'profile default'})")
                set_role(role, provider, default_model if model == "default" else model)
                if role not in ("judge", "spec_lint", "stats"):
                    efforts = ["", "low", "medium", "high"]
                    if provider in ("codex", "agy"):
                        efforts.append("xhigh")
                    current_effort = roles[role].get("effort") or ""
                    if current_effort not in efforts and isinstance(current_effort, str) and current_effort.isprintable():
                        efforts.append(current_effort)
                    index = flowy_picker.pick(f"{role} effort", ["Use default", *efforts[1:]],
                                              cursor=efforts.index(current_effort) if current_effort in efforts else 0)
                    if efforts[index] or "effort" in roles[role]:
                        roles[role]["effort"] = efforts[index]
            else:
                set_role(role, provider, "")
    if "orchestrator" in roles:
        ensure_planner(roles, defaults.get("planner"))
    follow_code_reviewer(roles, verifier_implicit, keep=True)
    problems = list(role_issues(roles))
    if problems:
        field, hint = problems[0]
        raise ValueError(f"{field}: {hint}")
    return roles


def claude_settings_plan(settings_path=None):
    target = settings_path or SETTINGS
    st = json.loads(target.read_text()) if target.exists() else {}
    new = json.loads(json.dumps(st))
    hooks = new.setdefault("hooks", {})
    def add_hook(event, matcher, command, timeout, run_async=False):
        groups = hooks.setdefault(event, [])
        parts = shlex.split(command)
        if any(parts[-2 if command.endswith("record") else -1] in h.get("command", "")
               for g in groups for h in g.get("hooks", [])):
            return
        g = {"hooks": [{"type": "command", "command": command, "timeout": timeout, **({"async": True} if run_async else {})}]}
        if matcher:
            g = {"matcher": matcher, **g}
        groups.append(g)
    fl = "$HOME/" + str(FL.relative_to(HOME)) if str(FL).startswith(str(HOME)) else str(FL)
    add_hook("PreToolUse", "Read", f"python3 -I {fl}/bin/flowy-read-guard.py", 5)
    add_hook("UserPromptSubmit", None, f"python3 -I {fl}/bin/flowy-fresh-guard.py", 5)
    add_hook("Stop", None, f"python3 -I {fl}/bin/flowy-cost.py record", 10)
    add_hook("Stop", None, f"python3 -I {fl}/bin/flowy-stop-guard.py", 5)
    add_hook("SessionEnd", None, f"python3 -I {fl}/bin/flowy-cost.py record", 10)
    state_hook = f'python3 -I "{fl}/bin/flowy-state-hook.py"'
    add_hook("PostToolUse", "Bash", state_hook, 30, run_async=True)
    add_hook("SessionEnd", None, state_hook, 10)
    dirs = new.setdefault("permissions", {}).setdefault("additionalDirectories", [])
    if str(FL) not in dirs:
        dirs.append(str(FL))
    add_outside_workspace_dirs(dirs)
    return st, new, new != st


def add_outside_workspace_dirs(dirs, extra=()):
    """Append every registered workspace dir (and `extra`) that resolves outside the flowy home to `dirs`; never a
    parent (ADR 0026)."""
    home = FL.resolve()
    for ws_dir in [*sorted(flowy_config.workspaces(WSROOT).values()), *extra]:
        real = pathlib.Path(ws_dir).resolve()
        if real != home and home not in real.parents and str(real) not in dirs:
            dirs.append(str(real))


def stage_workspace_grants(extra=()):
    """(new settings, changed) with the outside workspace dirs in Claude `additionalDirectories` (only that key).
    Nothing is written; SystemExit-free: raises ValueError when the settings file is unusable."""
    try:
        st = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    except (OSError, ValueError) as err:
        raise ValueError(f"cannot read {SETTINGS}: {err}") from err
    if not isinstance(st, dict):
        raise ValueError(f"{SETTINGS} must hold a JSON object")
    new = json.loads(json.dumps(st))
    perms = new.setdefault("permissions", {})
    if not isinstance(perms, dict) or not isinstance(perms.setdefault("additionalDirectories", []), list):
        raise ValueError(f"{SETTINGS}: permissions.additionalDirectories must be a list")
    add_outside_workspace_dirs(perms["additionalDirectories"], extra)
    return new, new != st


def write_settings_atomic(new):
    """Replace the Claude settings file in one step (a failure leaves the old file). A symlinked settings file is
    followed, so the target is written and the link stays."""
    target = pathlib.Path(os.path.realpath(SETTINGS))
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.flowy{os.getpid()}")
    try:
        tmp.write_text(json.dumps(new, indent=2) + "\n")
        if target.exists():
            os.chmod(tmp, target.stat().st_mode & 0o7777)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()


def repo_identity(path):
    """The main checkout of the git repository at `path` (so a linked worktree and its main checkout compare equal);
    the resolved path when it is not a repository."""
    p = expand(path)
    if p.is_dir():
        common = run("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=p)
        if common:
            return pathlib.Path(common).parent.resolve()
    return p


def cmd_workspace_add_path(o):
    """Register the existing workspace dir `o.path` by `workspaces/<name>.path`; every refusal writes nothing."""
    d = pathlib.Path(o.path).expanduser()
    if not d.is_absolute():
        d = pathlib.Path.cwd() / d
    if not d.is_dir():
        sys.exit(f"flowy: {d} is not a directory")
    d = d.resolve()
    yaml = d / "flowy.yaml"
    if not yaml.is_file():
        sys.exit(f"flowy: {yaml} not found; a workspace dir needs a flowy.yaml")
    problem = flowy_config.pointer_text_problem(d)
    if problem:
        sys.exit(f"flowy: {problem}")
    try:
        present, raw = flowy_config.declared_name(yaml)
    except flowy_config.ConfigError as err:
        sys.exit(f"flowy: {err}")
    if present:
        name = raw
        if not flowy_config.valid_name(name):
            sys.exit(f"flowy: invalid name: {name!r} in {yaml} (use [a-z0-9][a-z0-9._-]*)")
        if o.name and o.name != name:
            sys.exit(f"flowy: --name {o.name} differs from name: {name} in {yaml}")
    else:
        name = o.name or d.name
        if not flowy_config.valid_name(name):
            sys.exit(f"flowy: invalid workspace name {name!r} (use [a-z0-9][a-z0-9._-]*); set name: in {yaml}")
    with flowy_config.registry_lock(WSROOT):
        try:
            registered = flowy_config.workspace_name_of(d, WSROOT)
        except flowy_config.ConfigError:
            registered = "a broken entry"
        if registered:
            sys.exit(f"flowy: {d} is already registered ({registered})")
        try:
            flowy_config.new_workspace_dir(name, WSROOT)
        except flowy_config.ConfigError as err:
            sys.exit(f"flowy: {err}")
        pointer = flowy_config.pointer_path(name, WSROOT)
        if pointer.exists() or pointer.is_symlink():
            sys.exit(f"flowy: {pointer} exists")
        try:
            repo_text = flowy_config.workspace_repo(d)
        except flowy_config.ConfigError:
            repo_text = None
        if repo_text is not None:
            repo = repo_identity(str(repo_text))
            for taken, taken_dir in sorted(flowy_config.workspaces(WSROOT).items()):
                try:
                    r = flowy_config.workspace_repo(taken_dir)
                except flowy_config.ConfigError:
                    continue
                if r is not None and repo_identity(str(r)) == repo:
                    sys.exit(f"flowy: {repo} already has the workspace {taken} ({taken_dir / 'flowy.yaml'})")
        try:
            staged, changed = stage_workspace_grants(extra=[d])
        except ValueError as err:
            sys.exit(f"flowy: {err}")
        if o.print_only:
            print(f"would write {pointer}: {d}")
            return 0
        with flowy_config.settings_lock(SETTINGS):
            try:
                staged, changed = stage_workspace_grants(extra=[d])
            except ValueError as err:
                sys.exit(f"flowy: {err}")
            try:
                flowy_config.write_pointer(name, d, WSROOT)
            except (OSError, flowy_config.ConfigError) as err:
                sys.exit(f"flowy: {err}")
            granted = False
            if changed:
                try:
                    write_settings_atomic(staged)
                    granted = True
                except OSError as err:
                    pointer.unlink(missing_ok=True)
                    sys.exit(f"flowy: cannot write {SETTINGS}: {err}; {pointer} was not kept")
    print(f"Registered {name}: {pointer} -> {d}")
    if granted:
        print(f"  added {d} to additionalDirectories in {tilde(SETTINGS)}")
    return 0


def skill_links_for_providers(providers, accounts, statuses=None, workspaces=None):
    """Compute skill symlink plan only for the selected providers and their profiles."""
    workspaces = sorted(flowy_config.workspaces(WSROOT).values()) if workspaces is None else workspaces
    selected = [p for p in flowy_accounts.PROVIDERS if p in providers]
    profiles = []
    for provider in selected:
        chosen = list(accounts.get(provider, []))
        if not chosen:
            chosen = ["default"]
        for profile in chosen:
            if (provider, profile) not in profiles:
                profiles.append((provider, profile))
        if statuses:
            for (kind, profile), status in statuses.items():
                if kind == provider and status != "CLI not installed" and (provider, profile) not in profiles:
                    profiles.append((provider, profile))
    links = {
        target: source
        for provider, profile in profiles
        if profile == "default" or pathlib.Path(profile).is_dir()
        for source, target in flowy_skills.skill_links(FL, workspaces, HOME, provider, profile)
    }
    todo = [(s, t) for t, s in links.items() if flowy_skills.needs_link(s, t)]
    foreign = [t for s, t in todo if s.parent == FL / "agents" and flowy_skills.foreign_agent_link(FL, t)]
    todo = [(s, t) for s, t in todo if t not in foreign]
    clash = [t for s, t in todo if t.exists() and not t.is_symlink()] + foreign
    return links, todo, clash


def stale_agent_links(providers, accounts, statuses=None):
    """Dangling links into the engine's agents/ in the selected Claude profiles."""
    if "claude" not in providers:
        return []
    profiles = list(accounts.get("claude", [])) or ["default"]
    if statuses:
        profiles += [p for (kind, p), st in statuses.items() if kind == "claude" and st != "CLI not installed"]
    found = []
    for profile in dict.fromkeys(profiles):
        if profile == "default" or pathlib.Path(profile).is_dir():
            found.extend(flowy_skills.dangling_agent_links(FL, HOME, profile))
    return list(dict.fromkeys(found))


def apply_init_plan(*, accounts, saved_accounts, agents=None, saved_agents=None,
                    skill_providers=(), statuses=None, install_hooks=True,
                    install_zsh_completion=False):
    """Apply the confirmed init plan and return human-readable result lines."""
    logs = []
    _, todo, _ = skill_links_for_providers(skill_providers, accounts, statuses)
    for stale in stale_agent_links(skill_providers, accounts, statuses):
        if flowy_skills.remove_stale_link(FL, stale):
            logs.append(f"  unlink {tilde(stale)}")
    for s, t in todo:
        if flowy_skills.create_link(s, t, replace_symlink=True):
            logs.append(f"  link {tilde(t)} -> {tilde(s)}")
    if install_hooks:
        with flowy_config.settings_lock(SETTINGS):
            _, new_settings, changed = claude_settings_plan(SETTINGS)
            if changed:
                if SETTINGS.exists():
                    bak = SETTINGS.with_name(f"settings.json.bak-flowy-{datetime.datetime.now():%Y%m%d%H%M%S}")
                    shutil.copy2(SETTINGS, bak)
                    logs.append(f"  backup {tilde(bak)}")
                SETTINGS.parent.mkdir(parents=True, exist_ok=True)
                SETTINGS.write_text(json.dumps(new_settings, indent=2) + "\n")
                logs.append(f"  updated {tilde(SETTINGS)}")
    if install_zsh_completion:
        rc = completion_pending()
        if rc:
            logs.extend(apply_completion(rc))
    account_path = flowy_accounts.account_path(HOME)
    if accounts != saved_accounts:
        flowy_accounts.save_accounts(account_path, accounts)
        logs.append(f"  updated {tilde(account_path)}")
    if agents is not None and agents != (saved_agents or {}):
        agents_file = flowy_agents.agents_path(HOME)
        flowy_agents.save_agents(agents_file, agents)
        logs.append(f"  updated {tilde(agents_file)}")
    return logs


def pick_global_agents(saved, overrides, statuses):
    """Interactive Step 1: check installed CLIs and ask which to enable globally."""
    selected = {**saved, **overrides}
    first_time = not saved
    for provider, (label, *_) in flowy_accounts.PROVIDERS.items():
        if provider in overrides:
            continue
        previous = saved.get(provider, [])
        installed = any(k == provider and st != "CLI not installed" for (k, _), st in statuses.items())
        profiles = list(dict.fromkeys(previous + [
            path for (kind, path), st in statuses.items()
            if kind == provider and st != "CLI not installed"
        ]))
        signed_in = [p for p in profiles if statuses.get((provider, p)) == flowy_accounts.SIGNED_IN]
        if not installed and not previous:
            flowy_picker.print_info(f"{flowy_picker.dim(f'{label} ({provider}): not installed')}")
            continue
        status_note = (
            flowy_picker.green(f"installed · {len(signed_in)} signed in")
            if signed_in
            else flowy_picker.yellow("installed · not signed in")
            if installed
            else flowy_picker.red("CLI not installed (saved)")
        )
        flowy_picker.print_info(f"{flowy_picker.bold(label)} ({provider}) — {status_note}")
        default_enable = bool(previous) or (first_time and bool(signed_in))
        enable = flowy_picker.confirm_toggle(
            f"Enable {label} ({provider}) globally?",
            default=default_enable,
            hint=f"{flowy_models.PROVIDER_GUIDANCE[provider]} (overwritten by workspace flowy.yaml)",
        )
        if not enable:
            selected.pop(provider, None)
            flowy_picker.print_done(f"{label}", "disabled")
            continue

        def display(path):
            return flowy_accounts.display_profile(provider, path, HOME)

        def option(path):
            st = statuses.get((provider, path), "")
            return display(path) if st == flowy_accounts.SIGNED_IN else f"{display(path)} ({st})"

        if len(profiles) <= 1:
            primary = profiles[0] if profiles else "default"
            selected[provider] = [primary]
            flowy_picker.print_done(f"{label}", display(primary))
            continue

        primary = previous[0] if previous and previous[0] in profiles else (signed_in[0] if signed_in else profiles[0])
        choice = flowy_picker.pick(
            f"Primary {label} account",
            list(map(option, profiles)),
            cursor=profiles.index(primary),
        )
        primary = profiles.pop(choice)
        backups = [p for p in previous[1:] if p != primary and p in profiles]
        if profiles:
            checked = flowy_picker.pick(
                f"Backup {label} accounts (optional fallback order)",
                list(map(option, profiles)),
                checked=[profiles.index(p) for p in backups],
            )
            backups = [profiles[i] for i in checked]
        selected[provider] = [primary, *backups]
        flowy_picker.print_done(f"{label}", ", ".join(map(display, selected[provider])))
    return {p: paths for p, paths in selected.items() if paths}


def _role_model_items(role, provider, accounts, catalogs):
    default_model = role_model_default(role, provider)
    opts = {}
    if provider in flowy_accounts.PROVIDERS:
        profiles = accounts.get(provider) or ["default"]
        opts = flowy_models.model_options(provider, profiles, catalogs)
    model_items = []
    if default_model and default_model not in opts:
        model_items.append((default_model, "Flowy role default"))
    for mid, desc in opts.items():
        tag = f"(default) {desc}" if mid == default_model else desc
        model_items.append((mid, tag))
    if provider in ("codex", "agy"):
        model_items.append(("", "Use CLI profile default"))
    return model_items, default_model


def pick_global_roles(saved_agents, accounts, catalogs):
    """Interactive Step 2: configure global workflow roles with provider & model autocomplete."""
    enabled_list = [p for p in flowy_accounts.PROVIDERS if p in accounts]
    defaults = flowy_agents.default_roles(enabled_providers=enabled_list, has_codex="codex" in accounts or None)
    roles = {}
    verifier_implicit = implicit_verifier(saved_agents)
    edited = set()
    saved_agents = normalized_layer(saved_agents)
    for role, settings in defaults.items():
        saved = saved_agents.get(role) or {}
        if saved and saved.get("provider") in (flowy_agents.native_providers(role) if role in ROLE_PROVIDERS else ()):
            # Keep saved role unless its provider is no longer enabled and we have enabled providers
            if not enabled_list or saved.get("provider") in enabled_list or saved.get("provider") in ("none", "jev", "openai"):
                merged = {**settings, **saved}
                if settings.get("models") and isinstance(saved.get("models"), dict):
                    merged["models"] = {**settings["models"], **saved["models"]}
                roles[role] = merged
                continue
        roles[role] = dict(settings)
    for extra, settings in saved_agents.items():
        if extra not in roles:
            roles[extra] = dict(settings)
    enabled = set(enabled_list)
    names = list(ROLE_NAMES)

    while True:
        menu = ["Continue →"]
        for role in names:
            info = roles[role]
            prov = info.get("provider", "")
            model = info.get("model") or ("disabled" if prov == "none" else "profile default")
            eff = f" [{info['effort']}]" if info.get("effort") else ""
            warn = " (not enabled)" if prov in flowy_accounts.PROVIDERS and prov not in enabled else ""
            fallbacks = [
                f"{p}={m}"
                for p, m in (info.get("models") or {}).items()
                if p != prov and p in enabled and m
            ]
            fb_str = f"  (fallback: {', '.join(fallbacks)})" if fallbacks else ""
            menu.append(f"{role:<16} {prov}{warn} / {model}{eff}{fb_str}")
        choice = flowy_picker.pick("Global workflow roles (select to edit, or Continue)", menu)
        if choice == 0:
            break
        role = names[choice - 1]
        edited.add(role)
        permitted = flowy_agents.native_providers(role)
        cur_prov = roles[role]["provider"]
        prov_items = []
        for p in permitted:
            desc = ROLE_PROVIDER_GUIDANCE.get(p, "")
            if p in flowy_accounts.PROVIDERS:
                tag = "[enabled]" if p in enabled else "[not enabled]"
                desc = f"{tag} {desc}".strip()
            prov_items.append((p, desc))
        provider = flowy_picker.autocomplete(
            f"{role} provider",
            prov_items,
            current=cur_prov,
            allow_custom=False,
            hint=ROLE_NOTES.get(role, ""),
        )
        if provider is None:
            continue
        if provider == "none":
            apply_role_update(roles, defaults, role, "none", "")
            roles[role].pop("models", None)
            flowy_picker.print_done(role, "none (disabled)")
            continue

        cur_model = roles[role].get("model", "") if provider == cur_prov else ""
        model_items, default_model = _role_model_items(role, provider, accounts, catalogs)
        hint = ROLE_MODEL_HINTS.get((provider, role), "Type to filter models or enter any custom model ID")
        model = flowy_picker.autocomplete(
            f"{role} model ({provider})",
            model_items,
            current=cur_model or default_model,
            allow_custom=True,
            hint=hint,
            validator=lambda v: flowy_models.model_id(v, f"agents.{role}.model", allow_empty=True),
        )
        if model is None:
            continue
        apply_role_update(roles, defaults, role, provider, model)
        if role not in ("judge", "spec_lint", "stats"):
            efforts = ["", "low", "medium", "high"]
            if provider in ("codex", "agy"):
                efforts.append("xhigh")
            cur_eff = roles[role].get("effort") or ""
            if cur_eff not in efforts and isinstance(cur_eff, str) and cur_eff.isprintable():
                efforts.append(cur_eff)
            idx = flowy_picker.pick(
                f"{role} effort",
                ["default", *efforts[1:]],
                cursor=efforts.index(cur_eff) if cur_eff in efforts else 0,
            )
            if efforts[idx]:
                roles[role]["effort"] = efforts[idx]
            else:
                roles[role].pop("effort", None)

        # Configure fallback models for other enabled providers (used when resuming after usage limit)
        other_providers = [p for p in enabled_list if p != provider and p in permitted]
        if other_providers:
            models_map = dict(roles[role].get("models") or {})
            if model:
                models_map[provider] = model
            for other in other_providers:
                other_items, other_default = _role_model_items(role, other, accounts, catalogs)
                cur_other = models_map.get(other) or other_default
                other_model = flowy_picker.autocomplete(
                    f"{role} fallback model for {other}",
                    other_items,
                    current=cur_other,
                    allow_custom=True,
                    hint=f"Used if {provider} runs out of usage and {other} resumes this role",
                    validator=lambda v, _o=other: flowy_models.model_id(v, f"agents.{role}.models.{_o}", allow_empty=True),
                )
                if other_model is not None:
                    if other_model:
                        models_map[other] = other_model
                    else:
                        models_map.pop(other, None)
            if models_map:
                roles[role]["models"] = models_map
        eff_disp = f" [{roles[role]['effort']}]" if roles[role].get("effort") else ""
        flowy_picker.print_done(role, f"{provider} / {roles[role].get('model') or 'profile default'}{eff_disp}")
    return follow_code_reviewer(roles, verifier_implicit and not edited & {"verifier"})


def interactive_init_wizard(o, saved_accounts, saved_agents, overrides):
    """Pleasant inline shell wizard for `flowy init`."""
    flowy_picker.print_banner(
        "flowy init",
        "Global setup & update",
        note="Global settings apply to all workspaces and are overwritten by workspace configuration (flowy.yaml).",
    )

    # Step 1: Detect & enable global agents
    flowy_picker.print_step(1, 4, "Agents & Accounts")
    statuses = flowy_picker.run_with_spinner(
        "Scanning installed agents (claude, codex, agy) and logins...",
        lambda: flowy_accounts.scan(known_accounts(saved_accounts, overrides), HOME),
    )
    accounts = pick_global_agents(saved_accounts, overrides, statuses)
    flowy_picker.print_info("")

    # Step 2: Global workflow roles with provider & model autocomplete
    flowy_picker.print_step(2, 4, "Global Workflow Roles (agents.json)")
    catalog_targets = {p: paths for p, paths in accounts.items() if p != "claude" and paths}
    catalogs = (
        flowy_picker.run_with_spinner(
            "Fetching model catalogs for autocomplete...",
            lambda: flowy_models.catalogs(catalog_targets, HOME),
        )
        if catalog_targets
        else {}
    )
    agents = pick_global_roles(saved_agents, accounts, catalogs)
    flowy_picker.print_info("")

    # Step 3: Skills, hooks & shell completion
    flowy_picker.print_step(3, 4, "Skills, Hooks & Shell")
    provider_keys = list(flowy_accounts.PROVIDERS.keys())
    skill_labels = []
    default_checked = []
    for idx, provider in enumerate(provider_keys):
        label = flowy_accounts.PROVIDERS[provider][0]
        links, todo, clash = skill_links_for_providers([provider], accounts, statuses)
        detail = f"{len(todo)} link(s) to create" if todo else f"up to date ({len(links)} links)"
        if clash:
            detail += f", {len(clash)} blocked"
        skill_labels.append(f"{label} ({provider}) — {detail}")
        if provider in accounts:
            default_checked.append(idx)
    chosen_indices = flowy_picker.pick(
        "Install Flowy skills for selected agents",
        skill_labels,
        checked=default_checked,
    )
    skill_providers = [provider_keys[i] for i in chosen_indices]
    flowy_picker.print_done("Skills target agents", ", ".join(skill_providers) or "none")

    want_hooks_default = "claude" in skill_providers or "claude" in accounts
    _, _, hooks_changed = claude_settings_plan(SETTINGS)
    if want_hooks_default:
        install_hooks = flowy_picker.confirm_toggle(
            "Install Claude Code hooks & permissions (~/.claude/settings.json)?",
            default=True,
            hint="Already set up" if not hooks_changed else "Adds read-guard, fresh-guard, stop-guard, cost and board-state hooks and engine path",
        )
        flowy_picker.print_done("Claude hooks", "enabled" if install_hooks else "skipped")
    else:
        install_hooks = False

    rc = completion_pending()
    want_comp = False
    if rc:
        want_comp = o.zsh_completion or flowy_picker.confirm_toggle(
            f"Add zsh completion to {tilde(rc)}?",
            default=False,
        )
        flowy_picker.print_done("Zsh completion", "enabled" if want_comp else "skipped")
    flowy_picker.print_info("")

    # Step 4: Review & Apply
    flowy_picker.print_step(4, 4, "Review & Apply")
    _, todo, clash = skill_links_for_providers(skill_providers, accounts, statuses)
    account_path = flowy_accounts.account_path(HOME)
    agents_file = flowy_agents.agents_path(HOME)
    flowy_picker.print_info(f"Global accounts ({tilde(account_path)}): {', '.join(accounts) or 'none'}")
    flowy_picker.print_info(f"Global workflow roles ({tilde(agents_file)}): {len(agents)} roles configured")
    flowy_picker.print_info(f"Skill links: {len(todo)} to create for {', '.join(skill_providers) or 'none'}")
    if clash:
        flowy_picker.print_warn(f"{len(clash)} link(s) blocked by existing real files: {', '.join(map(str, clash))}")
    if install_hooks:
        flowy_picker.print_info(f"Claude hooks ({tilde(SETTINGS)}): {'update' if hooks_changed else 'already set up'}")
    flowy_picker.print_info(flowy_picker.dim("Reminder: workspace flowy.yaml overrides these global defaults."))

    if not flowy_picker.confirm_toggle("Apply these changes?", default=True):
        flowy_picker.print_footer("Cancelled. No changes were written.")
        return 1

    try:
        logs = apply_init_plan(
            accounts=accounts,
            saved_accounts=saved_accounts,
            agents=agents,
            saved_agents=saved_agents,
            skill_providers=skill_providers,
            statuses=statuses,
            install_hooks=install_hooks,
            install_zsh_completion=want_comp,
        )
    except (OSError, ValueError) as err:
        print(f"flowy: {err}", file=sys.stderr)
        return 1
    for line in logs:
        flowy_picker.print_info(line.strip())
    flowy_picker.print_footer(f"Done! Next: `flowy doctor` or `flowy workspace add` in a service repo.")
    return 0


def cmd_init(o):
    account_path = flowy_accounts.account_path(HOME)
    agents_file = flowy_agents.agents_path(HOME)
    try:
        saved = flowy_accounts.load_accounts(account_path, HOME)
        saved_agents = flowy_agents.load_agents(agents_file)
        overrides = account_flags(o)
    except (OSError, ValueError) as err:
        print(f"flowy: {account_path}: {err}", file=sys.stderr)
        return 2
    if getattr(o, "agterm", False):
        if o.skills_for or o.agent_role or o.zsh_completion:
            print("flowy: use --agterm separately from regular init options", file=sys.stderr)
            return 2
        profiles = overrides or saved or {p: ["default"] for p in flowy_accounts.PROVIDERS
                                          if flowy_accounts.executable_for(p)}
        lines, failed = flowy_agterm.integration(FL, HOME, profiles, apply=o.yes)
        for line in lines:
            print(line)
        if not o.yes:
            print("Preview only. Repeat with --yes to install missing agterm integrations.")
        return int(failed)
    if TTY and not o.yes:
        try:
            return interactive_init_wizard(o, saved, saved_agents, overrides)
        except (EOFError, KeyboardInterrupt):
            print()
            flowy_picker.print_footer("Cancelled. No changes were written.")
            return 1

    print(f"flowy engine: {FL}")
    statuses = flowy_accounts.scan(known_accounts(saved, overrides), HOME)
    flowy_accounts.report_inventory(statuses, HOME)
    print("Note: global agent accounts and role settings are overwritten by workspace configuration (flowy.yaml).")
    accounts = {p: paths for p, paths in {**saved, **overrides}.items() if paths}
    accounts_changed = accounts != saved
    if accounts_changed:
        print(f"- save global agent account order to {tilde(account_path)}")

    agents = None
    role_flags = getattr(o, "agent_role", None) or []
    if role_flags:
        defaults = flowy_agents.default_roles()
        saved_layer = normalized_layer(saved_agents)
        verifier_implicit = implicit_verifier(saved_agents, {entry.partition(":")[0] for entry in role_flags})
        agents = {role: {**settings, **(saved_layer.get(role) or {})} for role, settings in defaults.items()}
        for extra, settings in saved_layer.items():
            if extra not in agents:
                agents[extra] = dict(settings)
        for entry in role_flags:
            role, separator, spec = entry.partition(":")
            provider, model_separator, model = spec.partition(":")
            if not separator or not provider:
                print("flowy: --agent-role expects role:provider[:model]", file=sys.stderr)
                return 2
            try:
                apply_role_update(agents, defaults, role, provider, model if model_separator else None)
            except ValueError as err:
                print(f"flowy: {err}", file=sys.stderr)
                return 2
    if agents is not None:
        follow_code_reviewer(agents, verifier_implicit)
    agents_changed = agents is not None and agents != saved_agents
    if agents_changed:
        print(f"- save global workflow role settings to {tilde(agents_file)}")

    skills_for = getattr(o, "skills_for", None)
    if skills_for:
        invalid = [p for p in skills_for if p not in flowy_accounts.PROVIDERS]
        if invalid:
            print(f"flowy: unknown --skills-for provider(s): {', '.join(invalid)}", file=sys.stderr)
            return 2
        skill_providers = list(dict.fromkeys(skills_for))
    elif accounts:
        skill_providers = list(accounts.keys())
    else:
        # Backward-compatible default for non-interactive `flowy init --yes` with no accounts configured yet
        skill_providers = ["claude"] + [
            p for p in ("codex", "agy")
            if any(k == p and st != "CLI not installed" for (k, _), st in statuses.items())
        ]

    _, todo, clash = skill_links_for_providers(skill_providers, accounts, statuses)
    stale = stale_agent_links(skill_providers, accounts, statuses)
    install_hooks = "claude" in skill_providers or "claude" in accounts or not accounts
    _, _, changed = claude_settings_plan(SETTINGS) if install_hooks else ({}, {}, False)

    print(f"- skills target agents: {', '.join(skill_providers) or 'none'}")
    print(f"- links to create: {len(todo)}" + (f" ({len(clash)} blocked by real files: " + ", ".join(map(str, clash)) + ")" if clash else ""))
    if stale:
        print(f"- dangling agent links to remove: {len(stale)} ({', '.join(tilde(s) for s in stale)})")
    if install_hooks:
        print(f"- {SETTINGS}: " + ("add the flowy hooks (read guard, fresh guard, cost) and the engine to additionalDirectories" if changed else "already set up"))
    rc = completion_pending()
    want_comp = False
    if rc:
        print(f"- {rc}: zsh completion for flowy is not set up (optional)")
    if not todo and not stale and not changed and not rc and not accounts_changed and not agents_changed:
        print("Nothing to do.")
        return 0
    if (todo or stale or changed or accounts_changed or agents_changed) and not confirm("Apply?", o.yes):
        return 1
    if rc:
        want_comp = o.zsh_completion or confirm(f"Add zsh completion to {tilde(rc)}?", o.yes, default=False)
    try:
        logs = apply_init_plan(
            accounts=accounts,
            saved_accounts=saved,
            agents=agents,
            saved_agents=saved_agents,
            skill_providers=skill_providers,
            statuses=statuses,
            install_hooks=install_hooks,
            install_zsh_completion=want_comp,
        )
    except (OSError, ValueError) as err:
        print(f"flowy: {err}", file=sys.stderr)
        return 1
    for line in logs:
        print(line)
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


LOCAL_IGNORES = ("**/state.local.json", "flowy.local.yaml", "**/.run/", "**/inbox/", "**/outcome/",
                 "**/validate/logs/", "**/visual/", "**/cost/*.json", "*.lock", "*.tmp")
LOCAL_PROBES = ("features/f/state.local.json", "flowy.local.yaml", "features/f/.run/x",
                "features/f/tasks/1/.run/x", "features/f/inbox/x", "features/f/outcome/x",
                "features/f/tasks/1/validate/logs/x", "features/f/tasks/1/visual/x", "features/f/cost/x.json",
                "features/f/tasks/1/cost/x.json", "features/f/.state.lock", "features/f/coordinator.lock",
                "features/f/state.json.tmp")


def missing_ignore_lines(text):
    return []


def in_git(ws_dir):
    return False


def add_ignore_lines(ws_dir, lines):
    return None


def local_file_problems(ws_dir):
    return []


def cmd_workspace_add(o):
    if getattr(o, 'path', None):
        return cmd_workspace_add_path(o)
    top = run("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=o.repo or None)
    if not top:
        sys.exit("flowy: run this inside the service repo, or pass --repo <path>")
    repo = pathlib.Path(top).parent.resolve()
    pretty = TTY and not o.yes and sys.stdout.isatty()
    if pretty:
        flowy_picker.print_banner(
            "flowy workspace add",
            f"Create workspace for {repo.name}",
            note="Workspace settings override global defaults (~/.config/flowy/).",
        )
        flowy_picker.print_step(1, 4, "Workspace & Repository")
        flowy_picker.print_info(f"Service repo: {flowy_picker.bold(str(repo))}")
    else:
        print(f"Service repo: {repo}")
    for taken, taken_dir in sorted(flowy_config.workspaces(WSROOT).items()):
        y = taken_dir / "flowy.yaml"
        try:
            r = flowy_config.workspace_repo(taken_dir)
        except flowy_config.ConfigError:
            continue
        if r is not None and r == repo:
            sys.exit(f"flowy: {repo} already has the workspace {taken} ({y})")
    a = {"repo": tilde(repo)}
    try:
        a["name"] = o.name or ask("Workspace name", repo.name, o.yes)
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", a["name"]):
            sys.exit("flowy: the name may use a-z, 0-9, '.', '_' and '-'")
        try:
            new_dir = flowy_config.new_workspace_dir(a["name"], WSROOT)
        except flowy_config.ConfigError as err:
            sys.exit(f"flowy: {err}")

        if pretty:
            flowy_picker.print_info("")
            flowy_picker.print_step(2, 4, "Agents, Roles & Models")
        try:
            a["agent_accounts"] = choose_workspace_accounts(o, {})
            a["agents"] = workspace_roles(o, {}, new=True, accounts=a["agent_accounts"])
        except (OSError, ValueError) as err:
            print(f"flowy: agent setup: {err}", file=sys.stderr)
            return 2

        if pretty:
            flowy_picker.print_info("")
            flowy_picker.print_step(3, 4, "Git, Trackers & Budget")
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
        stack_msg = f"Detected stack: {a['commands'].get('stack') or 'none (edit commands in flowy.yaml)'}"
        if pretty:
            flowy_picker.print_info(stack_msg)
        else:
            print(stack_msg)

        a["budget"] = o.budget or ask("Default budget per feature, USD", "15", o.yes)

        text = render_yaml(a)
        d = new_dir
        if pretty:
            flowy_picker.print_info("")
            flowy_picker.print_step(4, 4, "Review & Create")
        print(f"\n--- {d / 'flowy.yaml'} ---\n{text}")
        if o.print_only:
            return 0
        if not confirm("Create this workspace?", o.yes):
            if pretty:
                flowy_picker.print_footer("Cancelled. No workspace was created.")
            return 1
    except (EOFError, KeyboardInterrupt):
        if pretty:
            print()
            flowy_picker.print_footer("Cancelled. No workspace was created.")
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
    done_msg = f"Created {tilde(d)}. Check any TODO lines in flowy.yaml, then run `flowy doctor` and /flowy-feature in {repo.name}."
    if pretty:
        flowy_picker.print_footer(done_msg)
    else:
        print(f"Created {d}. Check the TODO lines in flowy.yaml, then run `flowy doctor` and /flowy-feature in {repo.name}.")
    return 0


IGNORE_COMMENTS = (
    "# local files of a feature folder (docs/config.md, Shared and local files): machine values, the repo path",
    "# of this device, coordinator inbox and outcomes, screenshots, locks and temporary files",
)
LOCAL_IGNORES = ("**/state.local.json", "flowy.local.yaml", "**/.run/", "**/inbox/", "**/outcome/",
                 "**/validate/logs/", "**/visual/", "**/cost/*.json", "*.lock", "*.tmp")
LOCAL_PROBES = (
    "features/f/state.local.json", "flowy.local.yaml", "features/f/.run/x", "features/f/tasks/1/.run/x",
    "features/f/inbox/x", "features/f/outcome/x", "features/f/tasks/1/validate/logs/x",
    "features/f/tasks/1/visual/x", "features/f/cost/x.json", "features/f/tasks/1/cost/x.json",
    "features/f/.state.lock", "features/f/coordinator.lock", "features/f/state.json.tmp",
)


def missing_ignore_lines(text):
    have = {line.strip() for line in text.splitlines()}
    out = []
    for line in (FL / "examples/workspace.gitignore").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and line not in have:
            out.append(line)
    return out


def in_git(ws_dir):
    try:
        r = subprocess.run(["git", "-C", str(ws_dir), "rev-parse", "--is-inside-work-tree"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and r.stdout.strip() == "true"


def add_ignore_lines(ws_dir, lines):
    gi = pathlib.Path(ws_dir) / ".gitignore"
    text = gi.read_text() if gi.is_file() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    text += "\n".join([*IGNORE_COMMENTS, *lines]) + "\n"
    tmp = gi.with_name(".gitignore.tmp")
    tmp.write_text(text)
    os.replace(tmp, gi)


def local_file_problems(ws_dir):
    if not in_git(ws_dir):
        return []
    bad = []
    try:
        args = ["git", "-C", str(ws_dir), "ls-files", "-z", "-c", "-i"]
        for pat in LOCAL_IGNORES:
            args += ["-x", pat]
        r = subprocess.run(args, capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise OSError((r.stderr.strip().splitlines() or ["git ls-files failed"])[0])
        for path in [x for x in r.stdout.split("\0") if x]:
            bad.append((f"local file tracked: {path}", f"git rm --cached {path}, then commit"))
        r = subprocess.run(["git", "-C", str(ws_dir), "check-ignore", "--no-index", "--stdin", "-z"],
                           input="\0".join(LOCAL_PROBES) + "\0", capture_output=True, text=True, timeout=30)
        if r.returncode not in (0, 1):
            raise OSError((r.stderr.strip().splitlines() or ["git check-ignore failed"])[0])
        ignored = {x for x in r.stdout.split("\0") if x}
        notign = [p for p in LOCAL_PROBES if p not in ignored]
        if notign:
            bad.append((f".gitignore does not ignore local files ({', '.join(notign)})",
                        "flowy workspace update <name>"))
    except (OSError, subprocess.SubprocessError) as err:
        return [(f"local files not checked: {err}", "check the git repo of the workspace")]
    return bad


def workspace_updates(o, cfg):
    changes = {}
    pretty = TTY and not o.yes and sys.stdout.isatty()
    if pretty:
        flowy_picker.print_step(1, 3, "Agents, Roles & Models")
    current = flowy_accounts.normalize_accounts(cfg.get("agent_accounts", {}), HOME)
    accounts = choose_workspace_accounts(o, current)
    if accounts != current:
        changes["agent_accounts"] = {p: list(map(tilde, paths)) for p, paths in accounts.items()} or None
    current_roles = cfg.get("agents") or {}
    roles = workspace_roles(o, current_roles, accounts=accounts)
    for role in ROLE_PROVIDERS:
        if role in current_roles and role not in roles:
            changes[f"agents.{role}"] = None
            continue
        proposed, saved = roles.get(role, {}), current_roles.get(role) or {}
        for field in ROLE_FIELDS:
            if proposed.get(field) != saved.get(field):
                changes[f"agents.{role}.{field}"] = proposed.get(field)

    if pretty:
        flowy_picker.print_info("")
        flowy_picker.print_step(2, 3, "Git, Trackers & Budget")

    def value(path, default=""):
        node = cfg
        for key in path.split("."):
            node = node.get(key) if isinstance(node, dict) else None
        return default if node is None else node

    def edit(path, question, flag, *, clear=False):
        old = str(value(path))
        supplied = getattr(o, flag)
        new = supplied if supplied is not None else ask(question, old, o.yes)
        if new != old:
            changes[path] = None if clear and new in ("", "-") else new

    edit("github.repo", "GitHub repo (owner/name, - to clear)", "github", clear=True)
    token = str(value("github.token_cmd"))
    gh_account = token.removeprefix("gh auth token -u ") if token.startswith("gh auth token -u ") else ""
    new_gh_account = o.gh_account if o.gh_account is not None else ask(
        "gh account (- to use the active account)", gh_account, o.yes)
    if new_gh_account != gh_account or o.gh_account == "":
        changes["github.token_cmd"] = f"gh auth token -u {new_gh_account}" if new_gh_account not in ("", "-") else None
    trackers = {}
    for tracker in value("trackers", []):
        if tracker.get("type") == "jira":
            site = f"@{tracker['site']}" if tracker.get("site") else ""
            trackers[f"jira:{tracker['project']}{site}"] = tracker
        elif tracker.get("type") == "github":
            trackers[f"github:{tracker['repo']}" if tracker.get("repo") else "github"] = tracker
    current_trackers = ",".join(trackers) or "none"
    specs = o.tracker or ask(
        "Trackers, comma-separated (jira:<PROJECT>[@site] | github | none)", current_trackers, o.yes).split(",")
    specs = [spec.strip() for spec in specs if spec.strip()]
    if specs != current_trackers.split(","):
        # A tracker that stays selected retains its matching rules and other settings.
        changes["trackers"] = [t for spec in specs if (t := trackers.get(spec) or parse_tracker(spec))]

    edit("git.base", "PR base branch", "base")
    edit("git.integration", "Integration branch (- for none)", "integration", clear=True)
    edit("git.branch", "Branch pattern", "branch")

    budget = str(value("budget.default_usd", 15))
    new_budget = o.budget if o.budget is not None else ask("Default budget per feature, USD", budget, o.yes)
    if new_budget != budget:
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", new_budget):
            raise ValueError("--budget expects a dollar amount")
        changes["budget.default_usd"] = float(new_budget) if "." in new_budget else int(new_budget)

    return changes


def commit_workspace(path, original, expression, patch, migrate):
    """One commit under the config lock: verify the reviewed snapshot, stage the migration and the
    edits on a copy, rename the copy over the file."""
    with flowy_config._locked(path, 5.0, False):
        if path.read_text() != original:
            raise ValueError("configuration changed during setup; rerun the update")
        mode = path.stat().st_mode & 0o777
        out = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=f".{path.name}.", suffix=".stage",
                                          delete=False)
        staged = pathlib.Path(out.name)
        try:
            with out:
                out.write(original)
            staged.chmod(mode)
            if migrate:
                flowy_config.migrate_engine(staged)
            if expression:
                subprocess.run(["yq", "-i", expression, str(staged)], text=True, capture_output=True, check=True,
                               env={**os.environ, "FLOWY_WORKSPACE_PATCH": patch})
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)
            pathlib.Path(str(staged) + ".lock").unlink(missing_ok=True)


def cmd_workspace_update(o):
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", o.name):
        print("flowy: invalid workspace name", file=sys.stderr)
        return 2
    try:
        path = (flowy_config.workspace_dir(o.name, WSROOT) / "flowy.yaml").resolve()
    except flowy_config.ConfigError as err:
        print(f"flowy: {err}", file=sys.stderr)
        return 2
    if not path.is_file():
        print(f"flowy: no workspace {o.name}", file=sys.stderr)
        return 2
    pretty = TTY and not o.yes and sys.stdout.isatty()
    if pretty:
        flowy_picker.print_banner(
            "flowy workspace update",
            f"Workspace {o.name} ({tilde(path)})",
            note="Workspace settings override global defaults (~/.config/flowy/).",
        )
    else:
        print(f"Workspace {o.name} ({tilde(path)})")
    try:
        original = path.read_text()
        raw = run("yq", "-o=json", ".", str(path))
        cfg = json.loads(raw)
        if not isinstance(cfg, dict):
            raise ValueError("expected a workspace configuration object")
        try:
            note = flowy_config.migrate_engine(path, dry_run=True)
        except flowy_config.ConfigError as err:
            print(f"flowy: {err}", file=sys.stderr)
            return 1
        if note:
            print(f"Planned: {note}")
        ws = path.parent
        gi = ws / ".gitignore"
        missing = (missing_ignore_lines(gi.read_text() if gi.is_file() else "")
                   if (gi.is_file() or in_git(ws)) else [])
        if missing:
            print("Planned: add to .gitignore: " + ", ".join(missing))
        changes = workspace_updates(o, cfg)
        if not changes:
            if o.print_only:
                print(original)
                return 0
            if not note and not missing:
                if pretty:
                    flowy_picker.print_footer("Nothing to update.")
                else:
                    print("Nothing to update.")
                return 0
            if not confirm("Update this workspace?", o.yes):
                if pretty:
                    flowy_picker.print_footer("Cancelled. No changes were written.")
                return 1
            if note:
                commit_workspace(path, original, None, None, True)
            if missing:
                add_ignore_lines(ws, missing)
            if pretty:
                flowy_picker.print_footer(f"Updated {tilde(path)}.")
            else:
                print(f"Updated {tilde(path)}.")
            return 0
        patch = json.dumps(changes)
        expression = " | ".join(
            f"del(.{key})" if new is None else f'.{key} = (strenv(FLOWY_WORKSPACE_PATCH) | from_json | .["{key}"])'
            for key, new in changes.items()
        )
        plan = subprocess.run(["yq", expression, str(path)], text=True, capture_output=True, check=True,
                              env={**os.environ, "FLOWY_WORKSPACE_PATCH": patch}).stdout
        if pretty:
            flowy_picker.print_info("")
            flowy_picker.print_step(3, 3, "Review & Apply")
        print(f"\n--- {path} ---\n{plan}")
        if o.print_only:
            return 0
        if not confirm("Update this workspace?", o.yes):
            if pretty:
                flowy_picker.print_footer("Cancelled. No changes were written.")
            return 1
        commit_workspace(path, original, expression, patch, bool(note))
        if missing:
            add_ignore_lines(ws, missing)
    except (EOFError, KeyboardInterrupt):
        if pretty:
            print()
            flowy_picker.print_footer("Cancelled. No changes were written.")
        return 1
    except flowy_config.ConfigError as err:
        print(f"flowy: {err}", file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.CalledProcessError) as err:
        print(f"flowy: {path}: {err}", file=sys.stderr)
        return 2
    if pretty:
        flowy_picker.print_footer(f"Updated {tilde(path)}.")
    else:
        print(f"Updated {tilde(path)}.")
    return 0


def cmd_workspace_accounts(o):
    path = pathlib.Path(o.path)
    try:
        cfg = json.loads(run("yq", "-o=json", ".", str(path)))
        if not isinstance(cfg, dict):
            raise ValueError("expected a workspace configuration object")
        accounts = flowy_accounts.workspace_accounts(cfg, HOME)
    except (OSError, ValueError) as err:
        print(f"flowy: agent accounts: {err}", file=sys.stderr)
        return 2
    print(json.dumps(accounts, indent=2))
    return 0


def cmd_workspace_agents(o):
    path = pathlib.Path(o.path)
    try:
        cfg = json.loads(run("yq", "-o=json", ".", str(path)))
        if not isinstance(cfg, dict):
            raise ValueError("expected a workspace configuration object")
        global_roles = flowy_agents.load_agents(flowy_agents.agents_path(HOME))
        eff_accounts = flowy_accounts.workspace_accounts(cfg, HOME)
        allowed = [p for p in flowy_accounts.PROVIDERS if eff_accounts.get(p)]
        roles = flowy_agents.effective_roles(cfg.get("agents") or {}, global_roles, allowed_providers=allowed or None)
        roles, _ = flowy_agents.override_roles(
            roles, os.environ.get("FLOWY_AGENT"), flowy_agents.planner_selector(), eff_accounts)
    except (OSError, ValueError) as err:
        print(f"flowy: agents: {err}", file=sys.stderr)
        return 2
    print(json.dumps(roles, indent=2))
    return 0


def cmd_workspace_role(o):
    path = pathlib.Path(o.path)
    try:
        cfg = json.loads(run("yq", "-o=json", ".", str(path)))
        if not isinstance(cfg, dict):
            raise ValueError("expected a workspace configuration object")
        if getattr(o, "claude_family", False):
            ws_agents = cfg.get("agents")
            if ws_agents is not None and not isinstance(ws_agents, dict):
                raise ValueError(f"agents must be a mapping of workflow roles in {path}")
            for name, settings in (ws_agents or {}).items():
                if not isinstance(settings, dict):
                    raise ValueError(f"agents.{name} must be a mapping of role settings in {path}")
        global_roles = flowy_agents.load_agents(flowy_agents.agents_path(HOME))
        eff_accounts = flowy_accounts.workspace_accounts(cfg, HOME)
        allowed = [p for p in flowy_accounts.PROVIDERS if eff_accounts.get(p)]
        roles = flowy_agents.effective_roles(cfg.get("agents") or {}, global_roles, allowed_providers=allowed or None)
        roles, _ = flowy_agents.override_roles(
            roles, os.environ.get("FLOWY_AGENT"), flowy_agents.planner_selector(), eff_accounts)
        value = flowy_agents.resolve_key(roles, o.key)
    except (OSError, ValueError) as err:
        print(f"flowy: {err}", file=sys.stderr)
        return 2
    if getattr(o, "claude_family", False):
        if not isinstance(value, dict) or value.get("provider") == "none":
            return 0
        try:
            if "models" in value:
                if not isinstance(value["models"], dict):
                    raise ValueError(f"{o.key}.models must be a mapping of provider names to model IDs")
                for prov, mod in value["models"].items():
                    flowy_models.model_id(mod, f"{o.key}.models.{prov}", allow_empty=True)
            if "model" in value:
                flowy_models.model_id(value["model"], f"{o.key}.model", allow_empty=True)
        except ValueError as err:
            print(f"flowy: {err} in {path}", file=sys.stderr)
            return 2
        model = value.get("model") if value.get("provider") == "claude" else (value.get("models") or {}).get("claude")
        if not model:
            return 0
        low = model.lower()
        for family in ("opus", "sonnet", "haiku", "fable"):
            if family in low:
                print(family)
                return 0
        print(f"flowy: {o.key}: claude model '{model}' has no opus, sonnet, haiku or fable family", file=sys.stderr)
        return 0
    if value is None:
        print(f"flowy: {o.key} not set in {path} or global agents.json", file=sys.stderr)
        return 2
    print(json.dumps(value) if isinstance(value, (dict, list)) else value)
    return 0


def cookbook_lines():
    """One `cookbook <name>: active|inactive: <reason>` line per cookbook."""
    env = dict(os.environ)
    env["HOME"] = str(HOME)
    env["PATH"] = env.get("PATH") or "/usr/bin:/bin"

    def ask(*cmd):
        """(exit code, stdout, stderr text without the flowy prefix) or (None, "", reason)."""
        try:
            r = subprocess.run([*script_argv(cmd[0]), *cmd[1:]], cwd=os.getcwd(), env=env, capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            return None, "", f"{pathlib.Path(cmd[0]).name} timed out"
        except Exception as err:  # noqa: BLE001 - doctor must never raise from cookbook probes
            return None, "", f"{pathlib.Path(cmd[0]).name} failed: {err}"
        err = (r.stderr or "").strip().splitlines()
        text = err[-1].strip() if err else ""
        for prefix in ("flowy-review:", "flowy:"):
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
        return r.returncode, (r.stdout or "").strip(), text

    flowy, review = str(FL / "bin" / "flowy"), str(FL / "bin" / "flowy-review")
    out = []
    try:
        rc, runtime, err = ask(flowy, "runtime")
        forced = (env.get("FLOWY_RUNTIME") or "").lower()
        if rc == 0 and runtime == "agterm":
            agterm = None
        elif rc != 0:
            agterm = err or "flowy runtime failed"
        elif not shutil.which("agtermctl", path=env["PATH"]):
            agterm = "agtermctl not on PATH"
        elif env.get("AGTERM_ENABLED") != "1":
            agterm = "AGTERM_ENABLED=1 not set"
        elif forced == "harness":
            agterm = "overridden by FLOWY_RUNTIME"
        else:
            agterm = "overridden by flowy.yaml runtime"
        out.append(("agterm", agterm))

        rc, engine, err = ask(review, "engine")
        if rc == 0 and engine == "revmux":
            revmux = None
        elif rc != 0:
            revmux = err or "flowy-review engine failed"
        elif not (env.get("FLOWY_REVMUX_BIN") or shutil.which("revmux", path=env["PATH"])):
            revmux = "revmux not on PATH"
        else:
            revmux = "overridden by review.engine: builtin"
        out.append(("revmux", revmux))

        rc, doc, err = ask(flowy, "doc-review")
        if rc == 0 and doc.startswith("annotate-document"):
            webrev = None
        elif agterm:
            webrev = "agterm inactive"
        else:
            webrev = err if rc != 0 and err else "annotate-document recipe not found"
        out.append(("webrev", webrev))
    except Exception as err:  # noqa: BLE001
        known = {n for n, _ in out}
        out += [(n, f"probe failed: {err}") for n in ("agterm", "revmux", "webrev") if n not in known]
    return [f"cookbook {n}: active" if why is None else f"cookbook {n}: inactive: {why}" for n, why in out]


WS_SETTING_SECTIONS = {"cleanup": {"cleanup.disposable"}, "board": set(), "tick": set(),
                       "planning": {"planning.rounds", "planning.reviewers", "planning.analysts",
                                    flowy_config.LEGACY_ENGINE}}


def settings_problems(data, where, sections=None):
    """[(label, hint)] for non-table keys and invalid table values of one settings file's data.

    With `sections` ({section: extra allowed paths}) only those top-level sections are looked at."""
    out = []
    table = flowy_config.KEYS
    for top, value in data.items():
        if sections is not None and top not in sections:
            continue
        if top in table and "." not in top:
            continue
        if top in table:
            out.append((top, f"a literal dotted key is ignored in {where}; nest it as sections"))
            continue
        if top in {k.split(".")[0] for k in table if "." in k} and not isinstance(value, dict):
            out.append((top, f"{top} must be a mapping, ignored in {where}"))
            continue
        if isinstance(value, dict) and any(k.startswith(top + ".") for k in table):
            for sub in value:
                path = f"{top}.{sub}"
                if path not in table and path not in (sections or {}).get(top, ()):
                    out.append((path, f"not a flowy setting, ignored in {where} (flowy config list shows the keys)"))
        else:
            out.append((top, f"not a flowy setting, ignored in {where} (flowy config list shows the keys)"))
    for key in table:
        try:
            flowy_config._stored(key, data, where)
        except flowy_config.ConfigError as err:
            out.append((key, str(err)))
    return out


def legacy_opus_orchestrator(layer):
    """Whether a raw roles layer sets an Opus claude `orchestrator` and no `planner`."""
    info = layer.get("orchestrator") if isinstance(layer, dict) and "planner" not in layer else None
    if not isinstance(info, dict):
        return False
    models = info.get("models") if isinstance(info.get("models"), dict) else {}
    model = (info.get("model") or models.get("claude")) if info.get("provider") == "claude" else models.get("claude")
    return isinstance(model, str) and "opus" in model.lower()


def cmd_doctor(o):
    pretty = sys.stdout.isatty()
    ok = True
    passed = 0
    failed = 0

    if pretty:
        flowy_picker.print_banner("flowy doctor", "Environment & configuration check")

    def section(title):
        if pretty:
            print(f"{flowy_picker.cyan('◆')}  {flowy_picker.bold(title)}")

    def note(text):
        if pretty:
            print(f"{flowy_picker.dim('│')}  {flowy_picker.dim('· ' + text)}")
        else:
            print(f"note {text}")

    def check(name, good, hint=""):
        nonlocal ok, passed, failed
        good = bool(good)
        ok &= good
        if good:
            passed += 1
        else:
            failed += 1
        if pretty:
            if good:
                print(f"{flowy_picker.dim('│')}  {flowy_picker.green('✓')}  {name}")
            else:
                suffix = f"  {flowy_picker.dim('—')} {flowy_picker.yellow(hint)}" if hint else ""
                print(f"{flowy_picker.dim('│')}  {flowy_picker.red('✗')}  {flowy_picker.red(name)}{suffix}")
        else:
            print(f"{'ok  ' if good else 'FAIL'} {name}" + ("" if good else f"  - {hint}"))

    section("Tools & Runtime")
    check("python >= 3.11", sys.version_info >= (3, 11), "install a newer python3")
    for b, hint in (("git", ""), ("yq", "brew install yq (mikefarah)"), ("jq", "brew install jq"),
                    ("gh", "brew install gh; gh auth login")):
        check(b, shutil.which(b), hint)
    account_path = flowy_accounts.account_path(HOME)
    try:
        global_accounts = flowy_accounts.load_accounts(account_path, HOME)
    except (OSError, ValueError) as err:
        check(f"agent account configuration {tilde(account_path)}", False, str(err))
        global_accounts = {}
    claude_enabled = "claude" in global_accounts or not global_accounts
    if claude_enabled:
        check("claude", shutil.which("claude"), "install Claude Code")
    else:
        for provider in global_accounts:
            check(f"{provider} CLI", flowy_accounts.executable_for(provider), f"install {provider}")
    has_agterm = bool(shutil.which("agtermctl")) and os.environ.get("AGTERM_ENABLED") == "1"
    forced = (os.environ.get("FLOWY_RUNTIME") or "").lower()
    if forced == "agterm":
        check("agtermctl on PATH", shutil.which("agtermctl"), "agterm: Help > Install Command Line Tool")
        check("inside agterm (AGTERM_ENABLED=1)", os.environ.get("AGTERM_ENABLED") == "1", "run flowy sessions in agterm")
    else:
        note(f"runtime: {'agterm companions' if has_agterm and forced != 'harness' else 'harness subagents (agterm not installed or not inside agterm); see docs/harness-mode.md'}")
    dirs = [os.environ.get("FLOWY_ANNOTATE")] if os.environ.get("FLOWY_ANNOTATE") else []
    dirs += [HOME / ".claude/skills/annotate-document", HOME / ".claude/skills/webrev"]
    ad = next((pathlib.Path(d) for d in dirs if (pathlib.Path(d) / "scripts/webrev.py").is_file()), None)
    if ad:
        note(f"plan review: annotate-document ({tilde(ad)}){'' if has_agterm else ', used only inside agterm'}")
    else:
        note("plan review: AskUserQuestion (install the agterm cookbook recipe annotate-document in"
             " ~/.claude/skills/annotate-document to annotate plans in a page)")
    for line in cookbook_lines():
        note(line)

    if pretty:
        print(flowy_picker.dim("│"))
    section("Global Setup, Skills & Hooks")
    agents_file = flowy_agents.agents_path(HOME)
    try:
        global_roles = flowy_agents.load_agents(agents_file)
    except (OSError, ValueError) as err:
        check(f"global workflow roles {tilde(agents_file)}", False, str(err))
        global_roles = {}
    else:
        if global_roles:
            global_problems = list(role_issues(global_roles))
            for field, hint in global_problems:
                check(f"[global] {field}", False, hint)
            if not global_problems:
                check(f"global workflow roles {tilde(agents_file)}", True)
            if legacy_opus_orchestrator(global_roles):
                note(f"WARNING {tilde(agents_file)}: orchestrator is an Opus model and no planner is set;"
                     " set planner (Opus) and an orchestrator (Sonnet)")
    gpath = flowy_config.global_path()
    try:
        gdata = flowy_config._read(gpath)
    except flowy_config.ConfigError as err:
        check(f"global settings ({tilde(gpath)})", False, str(err))
    else:
        gproblems = settings_problems(gdata, tilde(gpath))
        for label, hint in gproblems:
            check(f"global settings: {label}", False, hint)
        if not gproblems:
            check(f"global settings ({tilde(gpath)})", True)
    if claude_enabled:
        st = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
        cmds = json.dumps(st.get("hooks", {}))
        check("cost hook", "flowy-cost.py record" in cmds, "flowy init")
        check("read-guard hook", "flowy-read-guard.py" in cmds, "flowy init")
        check("fresh-guard hook", "flowy-fresh-guard.py" in cmds, "flowy init")
        check("stop-guard hook", "flowy-stop-guard.py" in cmds, "flowy init")
        check("skills linked", (HOME / ".claude/skills/flowy-feature").exists(), "flowy init")
        missing = []
        for profile in dict.fromkeys(["default"] + list(global_accounts.get("claude", []))):
            if profile != "default" and not pathlib.Path(profile).is_dir():
                continue
            root = flowy_skills.claude_root(HOME, profile)
            for source in sorted((FL / "agents").glob("*.md")):
                if flowy_skills.needs_link(source, root / "agents" / source.name):
                    missing.append(source.name)
        missing = list(dict.fromkeys(missing))
        check("agents linked", not missing, "flowy init" + (f" (not linked: {', '.join(missing)})" if missing else ""))
    else:
        for provider in global_accounts:
            profile = global_accounts[provider][0]
            expected = flowy_skills.skill_links(FL, [], HOME, provider, profile)
            linked = any(target.exists() for _, target in expected)
            check(f"{provider} skills linked", linked, "flowy init")

    if pretty:
        print(flowy_picker.dim("│"))
    section("Workspaces")
    wss = sorted(flowy_config.workspaces(WSROOT).items())
    for entry, message in flowy_config.registry_problems(WSROOT):
        check(f"workspace entry {entry}", False, message)
    check("at least one workspace", wss, "flowy workspace add (in a service repo)")
    workspace_accounts = {}
    for ws_name, ws_dir in wss:
        y = ws_dir / "flowy.yaml"
        cfg = json.loads(run("yq", "-o=json", ".", str(y)) or "{}")
        n = ws_name if ws_dir.name == ws_name else f"{ws_name} (entry {ws_dir.name})"  # entry name: workspace-name-ok
        try:
            workspace_accounts[n] = flowy_accounts.normalize_accounts(cfg.get("agent_accounts", {}), HOME)
        except (OSError, ValueError) as err:
            check(f"[{n}] agent_accounts in flowy.yaml", False, str(err))
        bad_local = False
        try:
            repo = flowy_config.workspace_repo(ws_dir, home=HOME)
        except flowy_config.ConfigError as err:
            check(f"[{n}] {getattr(err, 'file', None) or ws_dir / flowy_config.LOCAL_FILE}", False, str(err))
            repo = None
            bad_local = True
        if not bad_local:
            check(f"[{n}] repo {repo if repo else '(not set)'}", repo is not None and repo.is_dir(),
                  "fix repo: in flowy.yaml or flowy.local.yaml")
        local_found = local_file_problems(ws_dir)
        if in_git(ws_dir) and not local_found:
            check(f"[{n}] local files ignored", True)
        for label, hint in local_found:
            check(f"[{n}] {label}", False, hint.replace("<name>", ws_name))
        for label, hint in settings_problems(cfg, "flowy.yaml", WS_SETTING_SECTIONS):
            check(f"[{n}] {label}", False, hint)
        if cfg.get("design") is not None:
            design_found = flowy_design.problems(cfg["design"])
            for msg in design_found:
                check(f"[{n}] {msg}", False, "docs/config.md, Design")
            if not design_found:
                check(f"[{n}] design: {len(flowy_design.screen_names(cfg['design']))} screens", True)
        if "linked_workspaces" in cfg and cfg.get("linked_workspaces") not in (None, []):
            res = flowy_links.resolve_linked_workspaces(ws_dir, WSROOT, HOME, cfg=cfg)
            for d in res["diagnostics"]:
                target = d.get("workspace") or (f"#{d['index']}" if d.get("index") is not None else "config")
                check(f"[{n}] linked_workspaces ({target})", False, f"{d['message']}; {d['hint']}")
            if not res["diagnostics"] and res["links"]:
                check(f"[{n}] linked_workspaces ({len(res['links'])})", True)
            linked_repos = [l.get("repo") for l in res["links"] if l.get("repo")]
        else:
            linked_repos = []
        if repo is not None and cfg.get("commands") is not None:
            git_cfg = cfg.get("git")
            base = git_cfg.get("base") if isinstance(git_cfg, dict) and git_cfg.get("base") else "main"
            try:
                findings = flowy_wscmds.check(y, repo, linked_repos, base)
            except (flowy_links.YamlLoadError, OSError) as err:
                findings = []
                note(f"[{n}] workspace commands not checked: {err}")
            for level, key, problem, fix in findings:
                if level == "FAIL":
                    check(f"[{n}] commands.{key}", False, f"{problem} - {fix}")
                else:
                    note(f"[{n}] commands.{key}: {problem}")
            total = len(flowy_wscmds.entries_of(cfg["commands"]))
            if total and not any(f[0] == "FAIL" for f in findings):
                check(f"[{n}] workspace commands: {total} checked", True)
        if repo is not None:
            cmds = cfg.get("commands")
            unit = cmds.get("unit") if isinstance(cmds, dict) else None
            js = unit.get("json") if isinstance(unit, dict) else None
            if not (isinstance(js, str) and js.strip()):
                note(f"[{n}] commands.unit.json missing: red is not run, every task skips the red check")
        trust_problems = flowy_trust.problems(cfg)
        for setting, message in trust_problems:
            check(f"[{n}] {setting}", False, message)
        if not trust_problems and (cfg.get("trust") or {}).get("mode") == "enforce":
            note(f"[{n}] trust.mode: enforce is not applied yet (sandbox: #273)")
        configured_roles = cfg.get("agents", {})
        problems = list(role_issues(configured_roles))
        for field, hint in problems:
            check(f"[{n}] {field}", False, hint)
        ws_eff_accounts = flowy_accounts.effective_accounts(workspace_accounts.get(n, {}), global_accounts)
        ws_allowed = [p for p in flowy_accounts.PROVIDERS if ws_eff_accounts.get(p)]
        effective = flowy_agents.effective_roles(
            configured_roles if isinstance(configured_roles, dict) else {},
            global_roles,
            allowed_providers=ws_allowed or None,
        )
        _lead, _adv = effective["leader"], effective["advisor"]
        note(f"[{n}] leader: {_lead.get('provider')}/{_lead.get('model')}, "
             f"advisor: {_adv.get('provider')}/{_adv.get('model')}")
        if configured_roles and not problems:
            check(f"[{n}] workflow role settings", True)
        if legacy_opus_orchestrator(configured_roles):
            note(f"[{n}] WARNING {tilde(y)}: orchestrator is an Opus model and no planner is set;"
                 " set planner (Opus) and an orchestrator (Sonnet)")
        for provider in flowy_accounts.PROVIDERS:
            try:
                for phase in flowy_models.PHASES:
                    flowy_models.choices({**cfg, "agents": effective}, provider, phase)
            except (ValueError, AttributeError) as err:
                if not problems:
                    check(f"[{n}] {provider} resume models", False, str(err))
        provs = {v.get("provider") for v in effective.values()
                 if isinstance(v, dict) and isinstance(v.get("provider"), str)} if isinstance(effective, dict) else set()
        for provider in ("codex", "agy"):
            if provider in provs:
                check(f"[{n}] {provider} CLI", flowy_accounts.executable_for(provider),
                      f"install {provider}, or change the workflow role provider")
        if "jev" in provs:
            check(f"[{n}] TYPESAFE_API_KEY", os.environ.get("TYPESAFE_API_KEY"), "export TYPESAFE_API_KEY (console.typesafe.ai/keys), or use judge provider claude")
        if "openai" in provs:
            check(f"[{n}] OPENAI_API_KEY", os.environ.get("OPENAI_API_KEY"), "export OPENAI_API_KEY, or change the provider")
        try:
            rt = str(flowy_config.get("runtime", y.parent, ws_config=cfg)).lower()
        except flowy_config.ConfigError:
            rt = str(cfg.get("runtime") or "auto").lower()
        if rt == "agterm" and not forced:
            check(f"[{n}] runtime agterm: agtermctl + inside agterm", has_agterm, "run in agterm, or set runtime: auto|harness")
        runtime = forced or rt
        if (runtime == "harness" or runtime == "auto" and not has_agterm) and provs & {"codex", "agy", "openai"}:
            note(f"[{n}] harness uses its own reviewers; external workflow companions need agterm")
        review_cfg = cfg.get("review") if isinstance(cfg.get("review"), dict) else {}
        rev_engine = str(review_cfg.get("engine") or "auto").lower()
        has_revmux = bool(shutil.which("revmux"))
        if rev_engine == "revmux":
            check(f"[{n}] revmux CLI", has_revmux, "install revmux, or set review.engine: auto|builtin")
        elif rev_engine == "auto":
            note(f"[{n}] review engine: {'revmux (installed)' if has_revmux else 'builtin (revmux not on PATH)'}")
        rev_revmux = review_cfg.get("revmux") if isinstance(review_cfg.get("revmux"), dict) else {}
        if rev_revmux.get("fallback_model") is not None:
            try:
                flowy_review_gap.parse_fallback_model(rev_revmux.get("fallback_model"))
                fb_err = ""
            except ValueError as err:
                fb_err = str(err)
            check(f"[{n}] review.revmux.fallback_model", not fb_err, fb_err)
        for t in cfg.get("trackers") or []:
            if t.get("type") == "jira":
                note(f"[{n}] jira {t.get('project')}: needs the Atlassian MCP server in Claude Code (/mcp)")
        todo = "TODO" in y.read_text()
        check(f"[{n}] no TODO left in flowy.yaml", not todo, f"edit {y}")

    if pretty:
        print(flowy_picker.dim("│"))
    local_accounts = flowy_accounts.merge_accounts(global_accounts, *workspace_accounts.values())
    if has_agterm or forced == "agterm" or shutil.which("agtermctl"):
        section("Optional agterm integration")
        for line in flowy_agterm.diagnostics():
            note(line)
        lines, _ = flowy_agterm.integration(FL, HOME, local_accounts or {
            p: ["default"] for p in flowy_accounts.PROVIDERS if flowy_accounts.executable_for(p)})
        for line in lines:
            note(line)
        note("flowy init --agterm previews installation. Select workspace-only profiles with --<provider>-account.")
    section("Local Agent Accounts")
    if pretty:
        statuses = flowy_picker.run_with_spinner(
            "Scanning local agent accounts...",
            lambda: flowy_accounts.scan(local_accounts, HOME),
        )
        for (provider, path), status in statuses.items():
            label = flowy_accounts.PROVIDERS[provider][0]
            disp = flowy_accounts.display_profile(provider, path, HOME)
            styled = (
                flowy_picker.green(status) if status == flowy_accounts.SIGNED_IN
                else flowy_picker.dim(status) if status == "CLI not installed"
                else flowy_picker.yellow(status)
            )
            flowy_picker.print_info(f"{flowy_picker.bold(label)} ({disp}): {styled}")
    else:
        statuses = flowy_accounts.scan(local_accounts, HOME)
        flowy_accounts.report_inventory(statuses, HOME)
    for n, accounts in workspace_accounts.items():
        scope = "workspace" if any(accounts.values()) else "global"
        accounts = flowy_accounts.effective_accounts(accounts, global_accounts)
        if not any(accounts.values()):
            note(f"[{n}] no agent accounts selected")
        for provider, (label, *_) in flowy_accounts.PROVIDERS.items():
            for index, path in enumerate(accounts.get(provider, [])):
                role = f"Backup {label} {index}" if index else f"Primary {label}"
                status = statuses[provider, path]
                display = flowy_accounts.display_profile(provider, path, HOME)
                check(f"[{n}] {role} ({display}): {status} [{scope}]", status == flowy_accounts.SIGNED_IN,
                      "check the profile sign-in or edit agent_accounts in flowy.yaml")

    if pretty:
        print(flowy_picker.dim("│"))
    section("Version")
    root = flowy_version.ROOT()
    check("version", flowy_version.read_version_ok(root), "restore VERSION (MAJOR.MINOR.PATCH)")
    check("changelog", flowy_version.read_changelog_ok(root), "restore CHANGELOG.md")
    for line in flowy_version.doctor_notes(ok, root, flowy_version.state_path()):
        if pretty:
            flowy_picker.print_info(line)
        else:
            print(line)

    if pretty:
        total = passed + failed
        if ok:
            flowy_picker.print_footer(flowy_picker.green(f"All {total} checks passed."))
        else:
            print(flowy_picker.dim("│"))
            print(f"{flowy_picker.red('└')}  {flowy_picker.bold(flowy_picker.red(f'{failed} of {total} checks failed.'))}\n")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(prog="flowy")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("init"); p.add_argument("--yes", action="store_true")
    p.add_argument("--agterm", action="store_true", help="preview optional agterm hooks and skill links, apply with --yes")
    p.add_argument("--zsh-completion", action="store_true", help="add zsh completion to .zshrc without asking")
    p.add_argument("--agent-role", action="append", metavar="ROLE:PROVIDER[:MODEL]",
                   help="configure a global workflow role (repeatable)")
    p.add_argument("--skills-for", action="append", metavar="PROVIDER",
                   help="install skills for this agent provider: claude, codex, or agy (repeatable)")
    w = sp.add_parser("workspace-add")
    w.add_argument("--repo"); w.add_argument("--name")
    w.add_argument("--path", metavar="DIR", help="register the existing workspace dir DIR without a symlink")
    u = sp.add_parser("workspace-update")
    u.add_argument("name")
    for parser in (w, u):
        parser.add_argument("--yes", action="store_true")
        parser.add_argument("--github"); parser.add_argument("--gh-account")
        parser.add_argument("--tracker", action="append", help="jira:<PROJECT>[@site] | github[:owner/repo] | none (repeatable)")
        parser.add_argument("--base"); parser.add_argument("--integration"); parser.add_argument("--branch")
        parser.add_argument("--second-reviewer"); parser.add_argument("--second-model")
        parser.add_argument("--agent-role", action="append", metavar="ROLE:PROVIDER[:MODEL]",
                            help="configure a workflow role from agents (repeatable)")
        parser.add_argument("--implementer", help="provider:model for implementer and fixer, e.g. codex:gpt-5.5")
        parser.add_argument("--budget")
        parser.add_argument("--judge", help="claude | jev (TypeSafe Jev; needs TYPESAFE_API_KEY)")
        parser.add_argument("--print", dest="print_only", action="store_true", help="show the config, write nothing")
        parser.add_argument("--inherit-agent-accounts", action="store_true", help="use the global account order")
    for provider, (label, variable, *_) in flowy_accounts.PROVIDERS.items():
        flag = f"--{provider}-account"
        for parser in (p, w, u):
            parser.add_argument(flag, action="append", metavar="DIR",
                                help=f"{label} profile via {variable}, 'default' or 'none'. Repeat in primary-to-backup order.")
    sp.add_parser("workspace-accounts").add_argument("path")
    sp.add_parser("workspace-agents").add_argument("path")
    wr = sp.add_parser("workspace-role")
    wr.add_argument("path")
    wr.add_argument("key")
    wr.add_argument("--claude-family", action="store_true")
    sp.add_parser("doctor")
    o = ap.parse_args()
    sys.exit({"init": cmd_init, "workspace-add": cmd_workspace_add, "workspace-update": cmd_workspace_update,
              "workspace-accounts": cmd_workspace_accounts, "workspace-agents": cmd_workspace_agents,
              "workspace-role": cmd_workspace_role, "doctor": cmd_doctor}[o.cmd](o))


if __name__ == "__main__":
    main()
