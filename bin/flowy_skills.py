"""Install Flowy's skill folders in the native agent discovery locations."""

import os
import pathlib


def skill_links(engine, workspaces, home, provider, selector):
    profile = pathlib.Path(selector) if selector != "default" else home
    if provider == "claude":
        root = home / ".claude" if selector == "default" else profile
        skills = root / "skills"
    elif provider == "codex":
        skills = home / ".agents" / "skills"
    else:
        skills = profile / ".gemini" / "antigravity-cli" / "skills"
    sources = list(sorted((engine / "skills").glob("*/SKILL.md")))
    for workspace in workspaces:
        sources.extend(sorted((workspace / "skills").glob("*/SKILL.md")))
    links = [(source.parent, skills / source.parent.name) for source in sources]
    if provider == "claude":
        links.extend((source, root / "agents" / source.name) for source in sorted((engine / "agents").glob("*.md")))
    return links


def claude_root(home, selector):
    return home / ".claude" if selector == "default" else pathlib.Path(selector)


def engine_agent_link_target(engine, entry):
    """For a symlink, its target path (parents normalised, final target not followed) when directly under <engine>/agents/, else None."""
    if not entry.is_symlink():
        return None
    parent = pathlib.Path(os.path.realpath(entry.parent))
    target = pathlib.Path(os.path.normpath(parent / os.readlink(entry)))
    if target.parent == pathlib.Path(os.path.realpath(engine / "agents")):
        return target
    return None


def is_dangling_engine_link(engine, entry):
    target = engine_agent_link_target(engine, entry)
    return target is not None and not os.path.lexists(target)


def foreign_agent_link(engine, entry):
    """A symlink in a Claude agents/ dir that does not point into <engine>/agents/."""
    return entry.is_symlink() and engine_agent_link_target(engine, entry) is None


def remove_stale_link(engine, entry):
    """Remove entry only if it is still a dangling engine link: move it aside first, restore anything else."""
    aside = entry.with_name(f".{entry.name}.flowy-stale-{os.getpid()}")
    try:
        os.rename(entry, aside)
    except FileNotFoundError:
        return False
    if is_dangling_engine_link(engine, aside):
        aside.unlink()
        return True
    if not os.path.lexists(entry):
        os.rename(aside, entry)
    return False


def dangling_agent_links(engine, home, selector):
    """Symlinks in a Claude profile's agents/ that point directly into <engine>/agents/ at a file that is gone."""
    agents = claude_root(home, selector) / "agents"
    if not agents.is_dir():
        return []
    return [e for e in sorted(agents.iterdir()) if is_dangling_engine_link(engine, e)]


def needs_link(source, target):
    return not (target.is_symlink() and target.resolve() == source.resolve())


def create_link(source, target, *, replace_symlink=False):
    if not needs_link(source, target) or target.exists() and not target.is_symlink():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        if not replace_symlink:
            return False
        target.unlink()
    try:
        target.symlink_to(source)
    except FileExistsError:
        return False
    return True
