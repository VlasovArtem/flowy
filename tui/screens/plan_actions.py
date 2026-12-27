"""Pure request payload decisions shared by the Textual change-plan dialog and its unit tests."""


def request_payload(mode, *, title="", what="", text="", depends=()):
    """Return an add-task or revise-plan payload, or an empty payload and its validation message."""
    if mode == "revise":
        text = text.strip()
        return ({"text": text}, "") if text else ({}, "text is required")
    if mode != "add":
        raise ValueError(f"unknown change-plan mode: {mode}")
    title, what = title.strip(), what.strip()
    if not (title and what):
        return {}, f"{'what' if title else 'title'} is required"
    return {"title": title, "what": what, "depends_on": sorted(depends)}, ""
