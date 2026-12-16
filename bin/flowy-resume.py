#!/usr/bin/env python3
"""Resume a saved Flowy feature in a fresh session on an available account."""

import argparse
import datetime
import fcntl
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

ENGINE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ENGINE / "bin"))
import flowy_accounts  # noqa: E402
import flowy_agents  # noqa: E402
import flowy_models  # noqa: E402
import flowy_skills  # noqa: E402

TERMINAL_STAGES = {"released", "done", "completed", "merged", "synced", "archived", "cancelled", "canceled", "closed"}
READY = "FLOWY_READY"
DUMMY_PROMPT = f"Reply with exactly {READY}. Do not use any tools."


def read_linked_context(feature):
    path = feature / "linked-context.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def read_state(feature):
    markdown, state = feature / "state.md", feature / "state.json"
    text = markdown.read_text() if markdown.is_file() else ""
    data = json.loads(state.read_text()) if state.is_file() else {}
    if not isinstance(data, dict):
        raise ValueError(f"{state} must contain a JSON object")
    return text, data


def is_finished(text, data):
    phase = re.search(r"^Phase:\s*([\w-]+)", text, re.MULTILINE | re.IGNORECASE)
    stage = str(data.get("stage", "")).lower()
    left = [t.get("stage") for t in (data.get("tasks") or {}).values() if t.get("stage") != "closed"]
    if stage == "release-ready" and left and all(s in ("merged", "released") for s in left):
        return True  # everything is merged: nothing left for an agent to do
    return (stage in TERMINAL_STAGES
            or bool(phase and phase[1].lower() in TERMINAL_STAGES))


def next_runs_tasks(text):
    return bool(re.search(r"^## Next[ \t]*\n(?:[ \t]*\n)*[ \t]*run (?:the tasks|(?:next )?task\b)", text,
                          re.MULTILINE | re.IGNORECASE))


def work_phase(feature, text, state):
    if any(need.get("id") == "approve-plan" for need in state.get("needs") or []):
        return "planning"
    if state.get("stage") in ("in-progress", "release-ready"):
        return "execution"
    if any(task.get("stage") not in (None, "todo") for task in (state.get("tasks") or {}).values()):
        return "execution"
    if re.search(r"^Phase:[ \t]*(running|waiting-review|fixing)\b", text, re.MULTILINE | re.IGNORECASE):
        return "execution"
    if ready_for_execution(feature, text, state):
        return "execution"
    return "planning"


def ready_for_execution(feature, text, state):
    if state.get("needs") or is_finished(text, state) or not next_runs_tasks(text):
        return False
    plan = feature / "1_plan.md"
    if not plan.is_file() or not any(feature.glob("tasks/*/0_plan.md")):
        return False
    header = plan.read_text().split("---", 2)
    return len(header) == 3 and not header[0].strip() and bool(
        re.search(r"^status:[ \t]*approved[ \t]*$", header[1], re.MULTILINE))


def model_args(provider, model):
    return ["-m" if provider == "codex" else "--model", model] if model else []


def feature_dirs(root):
    return sorted(path for path in root.glob("*/") if not path.is_symlink()
                  and ((path / "state.md").is_file() or (path / "state.json").is_file()))


def find_feature(root, name):
    paths = feature_dirs(root)
    for path in paths:
        if path.name == name:
            return path
    matches = [path for path in paths if path.name.casefold().startswith(name.casefold() + "_")]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise ValueError(f"multiple features match {name!r}: {', '.join(path.name for path in matches)}")
    raise ValueError(f"no saved feature {name!r} in {root}")


def list_features(root):
    for path in feature_dirs(root):
        try:
            text, state = read_state(path)
        except (OSError, ValueError):
            continue
        if not is_finished(text, state):
            print(path.name)


def configured_agents(accounts):
    return {f"{provider}_{index}" if index else provider: (provider, profile)
            for provider in flowy_accounts.PROVIDERS
            for index, profile in enumerate(accounts.get(provider, []))}


def git_output(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=8)
    return result.stdout.rstrip("\n") if result.returncode == 0 else None


def git_checkpoint(repo, state):
    worktrees = {}
    current = None
    for line in (git_output(repo, "worktree", "list", "--porcelain", "-z") or "").split("\0"):
        if line.startswith("worktree "):
            current = line.removeprefix("worktree ")
        elif line.startswith("branch refs/heads/"):
            worktrees[line.removeprefix("branch refs/heads/")] = current
    branches = {}
    for task in (state.get("tasks") or {}).values():
        branch = task.get("branch")
        if branch and branch not in branches:
            worktree = worktrees.get(branch)
            branches[branch] = {
                "head": git_output(repo, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"),
                "worktree": worktree,
                "status": git_output(worktree, "status", "--short") if worktree else None,
            }
    return {"checkout": str(repo), "head": git_output(repo, "rev-parse", "HEAD"),
            "branch": git_output(repo, "branch", "--show-current"), "status": git_output(repo, "status", "--short"),
            "task_branches": branches}


def write_handoff(path, data):
    out = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False)
    temporary = pathlib.Path(out.name)
    try:
        with out:
            json.dump(data, out, indent=2)
            out.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def probe_command(provider, binary, model):
    if provider == "claude":
        return [binary, *model_args(provider, model), "--print", "--output-format", "json", "--no-session-persistence", "--tools", "",
                "--strict-mcp-config", "--settings", '{"disableAllHooks":true}', "--", DUMMY_PROMPT]
    if provider == "codex":
        return [binary, "-a", "never", "exec", *model_args(provider, model), "--ephemeral", "--sandbox", "read-only",
                "--skip-git-repo-check", "--json", "--", DUMMY_PROMPT]
    return [binary, *model_args(provider, model), "--sandbox", "--mode", "plan", "--disable-slash-commands",
            "--output-format", "json", "--print", DUMMY_PROMPT]


def probe_succeeded(provider, output):
    try:
        if provider == "codex":
            events = [json.loads(line) for line in output.splitlines() if line.strip()]
            return (any(event.get("type") == "turn.completed" for event in events)
                    and any(event.get("type") == "item.completed" and event.get("item", {}).get("type") == "agent_message"
                            and event["item"].get("text", "").strip() == READY for event in events))
        data = json.loads(output)
        field = "result" if provider == "claude" else "response"
        return not (data.get("is_error") or data.get("error")) and str(data.get(field, "")).strip() == READY
    except (ValueError, AttributeError):
        return False


def readiness(provider, profile, binary, env, model):
    if not binary:
        return "CLI not installed"
    if profile != "default" and not pathlib.Path(profile).is_dir():
        return "profile directory missing"
    try:
        with tempfile.TemporaryDirectory(prefix="flowy-ready-") as directory:
            result = subprocess.run(probe_command(provider, binary, model), cwd=directory, env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                    errors="replace", timeout=25)
    except subprocess.TimeoutExpired:
        return "readiness check timed out"
    except OSError:
        return "could not launch CLI"
    if result.returncode == 0 and probe_succeeded(provider, result.stdout):
        return None
    error = (result.stdout + "\n" + result.stderr).lower()
    if any(signal in error for signal in ("usage limit", "rate limit", "rate_limit", "quota", "insufficient credits")):
        return "usage limit or quota reached"
    if any(signal in error for signal in ("not logged in", "please log in", "please sign in", "unauthorized",
                                          "authentication required", "no credentials")):
        return "sign-in required"
    return "readiness check failed"


def launch_command(provider, binary, workspace, handoff, model):
    prompt = (f"Read the Flowy resume skill at {ENGINE / 'skills/flowy-resume/SKILL.md'} and the handoff at {handoff}. "
              "Continue this feature from the saved checkpoint. Reconcile current files, branches, approvals, "
              "and existing review or PR work before replaying a step.")
    if provider == "claude":
        return [binary, *model_args(provider, model), "--add-dir", str(ENGINE / "skills"), str(workspace), "--", prompt]
    if provider == "codex":
        return [binary, *model_args(provider, model), "--add-dir", str(workspace), "--", prompt]
    return [binary, *model_args(provider, model), "--add-dir", str(ENGINE / "skills"),
            "--add-dir", str(workspace), "--prompt-interactive", prompt]


def run_phase(workspace, repo, agents, home, config, handoff, checkpoint):
    phase = checkpoint["phase"]
    for alias, (provider, profile) in agents.items():
        env = flowy_accounts.account_environment(provider, profile, home)
        binary = flowy_accounts.executable_for(provider)
        label = flowy_accounts.display_profile(provider, profile, home)
        for model in flowy_models.choices(config, provider, phase):
            selection = {"agent": alias, "phase": phase, "model": model}
            target = f"{alias} ({label}, {model or 'profile default'})"
            print(f"flowy: checking {target} for {phase}", file=sys.stderr, flush=True)
            unavailable = readiness(provider, profile, binary, env, model)
            selection["status"] = unavailable or "ready"
            checkpoint["account_checks"].append(selection)
            write_handoff(handoff, checkpoint)
            if unavailable:
                print(f"flowy: {target}: {unavailable}", file=sys.stderr)
                if unavailable in ("CLI not installed", "profile directory missing", "sign-in required", "could not launch CLI"):
                    break
                continue
            for source, link in flowy_skills.skill_links(ENGINE, [workspace], home, provider, profile):
                flowy_skills.create_link(source, link)
            checkpoint["resuming_agent"] = {"alias": alias, "provider": provider, "profile": profile, "model": model}
            write_handoff(handoff, checkpoint)
            env.update(FLOWY_WS=workspace.name, FLOWY_RESUME_HANDOFF=str(handoff), FLOWY_RUNTIME="harness")
            print(f"flowy: resuming {checkpoint['feature']} with {target} for {phase}", file=sys.stderr, flush=True)
            try:
                result = subprocess.run(launch_command(provider, binary, workspace, handoff, model), cwd=repo, env=env)
            except OSError:
                checkpoint.pop("resuming_agent")
                selection["status"] = "could not launch CLI"
                write_handoff(handoff, checkpoint)
                print(f"flowy: {target}: could not launch CLI", file=sys.stderr)
                break
            return result.returncode
    raise ValueError(f"no selected agent passed its readiness check; checkpoint kept at {handoff}")


def resume(feature, workspace, repo, agents, home, config):
    run_dir = feature / ".run"
    run_dir.mkdir(exist_ok=True)
    handoff = run_dir / "resume-handoff.json"
    with (run_dir / "resume.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"a Flowy resume session is already running for {feature.name}") from None
        text, state = read_state(feature)
        if is_finished(text, state):
            raise ValueError(f"{feature.name} is already finished")
        checkpoint = {
            "feature": feature.name, "feature_dir": str(feature), "workspace_dir": str(workspace),
            "repo": str(repo), "engine": str(ENGINE), "state_md": text, "state": state,
            "git": git_checkpoint(repo, state), "account_checks": [], "phase": work_phase(feature, text, state),
            "saved_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        linked_context = read_linked_context(feature)
        if linked_context is not None:
            checkpoint["linked_context"] = linked_context
        if handoff.is_file():
            try:
                previous = json.loads(handoff.read_text()).get("resuming_agent")
            except (OSError, ValueError, AttributeError):
                previous = None
            if previous:
                checkpoint["previous_resume"] = previous
        write_handoff(handoff, checkpoint)
        print(f"flowy: saved checkpoint to {handoff}", file=sys.stderr, flush=True)
        result = run_phase(workspace, repo, agents, home, config, handoff, checkpoint)
        if result or checkpoint["phase"] != "planning" or checkpoint["resuming_agent"]["provider"] == "claude":
            return result
        text, state = read_state(feature)
        if not ready_for_execution(feature, text, state):
            return result
        planner = checkpoint.pop("resuming_agent")
        checkpoint.update(state_md=text, state=state, git=git_checkpoint(repo, state),
                          phase="execution", previous_resume=planner,
                          saved_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        linked_context = read_linked_context(feature)
        if linked_context is not None:
            checkpoint["linked_context"] = linked_context
        else:
            checkpoint.pop("linked_context", None)
        write_handoff(handoff, checkpoint)
        print("flowy: planning checkpoint saved; starting a fresh execution session", file=sys.stderr, flush=True)
        preferred = planner["alias"]
        return run_phase(workspace, repo, {preferred: agents[preferred], **agents}, home, config, handoff, checkpoint)


def main():
    parser = argparse.ArgumentParser(prog="flowy resume")
    parser.add_argument("--workspace-dir", type=pathlib.Path, help=argparse.SUPPRESS)
    parser.add_argument("--list-features", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--list-agents", action="store_true", help="list configured account selectors")
    parser.add_argument("--dry-run", action="store_true", help="show the checkpoint and candidates without contacting providers")
    parser.add_argument("--agent", help="choose an account such as codex or codex_1 (first Codex backup)")
    parser.add_argument("--orchestrator-agent", help="choose the planning-phase account; defaults to --agent")
    parser.add_argument("feature", nargs="?", help="saved feature folder or ticket prefix in the current workspace")
    args = parser.parse_args()
    if args.workspace_dir is None:
        parser.error("run through flowy from inside a configured service repository")
    workspace = args.workspace_dir.resolve()
    root = (workspace / "features").resolve()
    if args.list_features:
        list_features(root)
        return 0
    try:
        home = pathlib.Path.home()
        config = json.loads(subprocess.check_output(["yq", "-o=json", ".", str(workspace / "flowy.yaml")], text=True))
        if not isinstance(config, dict):
            raise ValueError(f"{workspace / 'flowy.yaml'} must contain a workspace configuration object")
        try:
            global_roles = flowy_agents.load_agents(flowy_agents.agents_path(home))
        except (OSError, ValueError):
            global_roles = {}
        eff_accounts = flowy_accounts.workspace_accounts(config, home)
        allowed_providers = [p for p in flowy_accounts.PROVIDERS if eff_accounts.get(p)]
        effective_roles = flowy_agents.effective_roles(
            config.get("agents") or {}, global_roles, allowed_providers=allowed_providers or None
        )
        if effective_roles:
            config = {**config, "agents": effective_roles}
        agents = configured_agents(eff_accounts)
        if args.list_agents:
            print("\n".join(agents))
            return 0
        if not args.feature:
            parser.error("a feature is required")
        if args.agent:
            if args.agent not in agents:
                raise ValueError(f"{args.agent!r} is not configured in {workspace.name}; available selectors: {', '.join(agents) or 'none'}")
            agents = {args.agent: agents[args.agent]}
        if not agents:
            raise ValueError("no accounts configured; run flowy init or configure agent_accounts for this workspace")
        feature = find_feature(root, args.feature)
        text, state = read_state(feature)
        if is_finished(text, state):
            raise ValueError(f"{feature.name} is already finished")
        repo = pathlib.Path(config["repo"]).expanduser().resolve()
        common_dir = git_output(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if not common_dir:
            raise ValueError(f"workspace repository is not available at {repo}")
        caller = git_output(pathlib.Path.cwd(), "rev-parse", "--show-toplevel")
        if caller and git_output(caller, "rev-parse", "--path-format=absolute", "--git-common-dir") == common_dir:
            repo = pathlib.Path(caller)
        if args.dry_run:
            phase = work_phase(feature, text, state)
            print(f"Feature: {feature}\nCheckout: {repo}\nCheckpoint: {feature / '.run/resume-handoff.json'}\nPhase: {phase}")
            for alias, (provider, profile) in agents.items():
                choices = ", ".join(model or "profile default" for model in flowy_models.choices(config, provider, phase))
                print(f"  {alias}: {flowy_accounts.display_profile(provider, profile, home)} ({choices})")
            return 0
        return resume(feature, workspace, repo, agents, home, config)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as err:
        print(f"flowy resume: {err}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
