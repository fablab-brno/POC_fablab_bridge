"""
pytest test_gate.py - made-up people only.
"""
import pytest

import gate


@pytest.fixture(autouse=True)
def names():
    gate.set_member_names(["Bořivoj", "Kratochvílová-Nováková", "Zeus"])
    gate.set_vocabulary(["3D Core one L Zeus", "Učedník FabLab JIC"])


def test_counts_and_known_names_pass():
    payload = {"members": 141, "packages": [{"package_id": 9463, "name": "Učedník FabLab JIC", "members": 56}]}

    assert gate.gate(payload) == payload


def test_field_off_the_allowlist_is_dropped():
    out = gate.gate({"members": 1, "emailAddress": "nekdo@example.com", "packages": [{"name": "x", "phone": "1"}]})

    assert out == {"members": 1, "packages": [{"name": "x"}]}


@pytest.mark.parametrize("leak", [
    "nekdo@example.com",
    "+420 602 123 456",
    "602123456",
    "CZ65 0800 0000 1920 0014 5399",
    "850412/1234",
    "Kratochvílová",
    "pan Bořivoj přišel",
])
def test_personal_data_in_a_string_is_masked(leak):
    out = gate.gate({"note": f'kontakt: {leak}'})

    assert leak not in out["note"]
    assert gate.MASK in out["note"]
    assert out["masked_values"] == 1


def test_machine_named_like_a_person_is_kept_only_as_the_whole_name():
    assert gate.gate({"name": "3D Core one L Zeus"}) == {"name": "3D Core one L Zeus"}
    assert "Zeus" not in gate.gate({"note": "Zeus was here"})["note"]


def test_machine_name_still_gets_the_pattern_check():
    gate.set_vocabulary(["tiskárna nekdo@example.com"])

    assert "example.com" not in gate.gate({"name": "tiskárna nekdo@example.com"})["name"]


def test_anything_but_a_dict_or_plain_values_raises():
    with pytest.raises(TypeError):
        gate.gate(["a list"])

    with pytest.raises(TypeError):
        gate.gate({"members": {1, 2}})


def test_broken_analyzer_fails_closed(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("analyzer down")

    monkeypatch.setattr(gate._engine(), "analyze", boom)

    with pytest.raises(RuntimeError):
        gate.gate({"note": "anything"})
