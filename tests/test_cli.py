from __future__ import annotations

from app import __version__
from app.cli import main


def test_cli_config_check_loads_cities(capsys) -> None:
    exit_code = main(["config-check"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Configuration check passed" in captured.out
    assert "default_city: nuremberg" in captured.out
    assert "cities: nuremberg, berlin, hamburg" in captured.out
    assert "simulation_mode: True" in captured.out
    assert "provider_mode: disabled" in captured.out


def test_cli_version(capsys) -> None:
    exit_code = main(["version"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert __version__ in captured.out
