"""Global workflow role configuration (~/.config/flowy/agents.json) and workspace fallback."""

import json
import os
import pathlib
import tempfile

import flowy_accounts
import flowy_models


DEFAULT_AGENTS = {
    "planner": ("claude", "claude-opus-5-5"),
    "orchestrator": ("claude", "claude-sonnet-5-5"),
    "runner": ("claude", "claude-sonnet-5-5"),
    "coordinator": ("claude", "claude-sonnet-5-5"),
    "implementer": ("claude", "claude-sonnet-5-5"),
    "fixer": ("claude", "claude-sonnet-5-5"),
    "escalation": ("claude", "claude-opus-5-5"),
    "decider": ("claude", "claude-sonnet-5-5"),
    "plan_reviewer": ("claude", "claude-sonnet-5-5"),
    "plan_approver": ("claude", "claude-opus-5-5"),
    "leader": ("claude", "claude-sonnet-5-5"),
    "advisor": ("claude", "claude-opus-5-5"),
    "code_reviewer": ("claude", "claude-sonnet-5-5"),
    "verifier": ("claude", "claude-sonnet-5-5"),
    "reviewer": ("claude", "claude-sonnet-5-5"),
    "reviewer_heavy": ("claude", "claude-opus-5-5"),
    "second_reviewer": ("codex", ""),
    "judge": ("claude", "claude-haiku-5-5"),
    "spec_lint": ("claude", "claude-haiku-5-5"),
    "stats": ("claude", "claude-haiku-5-5"),
}

ROLE_NOTES = {
    "planner": "plans: specs, plan, task plans, analyze; the session you start /flowy-feature in",
    "orchestrator": "runs the tasks: the fresh execution session after planning; defaults to coordinator when unset",
    "escalation": "fixer after ESCALATE",
    "decider": "decides questions and blocks of a tick task",
    "plan_reviewer": "plan and task-plan review (subagents of the planner)",
    "plan_approver": "approves plans under an away grant (flowy away review); claude only; Opus when unset",
    "leader": "flowy lead: drafts the away plan and answers plain task questions (short read-only sessions); claude only; Sonnet when unset",
    "advisor": "one question of a leader session, advice only; claude only; Opus when unset",
    "code_reviewer": "fast and standard code review; `reviewer` is an alias",
    "verifier": "checks merged critical/major findings; defaults to code_reviewer when unset",
    "second_reviewer": "standard and heavy review; none to skip",
    "judge": "flowy-judge yes/no checks; jev = TypeSafe Jev (sends context to TypeSafe)",
    "spec_lint": "flowy-spec-lint: Haiku check of 0_specs.md before planning; none to skip",
    "stats": "suggestions from the statistics, only on request; none to skip",
}

ROLE_PROVIDERS = {
    **dict.fromkeys(DEFAULT_AGENTS, ("claude", "codex", "agy")),
    "second_reviewer": ("claude", "codex", "agy", "openai", "none"),
    "judge": ("claude", "codex", "agy", "jev"),
    "spec_lint": ("claude", "codex", "agy", "none"),
    "stats": ("claude", "none"),
    "plan_approver": ("claude",),
    "leader": ("claude",),
    "advisor": ("claude",),
}

# Roles kept only as read aliases: `runner` (of orchestrator) and `reviewer` (of code_reviewer and verifier).
READ_ALIASES = ("runner", "reviewer")

# Providers a role accepts only through the FLOWY_AGENT override; none now that judge and spec_lint run on codex/agy.
OVERRIDE_ONLY_PROVIDERS = {}


def native_providers(role):
    """ROLE_PROVIDERS[role] without the override-only providers."""
    return tuple(p for p in ROLE_PROVIDERS[role] if p not in OVERRIDE_ONLY_PROVIDERS.get(role, ()))


ROLE_FIELDS = ("provider", "model", "effort", "models", "yes", "no", "fallback", "fallback_model")

PROVIDER_ROLE_DEFAULTS = {
    "codex": {
        "planner": "gpt-6.2-astra",
        "orchestrator": "gpt-6-luna",
        "runner": "gpt-6-luna",
        "coordinator": "gpt-6-luna",
        "implementer": "gpt-6-luna",
        "fixer": "gpt-6-luna",
        "escalation": "gpt-6.2-astra",
        "decider": "gpt-6.2-sol",
        "plan_reviewer": "gpt-6.2-sol",
        "code_reviewer": "gpt-6.2-sol",
        "verifier": "gpt-6.2-sol",
        "reviewer": "gpt-6.2-sol",
        "reviewer_heavy": "gpt-6.2-astra",
        "second_reviewer": "",
        "judge": "gpt-6-luna",
        "spec_lint": "gpt-6-luna",
    },
    "agy": {
        "planner": "gemini-4-neon-xhigh",
        "orchestrator": "gemini-4-hydrogen-medium",
        "runner": "gemini-4-hydrogen-medium",
        "coordinator": "gemini-4-hydrogen-medium",
        "implementer": "gemini-4-hydrogen-medium",
        "fixer": "gemini-4-hydrogen-medium",
        "escalation": "gemini-4-neon-xhigh",
        "decider": "gemini-4-hydrogen-medium",
        "plan_reviewer": "gemini-4-hydrogen-medium",
        "code_reviewer": "gemini-4-hydrogen-medium",
        "verifier": "gemini-4-hydrogen-medium",
        "reviewer": "gemini-4-hydrogen-medium",
        "reviewer_heavy": "gemini-4-neon-xhigh",
        "second_reviewer": "gemini-4-hydrogen-medium",
        "judge": "gemini-4-hydrogen-medium",
        "spec_lint": "gemini-4-hydrogen-medium",
    },
}

ROLE_PROVIDER_GUIDANCE = {
    "claude": "Claude Code session or local check",
    "codex": "Codex CLI companion",
    "agy": "Antigravity CLI, file-based review",
    "openai": "OpenAI API, file-based review",
    "jev": "TypeSafe Jev API judge",
    "none": "Disable this optional role",
}

SECOND_REVIEWER_MODELS = {
    "claude": "claude-opus-5-5",
    "openai": "gpt-5.5",
    "agy": "gemini-4-hydrogen-medium",
}

ROLE_MODEL_HINTS = {
    ("claude", "planner"): "Opus for complex plans; Sonnet for routine changes",
    ("claude", "orchestrator"): "Sonnet runs the tasks; Opus only for unusually hard runs",
    ("claude", "escalation"): "Opus for hard blockers",
    ("claude", "reviewer_heavy"): "Opus for deep review",
    ("claude", "judge"): "Haiku for low-cost decisions",
    ("claude", "spec_lint"): "Haiku for low-cost spec checks",
    ("codex", "second_reviewer"): "Sol for review; Luna for narrow checks",
    ("agy", "second_reviewer"): "Hydrogen Medium for a cost-effective review",
}


def agents_path(home):
    base = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return base / "flowy" / "agents.json"


def role_model_default(role, provider):
    if role == "second_reviewer":
        return SECOND_REVIEWER_MODELS.get(provider, "")
    if provider == "jev":
        return "jev-1.14.0"
    if provider == "claude":
        return DEFAULT_AGENTS[role][1]
    if provider in PROVIDER_ROLE_DEFAULTS:
        return PROVIDER_ROLE_DEFAULTS[provider].get(role, "")
    return ""


def default_roles(*, primary_provider=None, enabled_providers=None, has_codex=None):
    enabled = [p for p in flowy_accounts.PROVIDERS if enabled_providers and p in enabled_providers]
    if primary_provider is None and enabled:
        primary_provider = enabled[0]
    defaults = {}
    for role, (default_prov, default_model) in DEFAULT_AGENTS.items():
        if role in READ_ALIASES:
            continue  # alias of orchestrator / code_reviewer
        if primary_provider and primary_provider in native_providers(role) and role != "second_reviewer":
            prov = primary_provider
            model = role_model_default(role, prov)
        elif role in ("spec_lint", "stats") and enabled and "claude" not in enabled:
            prov, model = "none", ""
        else:
            prov, model = default_prov, default_model
        entry = {"provider": prov, "model": model}
        if len(enabled) > 1:
            per_prov = {
                p: role_model_default(role, p)
                for p in enabled
                if p in native_providers(role) and role_model_default(role, p)
            }
            if per_prov:
                entry["models"] = per_prov
        defaults[role] = entry
    defaults["judge"].update(yes=0.7, no=0.3)
    if enabled:
        secondary = next((p for p in enabled if p != primary_provider), primary_provider)
        defaults["second_reviewer"] = {
            "provider": secondary,
            "model": role_model_default("second_reviewer", secondary),
        }
        if len(enabled) > 1:
            per_prov = {
                p: role_model_default("second_reviewer", p)
                for p in enabled
                if role_model_default("second_reviewer", p)
            }
            if per_prov:
                defaults["second_reviewer"]["models"] = per_prov
    else:
        codex_available = flowy_accounts.executable_for("codex") if has_codex is None else has_codex
        if not codex_available:
            defaults["second_reviewer"] = {"provider": "none", "model": ""}
    return defaults


def role_issues(roles):
    if not isinstance(roles, dict):
        yield "agents", "must be a mapping of workflow roles"
        return
    for role, settings in roles.items():
        if not isinstance(settings, dict):
            yield f"agents.{role}", "must be a mapping of role settings"
            continue
        provider = settings.get("provider")
        if not isinstance(provider, str) or not provider or not provider.isprintable() or provider != provider.strip():
            yield f"agents.{role}.provider", "choose a provider for this role"
        elif role in ROLE_PROVIDERS and provider not in native_providers(role):
            yield f"agents.{role}.provider", f"choose one of {', '.join(native_providers(role))}"
        if provider == "openai" and role == "second_reviewer" and not settings.get("model"):
            yield f"agents.{role}.model", f"use {SECOND_REVIEWER_MODELS['openai']} or another OpenAI model ID"
        for field in ("model", "effort"):
            if field not in settings:
                continue
            path = f"agents.{role}.{field}"
            try:
                flowy_models.model_id(settings[field], field, allow_empty=True)
            except ValueError as err:
                yield path, str(err)
        if "models" in settings:
            models_map = settings["models"]
            if not isinstance(models_map, dict):
                yield f"agents.{role}.models", "must be a mapping of provider names to model IDs"
            else:
                for prov, mod in models_map.items():
                    if role in ROLE_PROVIDERS and prov not in native_providers(role):
                        yield f"agents.{role}.models.{prov}", f"choose one of {', '.join(native_providers(role))}"
                        continue
                    try:
                        flowy_models.model_id(mod, f"agents.{role}.models.{prov}", allow_empty=True)
                    except ValueError as err:
                        yield f"agents.{role}.models.{prov}", str(err)


def normalize_agents(data):
    if not isinstance(data, dict) or any(not isinstance(settings, dict) for settings in data.values()):
        raise ValueError("expected an object mapping workflow role names to settings objects")
    return {role: dict(settings) for role, settings in data.items()}


def load_agents(path):
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    return normalize_agents(data)


def save_agents(path, agents):
    normalized = normalize_agents(agents)
    problems = list(role_issues(normalized))
    if problems:
        field, hint = problems[0]
        raise ValueError(f"{field}: {hint}")
    path.parent.mkdir(parents=True, exist_ok=True)
    out = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False)
    temporary = pathlib.Path(out.name)
    try:
        with out:
            json.dump(normalized, out, indent=2)
            out.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _normalize_reviewer(layer):
    """Replace `reviewer` of a copied layer with `code_reviewer` and `verifier` where those are missing."""
    if "reviewer" not in layer:
        return layer
    reviewer = layer["reviewer"]
    out = {}
    for key, value in layer.items():
        if key != "reviewer":
            out[key] = value
            continue
        for new in ("code_reviewer", "verifier"):
            if new not in layer:
                out[new] = dict(reviewer) if isinstance(reviewer, dict) else reviewer
    return out


def normalize_layer(roles):
    """Return a copy of one roles layer in the planner/orchestrator layout, without `runner` and `reviewer`.

    With `planner`: orchestrator is its own orchestrator, else its runner. Without `planner` but with
    `orchestrator` (legacy): planner is that orchestrator and orchestrator is its runner, or none.
    With only `runner`: orchestrator is the runner. `reviewer` fills `code_reviewer` and `verifier` where
    they are missing (never `plan_reviewer`). Pure: never touches files.
    """
    layer = {role: dict(settings) if isinstance(settings, dict) else settings for role, settings in (roles or {}).items()}
    if "planner" in layer:
        planner = layer["planner"]
        orch = layer["orchestrator"] if "orchestrator" in layer else layer.get("runner")
        has_orch = "orchestrator" in layer or "runner" in layer
    elif "orchestrator" in layer:
        planner = layer["orchestrator"]
        orch = layer.get("runner")
        has_orch = "runner" in layer
    elif "runner" in layer:
        planner = None
        orch = layer["runner"]
        has_orch = True
    else:
        return _normalize_reviewer(layer)
    out = {}
    placed = False
    for key, value in layer.items():
        if key in ("planner", "orchestrator", "runner"):
            if not placed:
                placed = True
                if planner is not None:
                    out["planner"] = planner
                if has_orch:
                    out["orchestrator"] = orch
            continue
        out[key] = value
    return _normalize_reviewer(out)


def _adapt_role_for_providers(role, settings, allowed_providers):
    """Adapt an inherited global role when a workspace enables a subset of CLI providers."""
    allowed = [p for p in flowy_accounts.PROVIDERS if allowed_providers and p in allowed_providers]
    if not allowed or not isinstance(settings, dict):
        return dict(settings) if isinstance(settings, dict) else {}
    entry = dict(settings)
    prov = entry.get("provider")
    permitted = native_providers(role) if role in ROLE_PROVIDERS else tuple(flowy_accounts.PROVIDERS)
    if prov in flowy_accounts.PROVIDERS and prov not in allowed:
        fallback = next((p for p in allowed if p in permitted), None)
        if fallback:
            models_map = entry.get("models") if isinstance(entry.get("models"), dict) else {}
            entry["provider"] = fallback
            entry["model"] = models_map.get(fallback) or role_model_default(role, fallback)
        elif "none" in permitted:
            entry["provider"] = "none"
            entry["model"] = ""
            entry.pop("effort", None)
    if isinstance(entry.get("models"), dict):
        filtered = {p: m for p, m in entry["models"].items() if p in allowed}
        if len(allowed) > 1 and filtered:
            entry["models"] = filtered
        else:
            entry.pop("models", None)
    return entry


def effective_roles(workspace_roles, global_roles=None, *, allowed_providers=None):
    """Merge global role defaults with workspace overrides (workspace always wins per role).

    When `allowed_providers` is given (e.g. from the workspace's effective agent_accounts),
    inherited global roles whose provider is not enabled in the workspace are automatically
    adapted to the workspace's enabled provider using `models[provider]` or role defaults.
    """
    merged = {
        role: _adapt_role_for_providers(role, settings, allowed_providers)
        for role, settings in normalize_layer(global_roles).items()
        if isinstance(settings, dict)
    }
    for role, settings in normalize_layer(workspace_roles).items():
        if isinstance(settings, dict):
            merged[role] = dict(settings)
    if "orchestrator" not in merged and isinstance(merged.get("coordinator"), dict):
        merged["orchestrator"] = dict(merged["coordinator"])
    if isinstance(merged.get("orchestrator"), dict):
        merged["runner"] = dict(merged["orchestrator"])
    if isinstance(merged.get("code_reviewer"), dict):
        if "verifier" not in merged:
            merged["verifier"] = dict(merged["code_reviewer"])
        merged["reviewer"] = dict(merged["code_reviewer"])
    if "plan_approver" not in merged:
        merged["plan_approver"] = {"provider": "claude", "model": DEFAULT_AGENTS["plan_approver"][1]}
    for role in ("leader", "advisor"):
        if role not in merged:
            merged[role] = {"provider": "claude", "model": DEFAULT_AGENTS[role][1]}
    return merged


def leader_role(workspace_roles, global_roles=None, model=None):
    """The effective leader role; `model` replaces only the model."""
    role = dict(effective_roles(workspace_roles or {}, global_roles)["leader"])
    if model:
        role["model"] = model
    return role


def role_model_for_provider(roles, role_names, provider):
    """Return the configured model for `provider` from the first matching role."""
    if not isinstance(roles, dict):
        return None
    for role in role_names:
        info = roles.get(role) or {}
        if not isinstance(info, dict):
            continue
        if info.get("provider") == provider and info.get("model"):
            return flowy_models.model_id(info["model"], f"agents.{role}.model")
        models_map = info.get("models")
        if isinstance(models_map, dict) and models_map.get(provider):
            return flowy_models.model_id(models_map[provider], f"agents.{role}.models.{provider}")
    return None


def resolve_role_key(workspace_roles, global_roles, dotted_key, *, allowed_providers=None):
    """Resolve `agents.<role>` or `agents.<role>.<field>` with workspace overriding global."""
    parts = dotted_key.split(".")
    if len(parts) < 2 or parts[0] != "agents":
        return None
    roles = effective_roles(workspace_roles, global_roles, allowed_providers=allowed_providers)
    node = roles
    for key in parts[1:]:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def provider_of(selector, accounts):
    """Provider named by an account selector (`codex`, `codex_1`); None when unknown."""
    if not selector or not isinstance(selector, str):
        return None
    name = selector.split("_", 1)[0]
    return name if name in flowy_accounts.PROVIDERS and (accounts or {}).get(name) else None


def resolve_key(roles, dotted_key):
    """Resolve `agents.<role>[.<field>]` in already-merged roles; None when absent."""
    parts = dotted_key.split(".")
    if len(parts) < 2 or parts[0] != "agents":
        return None
    node = roles
    for key in parts[1:]:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def planner_selector(env=os.environ):
    """The planning-phase selector from the environment: FLOWY_PLANNER_AGENT, else the old FLOWY_ORCHESTRATOR_AGENT."""
    if "FLOWY_PLANNER_AGENT" in env:
        return env["FLOWY_PLANNER_AGENT"] or None
    return env.get("FLOWY_ORCHESTRATOR_AGENT") or None


def override_roles(roles, selector, orch_selector, accounts):
    """Apply FLOWY_AGENT / the planning selector (planner role only) to merged roles; returns (roles, kept).

    `kept` lists (role, configured_provider) of roles left unchanged although a target was
    selected: roles that permit no override target (override-only providers count as permitted
    here), roles whose configured provider is not a CLI provider or openai (a malformed value, or
    jev for a non-Codex override), and a second_reviewer with no model for the target.
    Raises ValueError when a role other than second_reviewer has no model for the target;
    second_reviewer never raises. A role already on the target takes `models.<target>` if present.
    """
    out = {role: dict(settings) if isinstance(settings, dict) else settings for role, settings in roles.items()}
    kept = []
    for role, settings in out.items():
        if not isinstance(settings, dict):
            continue
        sel = orch_selector if role == "planner" and orch_selector else selector
        target = provider_of(sel, accounts)
        current = settings.get("provider")
        if target is None or current == "none":
            continue
        if not isinstance(current, str):
            kept.append((role, current))
            continue
        if current == target:
            models_map = settings.get("models") if isinstance(settings.get("models"), dict) else {}
            if models_map.get(target):
                settings["model"] = models_map[target]
            continue
        supported_source = (current in flowy_accounts.PROVIDERS
                            or (role == "second_reviewer" and current == "openai")
                            or (role == "judge" and current == "jev" and target == "codex"))
        if not supported_source or target not in ROLE_PROVIDERS.get(role, ()):
            kept.append((role, current))
            continue
        models_map = settings.get("models") if isinstance(settings.get("models"), dict) else {}
        model = models_map.get(target) or role_model_default(role, target)
        if not model and role == "second_reviewer" and target == "codex":
            model = role_model_default("reviewer", target)
        if not model:
            if role == "second_reviewer":
                kept.append((role, current))
                continue
            raise ValueError(f"agents.{role}: no model for provider {target}")
        settings["provider"] = target
        settings["model"] = model
        settings.pop("effort", None)
    return out, kept
