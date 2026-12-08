"""Discover and verify local agent accounts without reading credential files."""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor


PROVIDERS = {
    "claude": ("Claude", "CLAUDE_CONFIG_DIR", ".claude-*", ("auth", "status", "--json")),
    "codex": ("Codex", "CODEX_HOME", ".codex-*", ("login", "status")),
    "agy": ("Agy", "HOME", ".agy-*", ("usage", "--json")),
}
PROFILE_OVERRIDES = {
    "claude": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
               "ANTHROPIC_PROFILE", "ANTHROPIC_BASE_URL", "ANTHROPIC_FEDERATION_RULE_ID",
               "ANTHROPIC_ORGANIZATION_ID", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
               "CLAUDE_CODE_USE_FOUNDRY"),
    "codex": ("CODEX_API_KEY", "OPENAI_API_KEY"),
    "agy": ("AGY_ADC_AUTH", "GEMINI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
            "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"),
}
SIGNED_IN = "signed in"


def account_path(home):
    base = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return base / "flowy" / "accounts.json"


def normalize(provider, value, home):
    if value == "default":
        return value
    if value.startswith("~/"):
        value = str(home / value[2:])
    path = pathlib.Path(value)
    if not path.is_absolute():
        raise ValueError(f"expected 'default' or an absolute account directory, got {value!r}")
    path = path.resolve()
    default_dir = home if provider == "agy" else home / f".{provider}"
    # Claude distinguishes an explicit ~/.claude from the implicit configuration.
    return "default" if provider != "claude" and path == default_dir.resolve() else str(path)


def load_accounts(path, home):
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    return normalize_accounts(data, home)


def normalize_accounts(accounts, home):
    if not isinstance(accounts, dict) or accounts.keys() - PROVIDERS.keys():
        raise ValueError("expected an object with claude, codex or agy account lists")
    for provider, paths in accounts.items():
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            raise ValueError(f"{provider} must be a list of account directories")
    return {p: list(dict.fromkeys(normalize(p, value, home) for value in accounts[p]))
            for p in PROVIDERS if p in accounts}


def merge_accounts(*registries):
    return {p: list(dict.fromkeys(path for registry in registries for path in registry.get(p, [])))
            for p in PROVIDERS if any(p in registry for registry in registries)}


def effective_accounts(workspace, global_accounts):
    return workspace if any(workspace.values()) else global_accounts


def workspace_accounts(config, home):
    workspace = normalize_accounts(config.get("agent_accounts", {}), home)
    if any(workspace.values()):
        return workspace
    return load_accounts(account_path(home), home)


def executable_for(provider):
    executable = shutil.which(os.environ.get(f"FLOWY_{provider.upper()}_BIN") or provider)
    return str(pathlib.Path(executable).absolute()) if executable else None


def account_environment(provider, profile, home):
    _, variable, _, _ = PROVIDERS[provider]
    env = os.environ.copy()
    if provider != "agy":
        env.pop(variable, None)
    env["HOME"] = str(home)
    if profile != "default":
        for key in PROFILE_OVERRIDES[provider]:
            env.pop(key, None)
        env[variable] = profile
    return env


def display_profile(provider, path, home):
    if path == "default":
        return {"claude": "~/.claude", "codex": "~/.codex", "agy": "~/.gemini/antigravity-cli"}[provider]
    return "~/" + path[len(str(home)) + 1:] if path.startswith(str(home) + "/") else path


def save_accounts(path, accounts):
    path.parent.mkdir(parents=True, exist_ok=True)
    out = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False)
    temporary = pathlib.Path(out.name)
    try:
        with out:
            json.dump({p: accounts[p] for p in PROVIDERS if p in accounts}, out, indent=2)
            out.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def discover(provider, home):
    _, variable, pattern, _ = PROVIDERS[provider]
    paths = ["default"]
    if provider != "agy" and (active := os.environ.get(variable)):
        paths.insert(0, normalize(provider, str(pathlib.Path(active).expanduser().resolve()), home))
    for path in sorted(home.glob(pattern)):
        if provider == "agy":
            exists = (path / ".gemini" / "antigravity-cli").is_dir()
        else:
            exists = path.is_dir()
        if exists:
            paths.append(normalize(provider, str(path), home))
    return list(dict.fromkeys(paths))


def probe(provider, profile, home):
    _, _, _, args = PROVIDERS[provider]
    executable = executable_for(provider)
    if not executable:
        return "CLI not installed"
    if profile != "default" and not pathlib.Path(profile).is_dir():
        return "profile directory missing"
    try:
        result = subprocess.run(
            [executable, *args], env=account_environment(provider, profile, home), cwd=home, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, errors="replace", timeout=10,
        )
    except subprocess.TimeoutExpired:
        return "account check timed out"
    except OSError:
        return "could not launch account check"

    if provider in ("claude", "agy"):
        try:
            data = json.loads(result.stdout)
        except ValueError:
            data = None
        if isinstance(data, dict):
            if provider == "claude" and data.get("loggedIn") is False:
                return "signed out"
            if result.returncode == 0:
                if provider == "claude" and data.get("loggedIn") is True:
                    return SIGNED_IN
                if (provider == "agy" and data.get("response") and "usage" in data
                        and not data.get("error") and data.get("status") not in ("error", "failed")):
                    return SIGNED_IN
    output = (result.stdout + "\n" + result.stderr).lower()
    if provider == "codex" and result.returncode == 0 and "logged in using" in output:
        return SIGNED_IN
    if any(message in output for message in ("operation not permitted", "permission denied")):
        return "account check blocked by permissions"
    if any(message in output for message in ("not logged in", "please sign in", "please log in", "no credentials")):
        return "signed out"
    if provider == "agy" and ("unknown subcommand" in output or "unknown command" in output):
        return "usage check requires agy 1.5.22 or newer"
    return "could not verify sign-in"


def scan(accounts, home):
    candidates = [(provider, path) for provider in PROVIDERS
                  for path in dict.fromkeys(accounts.get(provider, []) + discover(provider, home))]
    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = pool.map(lambda account: probe(*account, home), candidates)
        return dict(zip(candidates, statuses))


def report_inventory(statuses, home):
    print("Local agent accounts")
    for (provider, path), status in statuses.items():
        label = PROVIDERS[provider][0]
        print(f"  {label} ({display_profile(provider, path, home)}): {status}")
