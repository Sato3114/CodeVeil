import codecs

import pytest

from codeveil.dictionary import CodeVeilError, Dictionary
from codeveil.transformer import checked_forward, checked_reverse, decode


@pytest.mark.parametrize("codec", ["utf-8", "utf-8-sig", "cp932"])
def test_round_trip_and_newlines(codec):
    data = "架空社と架空\r\n架空\n".encode(codec)
    text, detected = decode(data)
    rules = Dictionary({"架空": "匿名", "架空社": "匿名社"})
    assert checked_forward(text, rules) == "匿名社と匿名\r\n匿名\n"
    assert checked_reverse(checked_forward(text, rules), rules).encode(detected) == data


@pytest.mark.parametrize("yaml", [
    "FictCo: VeilCo\nFictCo: OtherCo\n",
    "FictCo: VeilCo\nOtherCo: VeilCo\n",
    "FictCo: VeilCo\nVeilCo: OtherCo\n",
])
def test_invalid_dictionary(tmp_path, yaml):
    path = tmp_path / "dictionary.yaml"
    path.write_text(yaml, encoding="utf-8")
    with pytest.raises(CodeVeilError):
        Dictionary.load(path)


def test_existing_pseudonym_and_boundary_collision():
    rules = Dictionary({"FictCo": "VeilCo", "OtherCo": "XVeilCo"})
    for text in ("VeilCo", "XFictCo"):
        with pytest.raises(CodeVeilError):
            checked_forward(text, rules)


def test_invalid_encoding():
    with pytest.raises(UnicodeError):
        decode(codecs.BOM_UTF8 + b"\xff")


@pytest.mark.parametrize("declared", ["utf-8", "cp932"])
def test_decode_rejects_bom_conflicting_with_explicit_encoding(declared):
    with pytest.raises(CodeVeilError, match="UTF-8 BOM conflicts"):
        decode("架空社".encode("utf-8-sig"), declared)


def test_bom_required_by_explicit_utf8_sig():
    assert decode(b"\xef\xbb\xbfhello") == ("hello", "utf-8-sig")
    assert decode(b"\xef\xbb\xbfhello", "utf-8-sig") == ("hello", "utf-8-sig")
    with pytest.raises(CodeVeilError, match="requires a UTF-8 BOM"):
        decode(b"hello", "utf-8-sig")
