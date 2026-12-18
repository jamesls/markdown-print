from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
from rich.console import Console
from rich.text import Text
from textual import events
from textual.containers import VerticalScroll
from textual.geometry import Offset
from textual.pilot import Pilot
from textual.selection import Selection
from textual.widgets import Input, OptionList

from mdp import DEFAULT_CONSOLE_THEME
from mdp.markdown import SelectableMarkdown
from mdp.reader import (
    CommentBox,
    Document,
    Reader,
    SourceMap,
    Status,
    copy_native,
    find_headings,
    find_quote,
    render_text,
)


def make_reader(
    text: str, *, width: int = 40, path: Path | None = None
) -> tuple[Reader, Mock]:
    clipboard = Mock(spec=Callable[[str], bool], return_value=True)
    reader = Reader(
        SelectableMarkdown(text),
        Console(theme=DEFAULT_CONSOLE_THEME),
        clipboard,
        width=width,
        path=path,
    )
    return reader, clipboard


async def drag_like_a_terminal(
    pilot: Pilot[None], start: tuple[int, int], end: tuple[int, int]
) -> None:
    """Drag across document offsets the way a terminal reports it.

    The pilot skips the app's event handling, which is what turns a
    release on the widget that was pressed into a click.
    """
    reader = pilot.app
    region = reader.query_one(Document).region
    for event_class, (x, y) in [
        (events.MouseDown, start),
        (events.MouseMove, end),
        (events.MouseUp, end),
    ]:
        x, y = x + region.x, y + region.y
        reader.post_message(
            event_class(None, x, y, 0, 0, 1, False, False, False, x, y)
        )
        await pilot.pause()


@pytest.mark.parametrize("reverse", [False, True])
def test_drag_copies_partial_lines_without_centering_spaces(
    reverse: bool,
) -> None:
    async def scenario() -> None:
        reader, clipboard = make_reader("First line  \nSecond line")
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            assert reader.query_one(Document).region.x == 30
            start, end = (2, 0), (6, 1)
            if reverse:
                start, end = end, start
            await pilot.mouse_down(Document, offset=start)
            await pilot.hover(Document, offset=end)
            await pilot.mouse_up(Document, offset=end)
            clipboard.assert_called_once_with("rst line\nSecond")
            await pilot.press("ctrl+c", "y")
            assert clipboard.call_count == 3
            await pilot.press("escape", "ctrl+c")
            assert clipboard.call_count == 3
            assert reader.query_one(Document).text_selection is None

    asyncio.run(scenario())


def test_drag_unicode_uses_characters_instead_of_terminal_cells() -> None:
    async def scenario() -> None:
        reader, clipboard = make_reader("A 界 café 🙂 Z")
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.mouse_down(Document, offset=(2, 0))
            await pilot.hover(Document, offset=(12, 0))
            await pilot.mouse_up(Document, offset=(12, 0))
            clipboard.assert_called_once_with("界 café 🙂")

    asyncio.run(scenario())


def test_copy_preserves_code_indentation_and_blank_lines() -> None:
    async def scenario() -> None:
        reader, clipboard = make_reader(
            "```python\ndef f():\n    return 42\n\nprint(f())\n```"
        )
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            document = reader.query_one(Document)
            reader.screen.selections = {
                document: Selection(Offset(1, 1), Offset(11, 4))
            }
            await pilot.press("ctrl+c")
            clipboard.assert_called_once_with(
                "def f():\n    return 42\n\nprint(f())"
            )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "markdown",
    [
        "- item\n\n  ```python\n  def f():\n      return 42\n  ```",
        "> quote\n>\n> ```python\n> def f():\n>     return 42\n> ```",
        (
            "- outer\n\n  - inner\n\n"
            "    ```python\n    def f():\n        return 42\n    ```"
        ),
    ],
    ids=["list", "quote", "nested-list"],
)
@pytest.mark.parametrize("start_column", [0, 2])
def test_copy_removes_layout_padding_from_nested_code(
    markdown: str, start_column: int
) -> None:
    async def scenario() -> None:
        reader, clipboard = make_reader(markdown)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            rows = reader.document_text.plain.split("\n")
            first = next(i for i, row in enumerate(rows) if "def f()" in row)
            end = rows[first + 1].index("42") + 2
            document = reader.query_one(Document)
            reader.screen.selections = {
                document: Selection(
                    Offset(start_column, first), Offset(end, first + 1)
                )
            }
            await pilot.press("ctrl+c")
            clipboard.assert_called_once_with("def f():\n    return 42")

    asyncio.run(scenario())


def test_resize_reflows_text_and_clears_stale_selection() -> None:
    async def scenario() -> None:
        reader, clipboard = make_reader("word " * 50)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.mouse_down(Document, offset=(0, 0))
            await pilot.mouse_up(Document, offset=(4, 0))
            clipboard.assert_called_with("word")
            await pilot.resize_terminal(25, 20)
            await pilot.pause()
            document = reader.query_one(Document)
            assert reader.rendered_width == document.size.width
            assert reader.rendered_width <= 25
            assert document.text_selection is None
            assert all(
                len(line) <= 25
                for line in reader.document_text.plain.splitlines()
            )
            await pilot.mouse_down(Document, offset=(0, 0))
            await pilot.mouse_up(Document, offset=(4, 0))
            clipboard.assert_called_with("word")
            assert clipboard.call_count == 2

    asyncio.run(scenario())


def test_selection_after_scrolling_copies_visible_document_lines() -> None:
    async def scenario() -> None:
        text = "  \n".join(f"Line {i}" for i in range(100))
        reader, clipboard = make_reader(text)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            await pilot.press("space")
            await pilot.pause()
            viewport = reader.query_one(VerticalScroll)
            assert viewport.scroll_y > 0
            first_line = int(viewport.scroll_y)
            left = reader.query_one(Document).region.x
            await pilot.mouse_down(offset=(left, 0))
            await pilot.mouse_up(offset=(left + 7, 1))
            clipboard.assert_called_once_with(
                f"Line {first_line}\nLine {first_line + 1}"
            )
            await pilot.press("g")
            assert viewport.scroll_y == 0
            await pilot.press("G")
            assert viewport.scroll_y == viewport.max_scroll_y

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("forward", "back"),
    [("space", "b"), ("f", "b"), ("ctrl+f", "ctrl+b")],
)
def test_page_keys_scroll_a_screen_like_less(forward: str, back: str) -> None:
    async def scenario() -> None:
        text = "  \n".join(f"Line {i}" for i in range(100))
        reader, _ = make_reader(text)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            viewport = reader.query_one(VerticalScroll)
            await pilot.press(forward, forward)
            assert viewport.scroll_y == 2 * (viewport.size.height - 1)
            await pilot.press(back)
            assert viewport.scroll_y == viewport.size.height - 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("edge", "copies_pointer_line"),
    [("left", False), ("right", True), ("scrollbar", True)],
)
@pytest.mark.parametrize("scrolled", [False, True])
def test_drag_beside_text_selects_to_the_pointer_line(
    edge: str, copies_pointer_line: bool, scrolled: bool
) -> None:
    async def scenario() -> None:
        text = "  \n".join(f"Line {i}" for i in range(100))
        reader, clipboard = make_reader(text)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            if scrolled:
                await pilot.press("space")
                await pilot.pause()
            first = int(reader.query_one(VerticalScroll).scroll_y)
            region = reader.query_one(Document).region
            x = {
                "left": region.x - 5,
                "right": region.right + 5,
                "scrollbar": reader.screen.size.width - 1,
            }[edge]
            await pilot.mouse_down(offset=(region.x, 0))
            await pilot.hover(offset=(region.x + 4, 1))
            await pilot.hover(offset=(x, 2))
            await pilot.mouse_up(offset=(x, 2))
            lines = [f"Line {first}", f"Line {first + 1}"]
            if copies_pointer_line:
                lines.append(f"Line {first + 2}")
            clipboard.assert_called_once_with("\n".join(lines))

    asyncio.run(scenario())


def test_drag_up_beside_text_selects_from_the_pointer_line_start() -> None:
    async def scenario() -> None:
        text = "  \n".join(f"Line {i}" for i in range(100))
        reader, clipboard = make_reader(text)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            region = reader.query_one(Document).region
            await pilot.mouse_down(offset=(region.x + 3, 2))
            await pilot.hover(offset=(region.x + 1, 1))
            await pilot.hover(offset=(region.x - 5, 0))
            await pilot.mouse_up(offset=(region.x - 5, 0))
            clipboard.assert_called_once_with("Line 0\nLine 1\nLine")

    asyncio.run(scenario())


@pytest.mark.parametrize("search", [False, True])
def test_drag_below_viewport_stops_at_last_visible_line(search: bool) -> None:
    async def scenario() -> None:
        text = "  \n".join(f"Line {i}" for i in range(100))
        reader, clipboard = make_reader(text)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            if search:
                await pilot.press("slash")
                await pilot.pause()
            visible_lines = reader.query_one(VerticalScroll).region.height
            left = reader.query_one(Document).region.x
            await pilot.mouse_down(offset=(left, 0))
            await pilot.hover(offset=(left + 4, 1))
            await pilot.hover(offset=(left + 4, 19))
            await pilot.mouse_up(offset=(left + 4, 19))
            clipboard.assert_called_once_with(
                "\n".join(f"Line {i}" for i in range(visible_lines))
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("edge", ["margin", "scrollbar"])
def test_drag_outside_text_after_a_drag_does_not_copy_again(
    edge: str,
) -> None:
    async def scenario() -> None:
        text = "  \n".join(f"Line {i}" for i in range(100))
        reader, clipboard = make_reader(text)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            left = reader.query_one(Document).region.x
            await pilot.mouse_down(offset=(left, 0))
            await pilot.mouse_up(offset=(left + 4, 0))
            clipboard.assert_called_once_with("Line")
            x = {
                "margin": left - 5,
                "scrollbar": reader.screen.size.width - 1,
            }[edge]
            await pilot.mouse_down(offset=(x, 1))
            await pilot.hover(offset=(left + 3, 5))
            await pilot.mouse_up(offset=(left + 3, 5))
            clipboard.assert_called_once_with("Line")
            scrolled = reader.query_one(VerticalScroll).scroll_y > 0
            assert scrolled == (edge == "scrollbar")

    asyncio.run(scenario())


def test_comments_save_the_selected_source_lines_as_json(
    tmp_path: Path,
) -> None:
    markdown = (
        "# Plan\n\nShip it on Monday\nafter the review\nwith the team.\n\n"
        "```python\ndef f():\n    return 42\n```\n"
    )
    path = tmp_path / "plan.md"
    path.write_text(markdown, encoding="utf-8")
    saved = tmp_path / "plan.md.comments.json"

    async def scenario() -> None:
        reader, _ = make_reader(markdown, path=path)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            box = reader.query_one(CommentBox)
            await pilot.press("c")
            assert not box.display
            assert "Select text" in str(reader.query_one(Status).content)
            rows = reader.document_text.plain.split("\n")
            # The paragraph wraps differently from its source, so select
            # from "after" on source line 4 through "with" on line 5.
            row = next(i for i, r in enumerate(rows) if "after" in r)
            start = rows[row].index("after")
            await pilot.mouse_down(Document, offset=(start, row))
            await pilot.hover(Document, offset=(start + 21, row))
            await pilot.mouse_up(Document, offset=(start + 21, row))
            await pilot.press("c")
            assert box.has_focus
            assert box.border_title == "Comment on lines 4-5"
            # Reader shortcuts such as q type text instead of quitting.
            await pilot.press(*"Too", "space", *"quick", "ctrl+j", *"Why?")
            # Typing clears the selection but keeps the quoted text marked.
            content = reader.query_one(Document).content
            assert isinstance(content, Text)
            assert [
                content.plain[start:end].rstrip()
                for start, end, style in content.spans
                if style == "reverse"
            ] == ["after the review with"]
            await pilot.press("enter")
            assert not box.display
            assert "Saved comment 1" in str(reader.query_one(Status).content)
            code = next(i for i, r in enumerate(rows) if "return 42" in r)
            await pilot.mouse_down(Document, offset=(5, code))
            await pilot.mouse_up(Document, offset=(11, code))
            await pilot.press("c", *"Use", "space", *"43", "enter")
            # Saving with no text closes the box without a comment.
            await pilot.mouse_down(Document, offset=(start, row))
            await pilot.mouse_up(Document, offset=(start + 5, row))
            await pilot.press("c", "space", "enter")
            assert not box.display

    asyncio.run(scenario())
    review = json.loads(saved.read_text(encoding="utf-8"))
    assert review["document"] == "plan.md"
    assert [
        {k: v for k, v in c.items() if k != "created_at"}
        for c in review["comments"]
    ] == [
        {
            "id": 1,
            "start_line": 4,
            "end_line": 5,
            "quote": "after the review with",
            "comment": "Too quick\nWhy?",
        },
        {
            "id": 2,
            "start_line": 9,
            "end_line": 9,
            "quote": "return",
            "comment": "Use 43",
        },
    ]


def test_saved_comments_are_marked_and_can_be_edited_or_deleted(
    tmp_path: Path,
) -> None:
    markdown = "Ship it on Monday\n\nShip it on Monday after the review.\n"
    path = tmp_path / "plan.md"
    saved = tmp_path / "plan.md.comments.json"
    # The second quote was taken at another width, so it wraps elsewhere.
    comments = [
        {"id": 1, "start_line": 3, "end_line": 3, "quote": "Ship it"},
        {
            "id": 2,
            "start_line": 3,
            "end_line": 3,
            "quote": "Monday after\nthe",
        },
        {"id": 3, "start_line": 9, "end_line": 9, "quote": "Gone text"},
    ]
    for comment in comments:
        comment["comment"] = f"Note {comment['id']}"
    saved.write_text(
        json.dumps({"document": "plan.md", "comments": comments}),
        encoding="utf-8",
    )

    def underlined(reader: Reader) -> list[tuple[int, str]]:
        content = reader.query_one(Document).content
        assert isinstance(content, Text)
        return [
            (content.plain.count("\n", 0, start), content.plain[start:end])
            for start, end, style in content.spans
            if style == "underline"
        ]

    async def scenario() -> None:
        reader, _ = make_reader(markdown, width=20, path=path)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            # Only the second paragraph's "Ship it" is from line 3, and a
            # mark that wraps leaves out the padding at the end of the row.
            assert underlined(reader) == [
                (2, "Ship it"),
                (2, "Monday"),
                (3, "after the"),
            ]
            assert "3 comments" in str(reader.query_one(Status).content)
            box = reader.query_one(CommentBox)
            # Dragging across marked text selects it instead of opening it.
            await drag_like_a_terminal(pilot, (0, 2), (4, 2))
            assert reader.query_one(Document).text_selection is not None
            assert not box.display
            await pilot.press("escape")
            await drag_like_a_terminal(pilot, (2, 0), (2, 0))
            assert not box.display
            # A blank row isn't the start of the marked row below it, and
            # the space past a row's end isn't part of the comment that
            # wraps from it.
            await drag_like_a_terminal(pilot, (2, 1), (2, 1))
            await drag_like_a_terminal(pilot, (19, 2), (19, 2))
            assert not box.display
            await drag_like_a_terminal(pilot, (2, 2), (2, 2))
            assert box.display
            assert box.border_title == "Comment 1 on line 3"
            assert box.text == "Note 1"
            await pilot.press("!", "enter")
            assert not box.display
            assert "Saved comment 1" in str(reader.query_one(Status).content)
            await pilot.click(Document, offset=(2, 3))
            assert box.text == "Note 2"
            await pilot.press("ctrl+d")
            assert not box.display
            assert [text for _, text in underlined(reader)] == ["Ship it"]
            assert "2 comments" in str(reader.query_one(Status).content)

    asyncio.run(scenario())
    review = json.loads(saved.read_text(encoding="utf-8"))
    assert [(c["id"], c["comment"]) for c in review["comments"]] == [
        (1, "Note 1!"),
        (3, "Note 3"),
    ]
    assert review["comments"][0]["quote"] == "Ship it"
    assert "updated_at" in review["comments"][0]


def test_comment_list_jumps_to_comments_in_reading_order(
    tmp_path: Path,
) -> None:
    # Paragraph i is on source line 2i + 1.
    markdown = "\n\n".join(f"Para {i} words" for i in range(60))
    path = tmp_path / "long.md"
    saved = tmp_path / "long.md.comments.json"
    comments = [
        # Saved before two lines were added above it.
        (1, 99, "Para 50 words", "Far down\nsecond line"),
        (2, 7, "Para 3 words", "Near top"),
        (3, 9, "Deleted text", "Gone"),
    ]
    saved.write_text(
        json.dumps({
            "document": "long.md",
            "comments": [
                {
                    "id": i,
                    "start_line": line,
                    "end_line": line,
                    "quote": quote,
                    "comment": comment,
                }
                for i, line, quote, comment in comments
            ],
        }),
        encoding="utf-8",
    )

    async def scenario() -> None:
        reader, _ = make_reader(markdown, path=path)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            comment_list = reader.query_one("#comment-list", OptionList)
            box = reader.query_one(CommentBox)
            viewport = reader.query_one(VerticalScroll)
            await pilot.press("C")
            assert comment_list.has_focus
            assert [
                str(comment_list.get_option_at_index(i).prompt)
                for i in range(comment_list.option_count)
            ] == ["L7  Near top", "L101  Far down", "L9 (text gone)  Gone"]
            assert comment_list.highlighted == 0
            await pilot.press("j", "enter")
            await pilot.pause()
            assert not comment_list.display
            assert box.border_title == "Comment 1 on line 101"
            assert box.text == "Far down\nsecond line"
            rows = reader.document_text.plain.split("\n")
            row = next(i for i, r in enumerate(rows) if "Para 50 " in r)
            top = int(viewport.scroll_y)
            assert top <= row < top + viewport.size.height
            # Reopening starts at the first comment in view.
            await pilot.press("escape", "C")
            assert comment_list.highlighted == 1
            await pilot.press("j", "enter")
            assert box.text == "Gone"
            assert "no longer in the document" in str(
                reader.query_one(Status).content
            )
            await pilot.press("ctrl+d", "C")
            assert comment_list.option_count == 2

    asyncio.run(scenario())
    review = json.loads(saved.read_text(encoding="utf-8"))
    assert [c["id"] for c in review["comments"]] == [1, 2]


def test_comment_box_keeps_its_text_and_mark(tmp_path: Path) -> None:
    path = tmp_path / "plan.md"

    async def scenario() -> None:
        reader, clipboard = make_reader(
            "Ship it on Monday after the review with the team today.",
            path=path,
        )
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            # Select "team" on the second row, which moves as it rewraps.
            await drag_like_a_terminal(pilot, (4, 1), (8, 1))
            await pilot.press("c", *"Hi")
            box = reader.query_one(CommentBox)
            # Ctrl+D deletes saved comments; an unsaved one keeps its text.
            await pilot.press("ctrl+d")
            assert box.display
            assert box.text == "Hi"
            # Ctrl+C copies from the box, not the document.
            clipboard.reset_mock()
            box.select_all()
            await pilot.press("ctrl+c")
            clipboard.assert_called_once_with("Hi")
            # Rewrapping keeps the text the comment is about marked.
            await pilot.resize_terminal(30, 20)
            await pilot.pause()
            assert reader.rendered_width < 40
            content = reader.query_one(Document).content
            assert isinstance(content, Text)
            assert (
                " ".join(
                    content.plain[start:end]
                    for start, end, style in content.spans
                    if style == "reverse"
                )
                == "team"
            )

    asyncio.run(scenario())
    assert not path.with_name("plan.md.comments.json").exists()


@pytest.mark.parametrize(
    ("markdown", "text", "line"),
    [
        ("Use `foo\nbar` here\nnext line", "next line", 3),
        ("A <span\nclass=x>b</span> c\nnext line", "next line", 3),
        ("![alt\ntext](x.png) after\nnext line", "next line", 3),
        ("Intro\n\n![diagram](x.png)", "diagram", 3),
    ],
    ids=["code-span", "html", "image-alt", "image"],
)
def test_source_lines_follow_markup_that_spans_lines(
    markdown: str, text: str, line: int
) -> None:
    source = SourceMap(
        render_text(SelectableMarkdown(markdown), Console(), 60)
    )
    start = source.content.index(text)
    assert source.lines(start, start + len(text)) == (line, line)


def test_quotes_leave_out_layout_and_match_at_another_width() -> None:
    markdown = "Intro\n\n> alpha beta gamma delta epsilon zeta\n"

    def source(width: int) -> SourceMap:
        return SourceMap(
            render_text(SelectableMarkdown(markdown), Console(), width)
        )

    narrow = source(20)
    start = narrow.content.index("alpha")
    quote = narrow.quote(start, len(narrow.plain))
    assert quote == "alpha beta gamma\ndelta epsilon\nzeta"
    wide = source(60)
    span = find_quote(
        wide, {"id": 1, "start_line": 3, "end_line": 3, "quote": quote}
    )
    assert span is not None
    assert (
        wide.plain[span[0] : span[1]] == "alpha beta gamma delta epsilon zeta"
    )


def test_find_quote_follows_text_the_author_moved() -> None:
    comment = {"id": 1, "start_line": 3, "end_line": 3, "quote": "on Monday"}
    filler = "\n\n".join(f"Filler {i}" for i in range(10))
    # Text added above moves the paragraph from line 3 to line 5, and a
    # later paragraph says the same words farther away.
    markdown = (
        f"Intro.\n\nAdded above.\n\nShip it on Monday.\n\n{filler}"
        "\n\nNot on Monday."
    )
    source = SourceMap(
        render_text(SelectableMarkdown(markdown), Console(), 40)
    )
    span = find_quote(source, comment)
    assert span is not None
    assert source.lines(*span) == (5, 5)


def test_comment_keeps_an_unreadable_comments_file(tmp_path: Path) -> None:
    path = tmp_path / "notes.md"
    saved = tmp_path / "notes.md.comments.json"
    saved.write_text("not json", encoding="utf-8")

    async def scenario() -> None:
        reader, _ = make_reader("Hello world", path=path)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.mouse_down(Document, offset=(0, 0))
            await pilot.mouse_up(Document, offset=(5, 0))
            await pilot.press("c", *"Hi", "enter")
            assert reader.query_one(CommentBox).text == "Hi"
            assert reader.query_one(CommentBox).display
            assert "Not saved" in str(reader.query_one(Status).content)

    asyncio.run(scenario())
    assert saved.read_text(encoding="utf-8") == "not json"


def test_status_shows_reading_time_left_from_the_top_line() -> None:
    async def scenario() -> None:
        code = "```python\n" + "print('hello world', 1, 2, 3)\n" * 60 + "```"
        # 200 items of 10 counted words each; the rendered list numbers and
        # the code block don't count toward the 10 minute total.
        items = "\n".join(
            f"{i + 1}. Line {i} " + "word " * 8 for i in range(200)
        )
        reader = Reader(
            SelectableMarkdown(f"{code}\n\n{items}"),
            Console(theme=DEFAULT_CONSOLE_THEME),
            Mock(spec=Callable[[str], bool]),
            stats="2,000 words • ~10 min read",
            word_count=2000,
        )
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            status = reader.query_one(Status)
            rows = reader.document_text.plain.split("\n")
            viewport = reader.query_one(VerticalScroll)
            for line, left in [(0, 10), (119, 5), (120, 4)]:
                row = next(
                    i for i, text in enumerate(rows) if f"Line {line} " in text
                )
                viewport.scroll_to(y=row, animate=False)
                await pilot.pause()
                assert str(status.content) == (
                    f"2,000 words • ~10 min read • ~{left} min left"
                )
            # The last screen still has 19 lines of 10 words to read.
            await pilot.press("G")
            assert str(status.content).endswith("~1 min left")

    asyncio.run(scenario())


def test_clipboard_fallback_sends_text_to_terminal() -> None:
    async def scenario() -> None:
        reader, clipboard = make_reader("Hello world")
        clipboard.return_value = False
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.mouse_down(Document, offset=(0, 0))
            await pilot.mouse_up(Document, offset=(5, 0))
            assert reader.clipboard == "Hello"
            assert "Copy sent to terminal" in str(
                reader.query_one(Status).content
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("native", [True, False])
def test_search_pastes_the_copied_selection(native: bool) -> None:
    async def scenario() -> None:
        reader, clipboard = make_reader("Hello world")
        clipboard.return_value = native
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.mouse_down(Document, offset=(0, 0))
            await pilot.mouse_up(Document, offset=(5, 0))
            clipboard.assert_called_once_with("Hello")
            await pilot.press("slash", "ctrl+v")
            assert reader.query_one(Input).value == "Hello"

    asyncio.run(scenario())


def test_search_accepts_reader_shortcuts_as_text_and_finds_matches() -> None:
    async def scenario() -> None:
        text = "  \n".join(["hay"] * 30 + ["query"] + ["hay"] * 30)
        reader, clipboard = make_reader(text)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.press("slash", "q", "u", "e", "r", "y")
            assert reader.query_one(Input).value == "query"
            await pilot.press("enter")
            assert reader.match_line == 30
            assert reader.query_one(VerticalScroll).scroll_y == 30
            clipboard.assert_not_called()
            await pilot.press("n")
            assert reader.match_line == 30

    asyncio.run(scenario())


def test_contents_lists_headings_and_jumps_to_the_selected_one() -> None:
    async def scenario() -> None:
        filler = "\n\n".join(f"Filler {i}" for i in range(30))
        long_title = "A long heading that wraps across lines"
        text = (
            f"# Title\n\n{filler}\n\n## {long_title}\n\n{filler}\n\n"
            f"# Second\n\n{filler}\n\n### Deep\n\n{filler}"
        )
        reader, _ = make_reader(text, width=20)
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            contents = reader.query_one("#contents", OptionList)
            assert not contents.display
            await pilot.press("t")
            assert contents.display
            assert contents.has_focus
            assert [
                str(contents.get_option_at_index(i).prompt)
                for i in range(contents.option_count)
            ] == ["Title", f"  {long_title}", "Second", "    Deep"]
            assert contents.highlighted == 0
            await pilot.press("j", "enter")
            assert not contents.display
            viewport = reader.query_one(VerticalScroll)
            rows = reader.document_text.plain.split("\n")
            assert rows[int(viewport.scroll_y)].startswith("## A long")
            # Jumping to an H1 shows its panel's top border, and reopening
            # starts at that section rather than the one before it.
            await pilot.press("t", "j", "enter")
            assert "Second" in rows[int(viewport.scroll_y) + 1]
            await pilot.press("t")
            assert contents.highlighted == 2
            # Resizing while open keeps the place, so Enter still jumps.
            await pilot.resize_terminal(60, 20)
            await pilot.pause()
            await pilot.press("k", "enter")
            assert not contents.display
            rows = reader.document_text.plain.split("\n")
            assert rows[int(viewport.scroll_y)].startswith("## A long")
            await pilot.press("t", "t")
            assert not contents.display
            assert viewport.has_focus

    asyncio.run(scenario())


def test_contents_cursor_uses_reverse_video_of_terminal_colors() -> None:
    async def scenario() -> None:
        reader, _ = make_reader("# One\n\n## Two\n\n## Three")
        async with reader.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            await pilot.press("t", "j")
            await pilot.pause()
            contents = reader.query_one("#contents", OptionList)

            def row_styles(y: int) -> set[tuple[bool, bool, bool]]:
                return {
                    (
                        bool(segment.style.reverse),
                        segment.style.color is not None
                        and segment.style.color.is_default,
                        segment.style.bgcolor is not None
                        and segment.style.bgcolor.is_default,
                    )
                    for segment in contents.render_line(y)
                    if segment.style is not None
                }

            assert row_styles(1) == {(True, True, True)}
            assert row_styles(0) == row_styles(2) == {(False, True, True)}

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        ("### First line\n\nbody", [(3, "First line")]),
        ("- ### A\n- ### B", [(3, "A"), (3, "B")]),
        ("> ## A\n> ### B", [(2, "A"), (3, "B")]),
    ],
    ids=["first-row", "list", "quote"],
)
def test_find_headings_lists_each_heading_once(
    markdown: str, expected: list[tuple[int, str]]
) -> None:
    rendered = render_text(SelectableMarkdown(markdown), Console(), 40)
    assert [
        (level, title) for _, level, title in find_headings(rendered)
    ] == expected


def test_render_text_preserves_styles_and_indentation_without_padding() -> (
    None
):
    rendered = render_text(
        Text("    indented\n\nplain", style="bold"), Console(), 40
    )
    assert rendered.plain == "    indented\n\nplain"
    assert rendered.spans


def test_copy_native_transfers_exact_utf8_text(tmp_path: Path) -> None:
    destination = tmp_path / "clipboard.txt"
    command = [
        sys.executable,
        "-c",
        (
            "import pathlib, sys; "
            "pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())"
        ),
        str(destination),
    ]
    text = "界\n    indented\n"
    assert copy_native(text, command=command)
    assert destination.read_bytes() == text.encode("utf-8")


@pytest.mark.parametrize(
    "command", [[], ["/does/not/exist"], [sys.executable, "-c", "exit(1)"]]
)
def test_copy_native_reports_unavailable_or_failed_command(
    command: list[str],
) -> None:
    assert not copy_native("text", command=command)
