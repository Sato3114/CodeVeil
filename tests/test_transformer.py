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
