"""Regression tests for the CLI entry points.

The bot is documented to be runnable as ``python -m weather_forecast`` and
via the ``weather-bot`` console script. Both must resolve to a callable
``main`` that delegates to :func:`weather_forecast.scheduler.main`.

Importing these modules must not raise ``ModuleNotFoundError`` — which is
the failure mode of the original empty stubs.

Note: ``weather_forecast.config`` eagerly validates settings on import
unless the ``_WEATHER_BOT_SKIP_IMPORT_VALIDATION`` env var is set (the
project-wide convention used by every other test that touches the
import chain).
"""

from __future__ import annotations

import importlib
import sys


def _reload(name: str, monkeypatch) -> object:
    """Import (or re-import) a module fresh, then return it.

    Forces a re-import so a previously-cached (failing) import does not
    mask a regression in another test.
    """
    sys.modules.pop(name, None)
    return importlib.import_module(name)


def test_cli_module_exposes_main(monkeypatch) -> None:
    """``weather_forecast.cli`` must expose ``main`` for the console script."""
    monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
    import weather_forecast.scheduler

    cli = _reload("weather_forecast.cli", monkeypatch)
    assert callable(cli.main)
    assert cli.main is weather_forecast.scheduler.main


def test_dunder_main_module_is_importable(monkeypatch) -> None:
    """``python -m weather_forecast`` must work, so ``__main__`` must import."""
    monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
    import weather_forecast.scheduler

    dunder_main = _reload("weather_forecast.__main__", monkeypatch)
    assert callable(dunder_main.main)
    assert dunder_main.main is weather_forecast.scheduler.main
