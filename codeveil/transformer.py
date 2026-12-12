"""Transform text without changing byte encoding or newline conventions."""
import codecs

from .dictionary import CodeVeilError
from .selector import spans


def decode(data: bytes, encoding=None):
    if data.startswith(codecs.BOM_UTF8):
        if encoding not in (None, "utf-8-sig"):
            raise CodeVeilError(f"UTF-8 BOM conflicts with declared encoding {encoding}")
        text = data.decode("utf-8-sig")
        codec = "utf-8-sig"
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE,
                          codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        raise CodeVeilError("Unsupported UTF-16 or UTF-32 BOM")
    elif encoding == "utf-8-sig":
        raise CodeVeilError("Declared encoding utf-8-sig requires a UTF-8 BOM")
    elif encoding:
        codec = encoding
        text = data.decode(codec)
    else:
        try:
            text = data.decode("utf-8")
            codec = "utf-8"
        except UnicodeDecodeError:
            text = data.decode("cp932")
            codec = "cp932"
    if "\0" in text or text.encode(codec) != data:
        raise CodeVeilError("Binary data or non-round-trippable text encoding")
    return text, codec


def transform(text, replace, enabled):
    result = []
    cursor = 0
    for start, end in spans(text, enabled):
        result.extend((text[cursor:start], replace(text[start:end])))
        cursor = end
    return "".join(result) + text[cursor:]


def checked_forward(text, dictionary, enabled=True):
    if not enabled:
        return text
    if any(term in text for term in dictionary.forward.values()):
        raise CodeVeilError("Existing text collides with a pseudonym")
    result = transform(text, dictionary.replacement(), enabled)
    if transform(result, dictionary.replacement(reverse=True), enabled) != text:
        raise CodeVeilError("Replacement cannot be reversed")
    return result


def checked_reverse(text, dictionary, enabled=True, *, word_matches=False):
    if not enabled:
        return text
    result = transform(text, dictionary.replacement(reverse=True), enabled)
    if word_matches:
        # An alias can acquire different case boundaries from the original, or
        # occur in an edited identifier. Interpret it as an exact literal.
        if any(alias in result for alias in dictionary.forward.values()):
            raise CodeVeilError("Edited text creates a pseudonym during reverse replacement")
    elif checked_forward(result, dictionary) != text:
        raise CodeVeilError("Edited text cannot be reversed unambiguously")
    return result
