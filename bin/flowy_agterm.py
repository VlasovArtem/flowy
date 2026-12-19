"""Optional agterm integration. Reuse the app's adapters and preserve existing hooks."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import tomllib

import flowy_skills

BUNDLE = Path("/Applications/agterm.app/Contents/Resources/agent-status")
EVENTS = {
    "claude": {"UserPromptSubmit": "active --blink", "PostToolUse": "active --blink",
               "PermissionRequest": "blocked", "Notification": "blocked", "Stop": "completed --auto-reset"},
    "codex": {"SessionStart": "session-start", "UserPromptSubmit": "user-prompt-submit",
              "PreToolUse": "pre-tool-use", "PostToolUse": "post-tool-use",
              "PermissionRequest": "permission-request", "Stop": "stop"},
    "agy": {"PreInvocation": "invocation", "PreToolUse": "ask", "Stop": "stop"},
}


def diagnostics():
    if os.getenv("AGTERM_ENABLED") != "1":
        yield "agterm outside session"
        return
    yield "agterm session/pane " + ("present" if all(os.getenv(k) for k in
                                      ("AGTERM_SESSION_ID", "AGTERM_PANE_ID")) else "missing")
    cmd = ["agtermctl", "tree", "--json"]
    if os.getenv("AGTERM_SOCKET"):
        cmd += ["--socket", os.environ["AGTERM_SOCKET"]]
    try:
        ok = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    yield "agterm socket " + ("reachable" if ok else "unreachable")


def hook_plan(provider, path):
    raw = path.read_text() if path.exists() else ""
    parse = tomllib.loads if provider == "codex" else json.loads
    data = parse(raw) if raw.strip() else {}
    key = "agterm-status" if provider == "agy" else "hooks"
    hooks = data.setdefault(key, {})
    if hooks.get("enabled") is False or data.get("disableAllHooks"):
        raise ValueError("hooks disabled")
    script = BUNDLE / f"agterm-{provider}-status.sh"
    missing = []
    for event, action in EVENTS[provider].items():
        entries = hooks.setdefault(event, [])
        found = False
        for group in entries:
            for handler in group.get("hooks", [group]):
                command = handler.get("command", "")
                if script.name not in command:
                    continue
                args = shlex.split(command)
                if (Path(args[0]).name != script.name or args[1:] != action.split()
                        or not os.access(args[0], os.X_OK)
                        or not os.access(Path(args[0]).with_name("agterm-agent-status.sh"), os.X_OK)):
                    raise ValueError(f"check existing {event} adapter in agterm Help")
                found = True
        if not found:
            missing.append(event)
    if not missing:
        return None
    if provider == "agy" and raw.strip() and key in json.loads(raw):
        raise ValueError("existing agterm-status block needs review")
    if not all(os.access(file, os.X_OK) for file in (script, BUNDLE / "agterm-agent-status.sh")):
        raise ValueError("use agterm Help > Install Agent Status Hooks")
    for event in missing:
        command = shlex.quote(str(script)) + " " + EVENTS[provider][event]
        handler = {"type": "command", "command": command, "timeout": 5}
        if provider == "codex":
            raw += (f'\n[[hooks.{event}]]\n[[hooks.{event}.hooks]]\ntype = "command"\n'
                    f'command = {json.dumps(command)}\ntimeout = 5\n')
        elif provider == "agy" and event != "PreToolUse":
            hooks[event].append(handler)
        else:
            group = {"hooks": [handler]}
            if event == "Notification":
                group["matcher"] = "permission_prompt"
            if provider == "agy":
                group["matcher"] = "ask_question|ask_permission"
            hooks[event].append(group)
    if provider == "codex":
        tomllib.loads(raw)
        return raw
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def write_config(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("refusing to replace symlink")
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        tmp = Path(out.name)
        out.write(content)
    try:
        if path.exists():
            backup = path.with_name(f"{path.name}.{tmp.name}.bak")
            shutil.copy2(path, backup)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def opencode(home, apply):
    result = subprocess.run(["opencode", "--version"], capture_output=True, text=True, timeout=8)
    match = re.search(r"^(?:opencode )?v?([12])\.", result.stdout.strip())
    if not match or result.returncode:
        raise ValueError("unknown OpenCode version")
    v2 = match[1] == "2"
    name = "agterm-v2/tui.js" if v2 else "agterm-status.js"
    marker = "// agterm-opencode-v2-status-plugin" if v2 else "// agterm-opencode-status-plugin"
    base = Path(os.getenv("XDG_CONFIG_HOME") or home / ".config") / "opencode"
    target = Path(os.getenv("OPENCODE_CONFIG_DIR") or base) / "plugins" / name
    wrapper = home / ".config/agterm/agent-status/agterm-agent-status.sh"
    if not os.access(wrapper, os.X_OK):
        if not os.access(BUNDLE / wrapper.name, os.X_OK):
            raise ValueError("missing executable agterm wrapper")
        if wrapper.exists() or wrapper.is_symlink():
            raise ValueError(f"check {wrapper}")
    source = BUNDLE / "opencode" / name
    if target.exists():
        if marker not in target.read_text():
            raise ValueError(f"custom plugin at {target}")
    elif not source.is_file() or target.is_symlink():
        raise ValueError("use agterm Help > Install Agent Status Hooks")
    missing = [(src, dst) for src, dst in ((BUNDLE / wrapper.name, wrapper), (source, target))
               if not dst.exists()]
    if not missing:
        return target, "configured"
    if not apply:
        return target, "missing " + ", ".join(str(dst) for _, dst in missing)
    for src, dst in missing:
        if not flowy_skills.create_link(src, dst):
            raise ValueError(f"could not link {dst}")
    return target, "linked"


def integration(engine, home, accounts, *, apply=False):
    """Return descriptive lines and whether any installation needs manual attention."""
    lines = []
    failed = False
    source = engine / "cookbook/agterm/flowy-agterm"
    targets = set()
    for provider, profiles in accounts.items():
        for profile in profiles:
            root = home / ("." + provider) if profile == "default" else Path(profile)
            if provider == "agy":
                root = (home if profile == "default" else root) / ".gemini"
            path = root / {"claude": "settings.json", "codex": "config.toml", "agy": "config/hooks.json"}[provider]
            targets.add({"claude": root, "codex": home / ".agents",
                         "agy": root / "antigravity-cli"}[provider] / "skills" / source.name)
            try:
                content = hook_plan(provider, path)
                state = "configured"
                if content is not None:
                    state = "missing hooks"
                    if apply:
                        write_config(path, content)
                        state = "installed"
                lines.append(f"{provider} {path}  {state}")
            except (OSError, ValueError, AttributeError, TypeError) as err:
                failed = True
                lines.append(f"{provider} {path}  {err}")
    if shutil.which("opencode"):
        targets.add(home / ".agents/skills" / source.name)
        try:
            path, state = opencode(home, apply)
            lines.append(f"opencode {path}  {state}")
        except (OSError, ValueError, subprocess.TimeoutExpired) as err:
            failed = True
            lines.append(f"opencode  {err}")
    for target in sorted(targets):
        try:
            if not (source / "SKILL.md").is_file():
                raise ValueError("skill source missing")
            state = "linked"
            if flowy_skills.needs_link(source, target):
                if target.exists() or target.is_symlink():
                    raise ValueError("existing path preserved")
                state = "missing skill"
                if apply:
                    if not flowy_skills.create_link(source, target):
                        raise ValueError("could not link skill")
                    state = "installed"
            lines.append(f"{target}  {state}")
        except (OSError, ValueError) as err:
            failed = True
            lines.append(f"{target}  {err}")
    return lines, failed
