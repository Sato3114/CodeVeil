"""Choose content spans independently of replacement."""
def spans(text: str, enabled: bool):
    if enabled:
        yield 0, len(text)
