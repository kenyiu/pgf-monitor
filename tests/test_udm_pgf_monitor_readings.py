"""The readings UDM's own YAML reader must agree with PyYAML on every committed manifest.

The model runs inside OSO's sandbox, where it reads registry/*.yaml with a small built-in parser
because PyYAML is not available there. `oso` and `pyarrow` are the platform's; stubs stand in so
the module imports offline. What is under test is the part that silently changes what is
measured: a manifest the parser reads differently from PyYAML.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest
import yaml

from scripts.deploy_udms import schema_of

UDM = Path("oso/pgf_monitor_readings.py")
MANIFESTS = sorted(Path("registry").glob("*.yaml"))


@pytest.fixture(scope="module")
def udm():
    stub = types.ModuleType("oso")
    stub.model = lambda **_: lambda fn: fn
    stub.Capabilities = lambda **kw: kw
    stub.Column = lambda **kw: kw
    stub.DataFrame = object
    stub.AsyncContext = object
    saved = {name: sys.modules.get(name) for name in ("oso", "pyarrow")}
    sys.modules["oso"] = stub
    sys.modules["pyarrow"] = types.ModuleType("pyarrow")
    try:
        spec = importlib.util.spec_from_file_location("pgf_monitor_readings", UDM)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for name, mod in saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
    return module


def test_there_are_manifests_to_compare():
    assert MANIFESTS


@pytest.mark.parametrize("path", MANIFESTS, ids=lambda p: p.name)
def test_parser_matches_pyyaml(udm, path):
    text = path.read_text()
    assert udm.parse_yaml(text) == yaml.safe_load(text)


def test_deploy_reads_the_declared_schema():
    names = [c["name"] for c in schema_of(UDM.read_text())]
    assert names[:4] == ["poll_slot", "observed_at", "team", "function_id"]
    assert "registry_sha" in names
