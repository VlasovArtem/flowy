"""Model defaults and quota-free model catalog discovery for workspace setup."""

import json
import os
import pathlib
import re
import select
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import flowy_accounts


PHASES = ("planning", "execution")
DEFAULTS = {
    "codex": {"planning": ("gpt-6.2-astra",), "execution": ("gpt-6-luna",)},
    "agy": {"planning": ("gemini-4-neon-xhigh", "gemini-4-carbon-high", "gemini-4-hydrogen-xhigh"),
            "execution": ("gemini-4-hydrogen-medium",)},
}
PROVIDER_GUIDANCE = {
    "claude": "Claude Code workflow, approvals and subagents. Opus plans, Sonnet implements, Haiku handles small tasks.",
    "codex": "Coding and review. Astra plans, Luna runs scoped tasks, Sol balances cost and capability.",
    "agy": "Antigravity CLI. Neon or Carbon plan, Hydrogen executes.",
}
MODEL_GUIDANCE = {
    "claude": {
        "opus": "Complex plans and architecture reviews",
        "sonnet": "Everyday implementation, debugging and review",
        "haiku": "Fast, low-cost checks and small edits",
    },
    "codex": {
        "gpt-6.2-astra": "Strongest planning and difficult coding",
        "gpt-6.2-sol": "Balanced choice for implementation and review",
        "gpt-6-luna": "Low-cost, focused work from a concrete plan",
    },
    "agy": {
        "gemini-4-neon-xhigh": "Deep planning on eligible plans",
        "gemini-4-carbon-high": "Planning and architecture on eligible plans",
        "gemini-4-hydrogen-xhigh": "Deep reasoning when Neon or Carbon is unavailable",
        "gemini-4-hydrogen-medium": "Efficient implementation and validation",
    },
}


def model_id(value, field, *, allow_empty=False):
    """Validate an explicit model ID or display name without guessing entitlement."""
    if not isinstance(value, str) or (not value and not allow_empty):
        raise ValueError(f"{field} must be a model name")
    if value.startswith("-"):
        raise ValueError(f"{field} must be a model name, not a command-line option")
    if value and (value != value.strip() or not value.isprintable()
                  or re.search(r"\\(?:e|x1[bB]|u001[bB])\[", value)):
        raise ValueError(f"{field} contains whitespace or terminal key sequences; choose a model again")
    return value


def choices(config, provider, phase):
    agents = config.get("agents") or {}
    if isinstance(agents, dict):
        roles = ("planner",) if phase == "planning" else ("orchestrator", "coordinator")
        for role in roles:
            info = agents.get(role) or {}
            if not isinstance(info, dict):
                continue
            if info.get("provider") == provider and info.get("model"):
                return (model_id(info["model"], f"agents.{role}.model"),)
            models_map = info.get("models")
            if isinstance(models_map, dict) and models_map.get(provider):
                return (model_id(models_map[provider], f"agents.{role}.models.{provider}"),)
    if provider == "claude":
        return (None,)
    return DEFAULTS[provider][phase]


def codex_catalog(binary, cwd, env):
    def send(message):
        process.stdin.write(json.dumps(message).encode() + b"\n")
        process.stdin.flush()

    models = {}
    with subprocess.Popen([binary, "app-server", "--stdio"], cwd=cwd, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "flowy", "version": "0.2.0"}}})
            deadline = time.monotonic() + 8
            buffer = b""
            while time.monotonic() < deadline and select.select(
                    [process.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    message = json.loads(line)
                    if message.get("id") == 1 and "result" in message:
                        send({"method": "initialized"})
                        send({"id": 2, "method": "model/list", "params": {"limit": 100}})
                    if message.get("id") == 2:
                        result = message.get("result", {})
                        models.update({row["model"]: row.get("description") or row.get("displayName") or row["model"]
                                       for row in result.get("data", []) if row.get("model") and not row.get("hidden")})
                        cursor = result.get("nextCursor")
                        if not cursor:
                            return models
                        send({"id": 2, "method": "model/list", "params": {"limit": 100, "cursor": cursor}})
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
    return models


def fetch_catalog(provider, profile, home):
    if provider == "claude":
        return {}
    binary = flowy_accounts.executable_for(provider)
    if not binary or profile != "default" and not pathlib.Path(profile).is_dir():
        return {}
    env = flowy_accounts.account_environment(provider, profile, home)
    try:
        with tempfile.TemporaryDirectory(prefix="flowy-models-") as cwd:
            if provider == "codex":
                return codex_catalog(binary, cwd, env)
            result = subprocess.run([binary, "models"], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, errors="replace", timeout=8)
            if result.returncode == 0:
                return dict(re.findall(r"^([a-z0-9][a-z0-9._-]*)(?:\t+| {2,})([^\r\n]+)$", result.stdout, re.MULTILINE))
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        pass
    return {}


def catalogs(accounts, home):
    profiles = [(provider, profile) for provider, paths in accounts.items() for profile in paths]
    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(zip(profiles, pool.map(lambda entry: fetch_catalog(*entry, home), profiles)))


def model_options(provider, profiles, discovered):
    guidance = MODEL_GUIDANCE[provider]
    sources = {}
    descriptions = {}
    for index, profile in enumerate(profiles):
        label = f"{provider}_{index}" if index else provider
        for model, description in discovered.get((provider, profile), {}).items():
            sources.setdefault(model, []).append(label)
            descriptions.setdefault(model, description)
    if not sources:
        status = "Claude alias" if provider == "claude" else "reference model, catalog unavailable"
        return {model: f"{hint} [{status}]" for model, hint in guidance.items()}
    return {model: f"[{', '.join(sources[model])}] {guidance.get(model, descriptions[model])}"
            for model in dict.fromkeys([*(model for model in guidance if model in sources), *sources])}
