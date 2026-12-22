from __future__ import annotations

from pathlib import Path

from fpm.adapters.base import Adapter
from fpm.adapters.fixture import FixtureAdapter


class UnsupportedAdapterError(ValueError):
    """Raised when a manifest declares an adapter the runtime does not provide."""


def build_adapters(fixtures_dir: Path, oso_client=None) -> dict[str, Adapter]:
    registry: dict[str, Adapter] = {"fixture": FixtureAdapter(fixtures_dir)}
    if oso_client is not None:
        from fpm.adapters.published import PublishedReadingAdapter

        # Both manifest adapters are measured by the same hourly models, so both read back the
        # same published series.
        for name in ("oso", "oso-sql"):
            registry[name] = PublishedReadingAdapter(oso_client, name)

    class _Registry(dict):
        def __missing__(self, key: str):
            raise UnsupportedAdapterError(f"no adapter registered for {key!r}")

    return _Registry(registry)
