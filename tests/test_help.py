import re
import shlex

import pytest

from photo_metadata_purger.cli import EPILOG, build_parser, main


def read_help(capsys, argv):
    with pytest.raises(SystemExit) as stop:
        main(argv)
    assert stop.value.code == 0
    return capsys.readouterr().out


@pytest.mark.parametrize("option", ["-h", "--help"])
def test_help_covers_every_option(capsys, monkeypatch, option):
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")
    text = read_help(capsys, [option])
    for action in build_parser()._actions:
        for name in action.option_strings:
            assert name in text
    for part in ("examples:", "exit codes:", "Originals are never changed", "JPEG, PNG"):
        assert part in text
    assert max(map(len, text.splitlines())) <= 80


def test_examples_are_valid():
    examples = re.findall(r"^  (photo-purge .*?)   ", EPILOG, re.M)
    assert len(examples) == 6
    for example in examples:
        build_parser().parse_args(shlex.split(example)[1:])


def test_no_arguments_shows_help(capsys):
    assert main([]) == 2
    assert "examples:" in capsys.readouterr().out


def test_options_without_photos_are_an_error(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--show"])
    assert stop.value.code == 2
    assert "name at least one photo" in capsys.readouterr().err


def test_version(capsys):
    assert read_help(capsys, ["--version"]).startswith("photo-purge ")
