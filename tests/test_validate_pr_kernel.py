from fpm.manifest import load_manifest
from scripts.validate_pr import validate_manifest


def test_catalogued_triple_passes_gate():
    head = load_manifest("tests/fixtures/chainsafe_oso.yaml")  # essential / Coord&Inc / Net data
    ok, md = validate_manifest(None, head, {"api.llama.fi"})
    assert ok is True


def test_uncatalogued_triple_fails_gate():
    head = load_manifest("tests/fixtures/chainsafe_oso.yaml")
    head.functions[0].sub_category = "made-up-subcat"
    ok, md = validate_manifest(None, head, {"api.llama.fi"})
    assert ok is False
    assert "sits in slot" in md
