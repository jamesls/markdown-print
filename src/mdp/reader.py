from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from bisect import bisect_right
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import ClassVar

from rich.console import Console, RenderableType
from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import VerticalScroll
from textual.driver import Driver
from textual.geometry import Offset, Region
from textual.message import Message
from textual.reactive import var
from textual.screen import Screen
from textual.selection import Selection
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Input, OptionList, Static, TextArea

from mdp import WORD_PATTERN, reading_minutes
from mdp.comments import (
    Comment,
    add_comment,
    comments_path,
    delete_comment,
    edit_comment,
    load_comments,
)


def clipboard_command() -> list[str]:
    """Find a local clipboard writer; remote sessions use terminal copying."""
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return []
    candidates: list[list[str]] = []
    if sys.platform == "darwin":
        candidates.append(["pbcopy"])
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates.append(["wl-copy"])
    if os.environ.get("DISPLAY"):
        candidates.extend([
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        ])
    for command in candidates:
        executable = shutil.which(command[0])
        if executable:
            return [executable, *command[1:]]
    return []


def copy_native(text: str, *, command: list[str]) -> bool:
    """Return whether a native clipboard command accepted the text."""
    if not command:
        return False
    try:
        result = subprocess.run(
            command,
            input=text.encode("utf-8"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def render_text(
    renderable: RenderableType, console: Console, width: int
) -> Text:
    """Render styled lines before the reader applies its centering layout."""
    lines = console.render_lines(
        renderable, console.options.update(width=width), pad=False
    )
    result = Text()
    for index, segments in enumerate(lines):
        if index:
            result.append("\n")
        line = Text()
        for segment in segments:
            if not segment.control:
                line.append(segment.text, segment.style)
        result.append_text(line)
    return result


def code_indent(line: Text) -> int:
    """Return the column where code begins, or 0 outside a code block.

    Code blocks nested in lists or quotes follow that layout's padding, so
    the code starts after the enclosing padding and Rich's one-column code
    padding rather than at a fixed column.
    """
    starts = [
        start
        for start, _, style in line.spans
        if isinstance(style, Style) and style.meta.get("mdp_code")
    ]
    return min(starts) + 1 if starts else 0


def find_headings(text: Text) -> list[tuple[int, int, str]]:
    """Return the first row, level, and title of each rendered heading."""
    headings: list[tuple[int, int, str]] = []
    seen: set[int] = set()
    for row, line in enumerate(text.split("\n", allow_blank=True)):
        for _, _, style in line.spans:
            if not isinstance(style, Style):
                continue
            heading = style.meta.get("mdp_heading")
            # A heading that wraps tags several rows; list it at its first.
            if heading and heading[0] not in seen:
                seen.add(heading[0])
                headings.append((row, heading[1], heading[2]))
    return headings


class SourceMap:
    """Where each part of the rendered text is in the Markdown source.

    It's built once per render, so finding the source of any range of
    the document doesn't scan the whole document again.
    """

    def __init__(self, text: Text) -> None:
        self.plain = text.plain
        # Each rendered segment is its own span, so spans don't overlap
        # and sort by where they start.
        self.spans = sorted(
            (start, end, style.meta["mdp_lines"])
            for start, end, style in text.spans
            if isinstance(style, Style) and style.meta.get("mdp_lines")
        )
        self.starts = [start for start, _, _ in self.spans]
        self.row_starts = [0]
        self.row_starts.extend(m.end() for m in re.finditer("\n", self.plain))
        # The text with layout, such as quote bars, list bullets, table
        # rules, and padding, replaced by NUL. Only source text is left to
        # quote or match, so a quote matches wherever its text rewraps.
        content = list(re.sub("[^\n]", "\0", self.plain))
        for start, end, _ in self.spans:
            content[start:end] = self.plain[start:end]
        self.content = "".join(content)

    def index(self, offset: Offset) -> int:
        """Return the index of a row and column, clamped to the text."""
        y = min(offset.y, len(self.row_starts) - 1)
        row_end = (
            self.row_starts[y + 1] - 1
            if y + 1 < len(self.row_starts)
            else len(self.plain)
        )
        return min(self.row_starts[y] + offset.x, row_end)

    def row(self, index: int) -> int:
        """Return the row of an index."""
        return bisect_right(self.row_starts, index) - 1

    def lines(self, start: int, end: int) -> tuple[int, int] | None:
        """Return the first and last source lines of the text in a range.

        Spaces and layout don't count, so a range of only those returns
        None.
        """
        found: list[int] = []
        index = max(0, bisect_right(self.starts, start) - 1)
        while index < len(self.spans):
            span_start, span_end, lines = self.spans[index]
            if span_start >= end:
                break
            if (
                span_end > start
                and self.plain[
                    max(span_start, start) : min(span_end, end)
                ].strip()
            ):
                found.extend(lines)
            index += 1
        return (min(found), max(found)) if found else None

    def quote(self, start: int, end: int) -> str:
        """Return the source text in a range, one line per rendered row.

        Layout at either end of a row is left out, and layout within a
        row, such as between table cells, becomes a space.
        """
        rows = (
            re.sub("\0+", " ", row.strip("\0")).rstrip()
            for row in self.content[start:end].split("\n")
        )
        return "\n".join(row for row in rows if row)


def find_quote(source: SourceMap, comment: Comment) -> tuple[int, int] | None:
    """Return where a comment's quoted text is in the rendered document.

    The document may have rewrapped since the comment was written, so any
    run of whitespace or layout matches any other. A match on the
    comment's source lines wins; when there's none, such as after the
    author added text above it, the match nearest those lines. Returns
    None when the text is no longer there.
    """
    quote = comment.get("quote")
    if not isinstance(quote, str) or not quote.split():
        return None
    pattern = r"[\s\0]+".join(re.escape(word) for word in quote.split())
    start_line, end_line = comment.get("start_line"), comment.get("end_line")
    if not isinstance(start_line, int) or not isinstance(end_line, int):
        match = re.search(pattern, source.content)
        return match.span() if match else None
    nearest: tuple[int, tuple[int, int]] | None = None
    for match in re.finditer(pattern, source.content):
        lines = source.lines(*match.span())
        if lines is None:
            continue
        if lines[0] <= end_line and lines[1] >= start_line:
            return match.span()
        distance = min(abs(lines[0] - start_line), abs(lines[1] - end_line))
        if nearest is None or distance < nearest[0]:
            nearest = (distance, match.span())
    return nearest[1] if nearest else None


def saved_lines(comment: Comment) -> tuple[int, int] | None:
    """Return the source lines a comment was saved with, if it has them."""
    first, last = comment.get("start_line"), comment.get("end_line")
    if isinstance(first, int) and isinstance(last, int):
        return first, last
    return None


def comment_label(
    comment: Comment, lines: tuple[int, int] | None, found: bool
) -> Text:
    """Return a comment's entry in the comment list."""
    where = ""
    if lines:
        where = (
            f"L{lines[0]}"
            if lines[0] == lines[1]
            else f"L{lines[0]}-{lines[1]}"
        )
    if not found:
        where += " (text gone)"
    summary = str(comment.get("comment", "")).strip().split("\n")[0]
    return Text.assemble((where.strip(), "bold"), "  ", summary)


def mark(text: Text, start: int, end: int, style: str) -> None:
    """Style the text from `start` to `end` without the padding of rows."""
    # A span that wraps also covers the spaces that pad out its rows.
    for run in re.finditer(r"\S(?:.*\S)?", text.plain[start:end]):
        text.stylize(style, start + run.start(), start + run.end())


class CommentBox(TextArea):
    """Enter saves the comment; Ctrl+J starts a new line.

    Shift+Enter starts one too, in terminals that report it apart from
    Enter. Ctrl+D deletes the comment rather than the character after the
    cursor.
    """

    class Submitted(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class Deleted(Message):
        pass

    async def _on_key(self, event: events.Key) -> None:
        # Textual calls this before TextArea's own handler, which inserts a
        # newline for Enter unless the event's default is prevented.
        if event.key == "enter":
            self.post_message(self.Submitted(self.text))
        elif event.key in {"shift+enter", "ctrl+j"}:
            self.insert("\n")
        elif event.key == "ctrl+d":
            self.post_message(self.Deleted())
        else:
            return
        event.stop()
        event.prevent_default()


class Contents(OptionList):
    """The document's headings, indented by level."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j", "cursor_down", show=False),
        Binding("k", "cursor_up", show=False),
    ]

    def render_line(self, y: int) -> Strip:
        strip = super().render_line(y)
        # Reverse video swaps the terminal's own foreground and background,
        # so the cursor stands out under any color scheme. CSS can't ask for
        # it: Textual drops `reverse` from option list text styles.
        line_number = self.scroll_offset.y + y
        if not self.has_focus or line_number >= len(self._lines):
            return strip
        option_index, _ = self._lines[line_number]
        if option_index == self.highlighted:
            return strip.apply_style(Style(reverse=True))
        return strip


class Document(Static):
    """Selectable rendered text; the surrounding layout owns the margin."""

    class Resized(Message):
        """The text needs to be rendered at its new available width."""

    class Clicked(Message):
        """The text was clicked without dragging to select any of it."""

        def __init__(self, offset: Offset) -> None:
            super().__init__()
            self.offset = offset

    def on_resize(self, event: events.Resize) -> None:
        self.post_message(self.Resized())

    def on_click(self, event: events.Click) -> None:
        # Textual reports the release of a drag as a click too, but a
        # release where the press was clears the selection first.
        offset = event.get_content_offset(self)
        if offset is not None and self.text_selection is None:
            self.post_message(self.Clicked(offset))

    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        result = super().get_selection(selection)
        if result is None:
            return None
        text, ending = result
        lines = text.split("\n")
        content = self.content
        if isinstance(content, Text):
            source_lines = content.split("\n", allow_blank=True)
            first_row = selection.start.y if selection.start else 0
            first_column = selection.start.x if selection.start else 0
            for index, line in enumerate(lines):
                column = first_column if index == 0 else 0
                indent = code_indent(source_lines[first_row + index])
                lines[index] = line[max(0, indent - column) :]
        return "\n".join(line.rstrip() for line in lines), ending

    def nearest_offset(self, x: int, y: int, start: Offset) -> Offset:
        """Return the visible text position closest to a screen position.

        Positions beside a line resolve to its start or end, and positions
        past the visible lines resolve to the nearest visible line, so a
        drag never reaches text scrolled out of view. `start` is where the
        drag began, which decides how a drag stops before a line.
        """
        lines = str(self.content).split("\n")
        region = self.content_region
        visible = self.screen.find_widget(self).visible_region
        row = min(max(y, visible.y), visible.bottom - 1) - region.y
        row = min(row, len(lines) - 1)
        before = y < visible.y or (y < visible.bottom and x < region.x)
        if not before:
            return Offset(len(lines[row]), row)
        if row > start.y:
            # Textual selects the character under the end of a drag, so
            # stop at the end of the line above instead of this row's start.
            return Offset(len(lines[row - 1]), row - 1)
        return Offset(0, row)


class Status(Static):
    ALLOW_SELECT = False


class ReaderScreen(Screen[None]):
    """Keeps document drags on the pointer's row when it leaves the text.

    Only releases that end a document drag report a text selection.
    """

    drag_start: var[Offset | None] = var(None)

    def _forward_event(self, event: events.Event) -> None:
        # Textual no longer publishes `text_selection_started_signal`, so
        # note where a press lands before the screen starts selecting.
        if isinstance(event, events.MouseDown) and not event.is_forwarded:
            widget, offset = super().get_widget_and_offset_at(event.x, event.y)
            self.drag_start = offset if isinstance(widget, Document) else None
        super()._forward_event(event)

    def on_text_selected(self, event: events.TextSelected) -> None:
        # Textual reports every mouse release, including scrollbar and
        # margin drags that leave an earlier selection in place, which
        # would copy it again over whatever the clipboard now holds.
        if self.drag_start is None:
            event.stop()
        self.drag_start = None

    def get_widget_and_offset_at(
        self, x: int, y: int
    ) -> tuple[Widget | None, Offset | None]:
        widget, offset = super().get_widget_and_offset_at(x, y)
        if self.drag_start is None or (
            isinstance(widget, Document) and offset is not None
        ):
            return widget, offset
        # Textual extends drags that leave the text to the bottom of the
        # whole document, which would copy lines the reader never saw.
        document = self.query_one(Document)
        return document, document.nearest_offset(x, y, self.drag_start)


class Reader(App[None]):
    """A centered reader with mouse selection and clipboard support."""

    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Screen {
        background: ansi_default; color: ansi_default; layers: base contents;
    }
    #viewport { align-horizontal: center; scrollbar-size: 1 1; }
    #document { width: 100%; height: auto; }
    #status { dock: bottom; height: 1; color: ansi_default; text-style: dim; }
    #search { dock: bottom; display: none; height: 3; }
    #comment {
        dock: bottom; display: none; height: 7; margin-bottom: 1;
        border: round $accent; background: ansi_default;
    }
    #contents, #comment-list {
        layer: contents; dock: left; display: none;
        width: auto; max-width: 50%; margin-bottom: 1;
        border: round $foreground 50%; background: ansi_default;
        text-wrap: nowrap; text-overflow: ellipsis;
        &:focus > .option-list--option-highlighted {
            background: ansi_default; color: ansi_default; text-style: bold;
        }
    }
    #comment-list { dock: right; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("q", "quit", "Quit"),
        Binding("ctrl+c", "copy_selection", "Copy", priority=True),
        Binding("y", "copy_selection", "Copy", show=False),
        Binding("escape", "cancel", "Clear", priority=True),
        Binding("j,down", "move(1)", show=False),
        Binding("k,up", "move(-1)", show=False),
        Binding("space,f,ctrl+f,pagedown", "page(1)", show=False),
        Binding("b,ctrl+b,pageup", "page(-1)", show=False),
        Binding("g,home", "edge(False)", show=False),
        Binding("G,end", "edge(True)", show=False),
        Binding("slash", "search", "Search"),
        Binding("t", "toggle_contents", "Contents"),
        Binding("c", "comment", "Comment"),
        Binding("C", "toggle_comments", "Comments"),
        Binding("n", "next_match(1)", show=False),
        Binding("N", "next_match(-1)", show=False),
    ]

    def __init__(
        self,
        renderable: RenderableType,
        render_console: Console,
        clipboard_writer: Callable[[str], bool],
        *,
        width: int = 100,
        center: bool = True,
        stats: str = "",
        word_count: int = 0,
        path: Path | None = None,
    ) -> None:
        super().__init__(ansi_color=True)
        # Preserve terminal defaults instead of mapping them to theme RGB.
        self.theme = "ansi-dark"
        self.renderable = renderable
        self.render_console = render_console
        self.clipboard_writer = clipboard_writer
        self.document_width = width
        self.center = center
        self.stats = stats
        self.word_count = word_count
        self.path = path
        # The quote and source lines of the comment being written.
        self.commenting: tuple[str, tuple[int, int] | None] = ("", None)
        # The ID of the saved comment open in the comment box, if any.
        self.editing: int | None = None
        self.comments: list[Comment] = []
        # Where each comment's quoted text is in `document_text`.
        self.comment_spans: list[tuple[int, int, Comment]] = []
        # Where the text the open comment box is about is, if found.
        self.target: tuple[int, int] | None = None
        self.source = SourceMap(Text())
        # Comments in reading order, with where their text is, if found.
        self.listed: list[tuple[Comment, tuple[int, int] | None]] = []
        self.document_text = Text()
        self.line_words: list[int] = []
        self.headings: list[tuple[int, int, str]] = []
        self.hint = ""
        self.rendered_width = 0
        self.search_term = ""
        self.match_line = -1
        self.copied_text = ""

    @property
    def clipboard(self) -> str:
        # The search box pastes from here, but Textual only records text
        # copied through OSC 52, not text copied with a native tool.
        return self.copied_text

    def copy_to_clipboard(self, text: str) -> None:
        self.copied_text = text
        super().copy_to_clipboard(text)

    def get_driver_class(self) -> type[Driver]:
        driver_class = super().get_driver_class()
        # Textual's Unix driver needs termios, which Windows doesn't have.
        if sys.platform != "win32":
            from textual.drivers.linux_driver import LinuxDriver

            from mdp.driver import ReaderDriver

            if driver_class is LinuxDriver:
                return ReaderDriver
        return driver_class

    def get_default_screen(self) -> Screen[None]:
        return ReaderScreen(id="_default")

    def compose(self) -> ComposeResult:
        yield Status(id="status")
        yield Input(
            placeholder="Search (Enter to find, Esc to close)", id="search"
        )
        yield CommentBox(id="comment")
        yield Contents(id="contents")
        yield Contents(id="comment-list")
        with VerticalScroll(id="viewport"):
            yield Document(id="document")

    def on_mount(self) -> None:
        self.query_one("#viewport").styles.align_horizontal = (
            "center" if self.center else "left"
        )
        self.query_one("#document").styles.max_width = self.document_width
        self.query_one("#viewport").focus()
        self.call_after_refresh(self.refresh_document)
        self.show_status()
        self.watch(
            self.query_one("#viewport"),
            "scroll_y",
            self.refresh_status,
            init=False,
        )

    def on_resize(self, event: events.Resize) -> None:
        self.call_after_refresh(self.refresh_document)

    def on_document_resized(self, event: Document.Resized) -> None:
        self.call_after_refresh(self.refresh_document)

    def refresh_document(self) -> None:
        document = self.query_one(Document)
        width = max(1, min(self.document_width, document.size.width))
        if width == self.rendered_width:
            return
        self.screen.clear_selection()
        self.rendered_width = width
        self.document_text = render_text(
            self.renderable, self.render_console, width
        )
        self.source = SourceMap(self.document_text)
        # Code blocks don't count toward the reading time, so skip them.
        self.line_words = [
            0 if code_indent(line) else len(WORD_PATTERN.findall(line.plain))
            for line in self.document_text.split("\n", allow_blank=True)
        ]
        self.load_comments()
        # An H1 renders in a panel, so its section starts at the panel's
        # top border, both for jumping to it and for finding the section
        # in view.
        self.headings = [
            (row - 1 if level == 1 else row, level, title)
            for row, level, title in find_headings(self.document_text)
        ]
        contents = self.query_one("#contents", Contents)
        # Resizing keeps the same headings, so keep the open list's place.
        highlighted = contents.highlighted
        contents.set_options(
            Text("  " * (level - 1) + title)
            for _, level, title in self.headings
        )
        contents.highlighted = highlighted
        self.refresh_status()

    def load_comments(self) -> None:
        """Read the comments file again and mark each comment's text."""
        self.comments = []
        if self.path is not None:
            try:
                self.comments = load_comments(self.path)
            except (OSError, ValueError) as error:
                self.show_status(f"Comments not loaded: {error}")
        found = [
            (comment, find_quote(self.source, comment))
            for comment in self.comments
        ]
        self.comment_spans = [
            (*span, comment) for comment, span in found if span
        ]
        # Comments whose text is gone have no place in the document, so
        # they come last.
        self.listed = sorted(
            found,
            key=lambda item: (
                item[1] is None,
                item[1][0] if item[1] else 0,
                item[0]["id"],
            ),
        )
        comment_list = self.query_one("#comment-list", Contents)
        highlighted = comment_list.highlighted
        comment_list.set_options(
            comment_label(
                comment, self.lines_of(comment, span), span is not None
            )
            for comment, span in self.listed
        )
        if highlighted is not None and self.listed:
            comment_list.highlighted = min(highlighted, len(self.listed) - 1)
        if self.query_one(CommentBox).display:
            # The text the open box is about may have moved in a re-render.
            quote, lines = self.commenting
            self.target = find_quote(
                self.source,
                {
                    "quote": quote,
                    "start_line": lines[0] if lines else None,
                    "end_line": lines[1] if lines else None,
                },
            )
        self.show_marks()
        self.refresh_status()

    def show_marks(self) -> None:
        """Show the document with its comments and the box's text marked."""
        text = self.marked_text()
        # Typing in the box clears the selection, so mark the text the
        # comment is about the way search marks a match.
        if self.target:
            mark(text, *self.target, "reverse")
        self.query_one(Document).update(text)

    def marked_text(self) -> Text:
        """Return the document with commented text underlined."""
        text = self.document_text.copy()
        for start, end, _ in self.comment_spans:
            mark(text, start, end, "underline")
        return text

    def show_status(self, message: str = "") -> None:
        self.hint = message
        self.refresh_status()

    def refresh_status(self) -> None:
        """Show the time left to read from the top of the viewport."""
        top = int(self.query_one("#viewport", VerticalScroll).scroll_y)
        rendered = sum(self.line_words)
        # Rendered text also counts words the total skips, such as list
        # numbers, so scale the words above the viewport to the total.
        read = (
            self.word_count * sum(self.line_words[:top]) // rendered
            if rendered
            else 0
        )
        left = reading_minutes(self.word_count - read)
        status = f"{self.stats} • ~{left} min left"
        if count := len(self.comments):
            status += f" • {count} comment{'' if count == 1 else 's'}"
        if self.hint:
            status += f" | {self.hint}"
        self.query_one("#status", Status).update(status)

    def on_text_selected(self, event: events.TextSelected) -> None:
        self.action_copy_selection()

    def action_copy_selection(self) -> None:
        # This binding takes Ctrl+C from the comment box, so copy its text.
        if isinstance(self.focused, CommentBox):
            text = self.focused.selected_text
            if not text:
                return
            if self.clipboard_writer(text):
                self.copied_text = text
            else:
                self.copy_to_clipboard(text)
            self.show_status("Copied")
            return
        # Copy only the document, never the search field or status bar.
        document = self.query_one(Document)
        selection = document.text_selection
        if selection is None:
            return
        result = document.get_selection(selection)
        if result is None or not result[0]:
            return
        text = result[0]
        if self.clipboard_writer(text):
            self.copied_text = text
            self.show_status("Copied | c comments | Esc clears")
        else:
            self.copy_to_clipboard(text)
            self.show_status("Copy sent to terminal | c comments")

    def action_cancel(self) -> None:
        self.screen.clear_selection()
        self.editing = None
        self.target = None
        self.show_marks()
        self.query_one("#search", Input).display = False
        self.query_one(CommentBox).display = False
        self.query_one("#contents", Contents).display = False
        self.query_one("#comment-list", Contents).display = False
        self.query_one("#viewport").focus()
        self.show_status()

    def action_move(self, amount: int) -> None:
        self.query_one("#viewport", VerticalScroll).scroll_relative(
            y=amount, animate=False
        )

    def action_page(self, direction: int) -> None:
        viewport = self.query_one("#viewport", VerticalScroll)
        viewport.scroll_relative(
            y=direction * max(1, viewport.size.height - 1), animate=False
        )

    def action_edge(self, bottom: bool) -> None:
        viewport = self.query_one("#viewport", VerticalScroll)
        viewport.scroll_to(
            y=viewport.max_scroll_y if bottom else 0, animate=False
        )

    def action_search(self) -> None:
        search = self.query_one("#search", Input)
        search.display = True
        search.focus()

    def action_toggle_contents(self) -> None:
        contents = self.query_one("#contents", Contents)
        if contents.display:
            self.action_cancel()
            return
        if not self.headings:
            self.show_status("No headings")
            return
        # Start from the section the reader is in, the last heading above
        # the top of the viewport.
        top = self.query_one("#viewport", VerticalScroll).scroll_y
        contents.highlighted = max(
            0, sum(1 for row, _, _ in self.headings if row <= top) - 1
        )
        self.query_one("#comment-list", Contents).display = False
        contents.display = True
        contents.focus()
        self.show_status("Enter jumps | t or Esc closes")

    def action_toggle_comments(self) -> None:
        comment_list = self.query_one("#comment-list", Contents)
        if comment_list.display:
            self.action_cancel()
            return
        if not self.listed:
            self.show_status("No comments")
            return
        # Start from the first comment at or below the top of the viewport.
        top = self.query_one("#viewport", VerticalScroll).scroll_y
        comment_list.highlighted = next(
            (
                index
                for index, (_, span) in enumerate(self.listed)
                if span and self.source.row(span[0]) >= top
            ),
            0,
        )
        self.query_one("#contents", Contents).display = False
        comment_list.display = True
        comment_list.focus()
        self.show_status("Enter opens | C or Esc closes")

    def action_comment(self) -> None:
        if self.path is None:
            self.show_status("Comments need a Markdown file")
            return
        selection = self.query_one(Document).text_selection
        start = end = 0
        if selection is not None:
            start = self.source.index(selection.start or Offset(0, 0))
            end = (
                self.source.index(selection.end)
                if selection.end
                else len(self.source.plain)
            )
        quote = self.source.quote(start, end)
        if not quote:
            self.show_status("Select text to comment on")
            return
        lines = self.source.lines(start, end)
        self.commenting = (quote, lines)
        self.editing = None
        if lines is None:
            title = "Comment"
        elif lines[0] == lines[1]:
            title = f"Comment on line {lines[0]}"
        else:
            title = f"Comment on lines {lines[0]}-{lines[1]}"
        self.open_comment_box(title, "", (start, end))

    def on_document_clicked(self, event: Document.Clicked) -> None:
        if self.query_one(CommentBox).display:
            return
        index = self.source.index(event.offset)
        # A click on layout, such as a blank row or the padding past the
        # end of a row, is on no text, even inside a comment that wraps.
        if index >= len(self.source.plain) or self.source.content[index] in {
            "\n",
            "\0",
        }:
            return
        # Comments can overlap, so open the most specific one.
        clicked = [
            (end - start, start, end, comment)
            for start, end, comment in self.comment_spans
            if start <= index < end
        ]
        if not clicked:
            return
        _, start, end, comment = min(clicked, key=lambda found: found[:2])
        self.open_saved_comment(comment, (start, end))

    def lines_of(
        self, comment: Comment, span: tuple[int, int] | None
    ) -> tuple[int, int] | None:
        """Return the lines a comment's text is on now, else where it was.

        Text moves when the document changes above it after it's saved.
        """
        return (self.source.lines(*span) if span else None) or saved_lines(
            comment
        )

    def open_saved_comment(
        self, comment: Comment, span: tuple[int, int] | None
    ) -> None:
        """Open a saved comment to edit, marking its text if it's found."""
        self.editing = comment["id"]
        lines = self.lines_of(comment, span)
        self.commenting = (str(comment.get("quote", "")), lines)
        title = f"Comment {comment['id']}"
        if lines and lines[0] == lines[1]:
            title += f" on line {lines[0]}"
        elif lines:
            title += f" on lines {lines[0]}-{lines[1]}"
        self.open_comment_box(title, str(comment.get("comment", "")), span)
        if span is None:
            self.show_status("Its text is no longer in the document")

    def open_comment_box(
        self, title: str, text: str, span: tuple[int, int] | None
    ) -> None:
        """Show the comment box for the text at `span` in the document."""
        assert self.path is not None
        self.query_one("#contents", Contents).display = False
        self.query_one("#comment-list", Contents).display = False
        self.target = span
        self.show_marks()
        box = self.query_one(CommentBox)
        box.border_title = title
        box.border_subtitle = (
            "Enter saves • Ctrl+D deletes • Esc cancels"
            if self.editing is not None
            else "Enter saves • Ctrl+J new line • Esc cancels"
        )
        box.text = text
        box.move_cursor(box.document.end)
        box.display = True
        box.focus()
        self.show_status(f"Saves to {comments_path(self.path).name}")
        if span is None:
            return
        # The box covers the bottom of the viewport, so bring the text into
        # view above it, which also jumps to a comment opened from the list.
        first, last = self.source.row(span[0]), self.source.row(span[1])
        self.call_after_refresh(
            self.query_one("#viewport", VerticalScroll).scroll_to_region,
            Region(0, first, 1, last - first + 1),
            animate=False,
        )

    def on_comment_box_submitted(self, event: CommentBox.Submitted) -> None:
        assert self.path is not None
        comment = event.text.strip()
        if not comment and self.editing is not None:
            self.show_status("Ctrl+D deletes the comment")
            return
        if not comment:
            self.action_cancel()
            return
        quote, lines = self.commenting
        try:
            if self.editing is None:
                comment_id = add_comment(
                    self.path, lines=lines, quote=quote, comment=comment
                )
            else:
                comment_id = self.editing
                edit_comment(self.path, comment_id, comment)
        except (OSError, ValueError) as error:
            # Keep the box open so the comment isn't lost.
            self.show_status(f"Not saved: {error}")
            return
        self.finish_comment(
            f"Saved comment {comment_id} to {comments_path(self.path).name}"
        )

    def on_comment_box_deleted(self, event: CommentBox.Deleted) -> None:
        assert self.path is not None
        if self.editing is None:
            # A comment that was never saved has nothing to delete, so keep
            # what was typed rather than lose it to a stray key.
            if self.query_one(CommentBox).text.strip():
                self.show_status("Not saved yet | Esc discards it")
            else:
                self.action_cancel()
            return
        comment_id = self.editing
        try:
            delete_comment(self.path, comment_id)
        except (OSError, ValueError) as error:
            self.show_status(f"Not deleted: {error}")
            return
        self.finish_comment(f"Deleted comment {comment_id}")

    def finish_comment(self, message: str) -> None:
        self.action_cancel()
        # Pick up comments others wrote too, and mark the changed one.
        self.load_comments()
        self.show_status(message)

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        if event.option_list.id == "comment-list":
            self.action_cancel()
            self.open_saved_comment(*self.listed[event.option_index])
            return
        row, _, _ = self.headings[event.option_index]
        self.action_cancel()
        self.query_one("#viewport", VerticalScroll).scroll_to(
            y=row, animate=False
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.search_term = event.value
        self.match_line = -1
        self.action_cancel()
        self.action_next_match(1)

    def action_next_match(self, direction: int) -> None:
        if not self.search_term:
            return
        lines = self.document_text.plain.split("\n")
        for step in range(1, len(lines) + 1):
            index = (self.match_line + direction * step) % len(lines)
            if self.search_term.casefold() in lines[index].casefold():
                self.match_line = index
                self.query_one("#viewport", VerticalScroll).scroll_to(
                    y=index, animate=False
                )
                highlighted = self.marked_text()
                highlighted.highlight_regex(
                    "(?i)" + re.escape(self.search_term),
                    "reverse",
                )
                self.query_one(Document).update(highlighted)
                self.show_status("Match | n next | N previous")
                return
        self.show_status("No matches")


def show_reader(
    renderable: RenderableType,
    console: Console,
    *,
    width: int,
    center: bool,
    stats: str,
    word_count: int,
    path: Path | None,
) -> None:
    reader = Reader(
        renderable,
        console,
        partial(copy_native, command=clipboard_command()),
        width=width,
        center=center,
        stats=stats,
        word_count=word_count,
        path=path,
    )
    reader.run()
