from __future__ import annotations

import pytest
import typer
from typer.exceptions import TyperException

from mutineer import __version__
from mutineer.cli import main
from mutineer.errors import ConfigError, EngineError, MutineerError, NeedsHumanError, RulesError


def test_help_lists_every_command(capsys):
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    for command in ("run", "recheck", "rules", "init"):
        assert command in out


@pytest.mark.rule("EXIT-002")
def test_no_arguments_shows_help(capsys):
    assert main([]) == 0
    assert "run" in capsys.readouterr().out


def test_version(capsys):
    assert main(["--version"]) == 0
    assert __version__ in capsys.readouterr().out


@pytest.mark.rule("EXIT-002")
@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (["bogus"], "Try 'mutineer --help'"),
        (["run", "--format", "nope"], "'nope'"),
        (["run", "--base"], "'--base' requires an argument"),
        (["run", "--no-such-flag"], "Try 'mutineer run --help'"),
        (["recheck", "--max-rounds", "zero"], "'zero'"),
        (["rules", "bogus"], "Try 'mutineer rules --help'"),
    ],
)
def test_usage_errors_exit_4(argv, says, capsys):
    assert main(argv) == 4
    captured = capsys.readouterr()
    assert says in captured.err
    assert captured.out == ""


def test_error_exit_codes():
    assert MutineerError.exit_code == 4
    for cls in (ConfigError, RulesError, EngineError):
        assert issubclass(cls, MutineerError)
        assert cls.exit_code == 4
    assert issubclass(NeedsHumanError, MutineerError)
    assert NeedsHumanError.exit_code == 3


@pytest.mark.rule("EXIT-002")
def test_mutineer_errors_set_the_exit_code(monkeypatch, capsys):
    import mutineer.cli as cli

    def boom(*args, **kwargs):
        raise NeedsHumanError("round cap reached; a human needs to look")

    command = cli.typer.main.get_command(cli.app)
    monkeypatch.setattr(type(command), "main", boom)
    assert main(["recheck"]) == 3
    assert "round cap reached" in capsys.readouterr().err


@pytest.mark.rule("EXIT-002")
@pytest.mark.parametrize(
    ("ending", "code", "err"),
    [
        (ConfigError("bad [tool.mutineer] base"), 4, "bad [tool.mutineer] base"),
        (NeedsHumanError("a human should review"), 3, "a human should review"),
        (typer.Abort(), 4, "Aborted"),
        (TyperException("bad call"), 4, "bad call"),
        (typer.Exit(3), 3, ""),
        (2, 2, ""),
        (None, 0, ""),
    ],
    ids=["config error", "round cap", "abort", "typer error", "explicit exit", "code", "no result"],
)
def test_every_way_a_command_ends_gives_an_exit_code(monkeypatch, capsys, ending, code, err):
    import mutineer.cli as cli

    def end(*args, **kwargs):
        if isinstance(ending, BaseException):
            raise ending
        return ending

    command = cli.typer.main.get_command(cli.app)
    monkeypatch.setattr(type(command), "main", end)
    assert main(["run"]) == code
    captured = capsys.readouterr()
    assert captured.out == ""
    assert err in captured.err if err else captured.err == ""


@pytest.mark.rule("EXIT-002")
def test_the_console_script_reads_the_command_line(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["mutineer", "bogus"])
    assert main() == 4
    assert "'bogus'" in capsys.readouterr().err
