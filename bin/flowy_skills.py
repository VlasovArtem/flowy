"""Install Flowy's skill folders in the native agent discovery locations."""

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
