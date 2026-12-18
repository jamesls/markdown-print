from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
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
from mdp.comments import add_comment, comments_path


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


def source_lines(text: Text, selection: Selection) -> tuple[int, int] | None:
    """Return the first and last Markdown source lines a selection covers.

    Only selected text counts, not spaces or layout such as panel borders
    and code padding, so a selection of only those returns None.
    """
    rows = text.split("\n", allow_blank=True)
    start = selection.start or Offset(0, 0)
    end = selection.end or Offset(len(rows[-1]), len(rows) - 1)
    found: list[int] = []
    for y in range(start.y, min(end.y, len(rows) - 1) + 1):
        first = start.x if y == start.y else 0
        last = end.x if y == end.y else len(rows[y])
        for span_start, span_end, style in rows[y].spans:
            selected = rows[y].plain[
                max(first, span_start) : min(last, span_end)
            ]
            if (
                selected.strip()
                and isinstance(style, Style)
                and (lines := style.meta.get("mdp_lines"))
            ):
                found.extend(lines)
    return (min(found), max(found)) if found else None


class CommentBox(TextArea):
    """Enter saves the comment; Shift+Enter or Ctrl+J starts a new line."""

    class Submitted(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    async def _on_key(self, event: events.Key) -> None:
        # Textual calls this before TextArea's own handler, which inserts a
        # newline for Enter unless the event's default is prevented.
        if event.key == "enter":
            self.post_message(self.Submitted(self.text))
        elif event.key in {"shift+enter", "ctrl+j"}:
            self.insert("\n")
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

    def on_resize(self, event: events.Resize) -> None:
        self.post_message(self.Resized())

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
    #contents {
        layer: contents; dock: left; display: none;
        width: auto; max-width: 50%; margin-bottom: 1;
        border: round $foreground 50%; background: ansi_default;
        text-wrap: nowrap; text-overflow: ellipsis;
        &:focus > .option-list--option-highlighted {
            background: ansi_default; color: ansi_default; text-style: bold;
        }
    }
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
        # Code blocks don't count toward the reading time, so skip them.
        self.line_words = [
            0 if code_indent(line) else len(WORD_PATTERN.findall(line.plain))
            for line in self.document_text.split("\n", allow_blank=True)
        ]
        document.update(self.document_text)
        # An H1 renders in a panel, so its section starts at the panel's
        # top border, both for jumping to it and for finding the section
        # in view.
        self.headings = [
            (row - 1 if level == 1 else row, level, title)
            for row, level, title in find_headings(self.document_text)
        ]
        contents = self.query_one(Contents)
        # Resizing keeps the same headings, so keep the open list's place.
        highlighted = contents.highlighted
        contents.set_options(
            Text("  " * (level - 1) + title)
            for _, level, title in self.headings
        )
        contents.highlighted = highlighted
        self.refresh_status()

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
        if self.hint:
            status += f" | {self.hint}"
        self.query_one("#status", Status).update(status)

    def on_text_selected(self, event: events.TextSelected) -> None:
        self.action_copy_selection()

    def action_copy_selection(self) -> None:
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
        self.query_one(Document).update(self.document_text)
        self.query_one("#search", Input).display = False
        self.query_one(CommentBox).display = False
        self.query_one(Contents).display = False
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
        contents = self.query_one(Contents)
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
        contents.display = True
        contents.focus()
        self.show_status("Enter jumps | t or Esc closes")

    def action_comment(self) -> None:
        if self.path is None:
            self.show_status("Comments need a Markdown file")
            return
        document = self.query_one(Document)
        selection = document.text_selection
        result = document.get_selection(selection) if selection else None
        if selection is None or result is None or not result[0].strip():
            self.show_status("Select text to comment on")
            return
        lines = source_lines(self.document_text, selection)
        self.commenting = (result[0], lines)
        # Typing in the box clears the selection, so mark the text the
        # comment is about the way search marks a match.
        rows = self.document_text.plain.split("\n")
        start = selection.start or Offset(0, 0)
        end = selection.end or Offset(len(rows[-1]), len(rows) - 1)
        marked = self.document_text.copy()
        marked.stylize(
            "reverse",
            sum(len(row) + 1 for row in rows[: start.y]) + start.x,
            sum(len(row) + 1 for row in rows[: end.y]) + end.x,
        )
        document.update(marked)
        box = self.query_one(CommentBox)
        if lines is None:
            box.border_title = "Comment"
        elif lines[0] == lines[1]:
            box.border_title = f"Comment on line {lines[0]}"
        else:
            box.border_title = f"Comment on lines {lines[0]}-{lines[1]}"
        box.border_subtitle = "Enter saves • Ctrl+J new line • Esc cancels"
        box.clear()
        box.display = True
        box.focus()
        self.show_status(f"Saves to {comments_path(self.path).name}")
        # The box covers the bottom of the viewport, so keep the end of the
        # selection in view above it.
        self.call_after_refresh(
            self.query_one("#viewport", VerticalScroll).scroll_to_region,
            Region(0, end.y, 1, 1),
            animate=False,
        )

    def on_comment_box_submitted(self, event: CommentBox.Submitted) -> None:
        assert self.path is not None
        comment = event.text.strip()
        if not comment:
            self.action_cancel()
            return
        quote, lines = self.commenting
        try:
            comment_id = add_comment(
                self.path, lines=lines, quote=quote, comment=comment
            )
        except (OSError, ValueError) as error:
            # Keep the box open so the comment isn't lost.
            self.show_status(f"Not saved: {error}")
            return
        self.action_cancel()
        self.show_status(
            f"Saved comment {comment_id} to {comments_path(self.path).name}"
        )

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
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
                highlighted = self.document_text.copy()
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
