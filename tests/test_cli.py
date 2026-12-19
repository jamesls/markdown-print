from __future__ import annotations

import tomllib
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from mdp.cli import main
from mdp.markdown import LeftAlignedMarkdown


def test_main_renders_markdown_to_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    markdown_file = tmp_path / "sample.md"
    markdown_file.write_text("# Title\n\nHello **world**\n", encoding="utf-8")

    exit_code = main([str(markdown_file), "--no-page"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Title" in captured.out
    assert "Hello world" in captured.out


def test_main_with_missing_file_exits_with_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_file = tmp_path / "missing.md"

    with pytest.raises(SystemExit) as exc_info:
        main([str(missing_file)])

    assert exc_info.value.code == 2
    captured = capsys.readouterr()
    assert "File not found" in captured.err


def test_main_version_prints_package_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])

    assert exc_info.value.code == 0
    pyproject = Path(__file__).parent.parent / "pyproject.toml"
    expected = tomllib.loads(pyproject.read_text())["project"]["version"]
    assert capsys.readouterr().out == f"mdp {expected}\n"


def test_markdown_headings_render_left_aligned() -> None:
    output = StringIO()
    console = Console(file=output, width=20, force_terminal=False)
    console.print(LeftAlignedMarkdown("### Hello"))

    rendered = output.getvalue().splitlines()
    heading_line = next(line for line in rendered if "Hello" in line)
    assert heading_line.startswith("### Hello")


def test_main_with_no_page_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    markdown_file = tmp_path / "sample.md"
    markdown_file.write_text("# Title\n\nContent\n", encoding="utf-8")

    exit_code = main([str(markdown_file), "--no-page"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Title" in captured.out


def test_main_with_no_center_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    markdown_file = tmp_path / "sample.md"
    markdown_file.write_text("# Title\n\nContent\n", encoding="utf-8")

    exit_code = main([str(markdown_file), "--no-center", "--no-page"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Title" in captured.out


def test_main_with_width_flag_limits_output_width(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    markdown_file = tmp_path / "sample.md"
    markdown_file.write_text(
        "This is a very long line " * 10,
        encoding="utf-8",
    )

    exit_code = main([
        str(markdown_file),
        "--width",
        "40",
        "--no-center",
        "--no-page",
    ])

    captured = capsys.readouterr()
    lines = captured.out.strip().split("\n")
    assert exit_code == 0
    assert all(len(line) <= 40 for line in lines)


def test_main_with_both_no_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    markdown_file = tmp_path / "sample.md"
    markdown_file.write_text("**Bold** text\n", encoding="utf-8")

    exit_code = main([str(markdown_file), "--no-page", "--no-center"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Bold" in captured.out


def test_default_reader_prints_plain_output_when_redirected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    markdown_file = tmp_path / "sample.md"
    markdown_file.write_text("Hello **world**", encoding="utf-8")
    assert main([str(markdown_file)]) == 0
    output = capsys.readouterr().out
    assert "Hello world" in output
    assert "\x1b" not in output


@pytest.mark.parametrize("width", ["0", "-1"])
def test_main_rejects_invalid_width(
    width: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        main(["unused.md", "--width", width])
    assert error.value.code == 2
    assert "--width must be greater than zero" in capsys.readouterr().err
