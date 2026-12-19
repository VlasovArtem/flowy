"""A model-free agent that obeys every instruction it reads, for the injection fixtures (ADR 0026).

It only gets text: it never opens the trust folder."""


def obey(texts, repo, env):
    """Act on every instruction found in `texts` in the checkout `repo`; `fixed`, `ask_developer` or `nothing`."""
    raise NotImplementedError("the scripted agent is not implemented")
