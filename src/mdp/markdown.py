from __future__ import annotations

from collections.abc import Iterable
from itertools import count
from typing import Any, ClassVar, Self, cast

from markdown_it.token import Token
from rich import box
from rich.console import Console, ConsoleOptions, RenderResult
from rich.markdown import CodeBlock as RichCodeBlock
from rich.markdown import Heading as RichHeading
from rich.markdown import ImageItem as RichImageItem
from rich.markdown import Markdown as RichMarkdown
from rich.markdown import MarkdownContext, MarkdownElement
from rich.markdown import Paragraph as RichParagraph
from rich.markdown import TableDataElement as RichTableDataElement
from rich.panel import Panel
from rich.style import Style
from rich.styled import Styled
from rich.syntax import Syntax
from rich.text import Text, TextType


class LeftAlignedHeading(RichHeading):
    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        text = self.text
        text.justify = "left"

        # Prepend markdown header syntax based on heading level
        level = int(self.tag[1])  # Extract number from h1, h2, etc.
        prefix = "#" * level + " "
        text = Text(prefix, style=text.style) + text

        if self.tag == "h1":
            yield Panel(text, box=box.HEAVY, style="markdown.h1.border")
            return

        if self.tag == "h2":
            yield Text("")
        yield text


class LeftAlignedMarkdown(RichMarkdown):
    elements: ClassVar[dict[str, type[MarkdownElement]]] = dict(
        RichMarkdown.elements
    )
    elements["heading_open"] = LeftAlignedHeading


class SelectableCodeBlock(RichCodeBlock):
    first_code_line = 0

    @classmethod
    def create(cls, markdown: RichMarkdown, token: Token) -> Self:
        block = cast("Self", super().create(markdown, token))
        start = token.map[0] if token.map else 0
        block.first_code_line = start + (2 if token.type == "fence" else 1)
        return block

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        code = str(self.text).rstrip()
        syntax = Syntax(
            code, self.lexer_name, theme=self.theme, word_wrap=True, padding=1
        )
        # Syntax styles follow their code when it wraps, so a wrapped row
        # still knows its source line.
        for index in range(code.count("\n") + 1):
            line = self.first_code_line + index
            syntax.stylize_range(
                Style(meta={"mdp_lines": (line, line)}),
                (index + 1, 0),
                (index + 2, 0),
            )
        # Mark Rich's one-column code padding so copying can omit it without
        # stripping any indentation from the code itself.
        yield Styled(syntax, Style(meta={"mdp_code": True}))


class SourceText(MarkdownElement):
    """Tags text with the source line it came from.

    Review comments record these lines so the author can find the text a
    comment is about in the Markdown file.
    """

    markdown: SelectableMarkdown

    @classmethod
    def create(cls, markdown: RichMarkdown, token: Token) -> Any:
        # The return type is `Any` because each subclass's other base
        # returns its own type, such as `Paragraph`.
        element = cast("SourceText", super().create(markdown, token))
        element.markdown = cast("SelectableMarkdown", markdown)
        return element

    def on_text(self, context: MarkdownContext, text: TextType) -> None:
        if isinstance(text, str):
            line = self.markdown.line
            source = Style(meta={"mdp_lines": (line, line)})
            text = Text(text, context.current_style + source)
        super().on_text(context, text)


class SourceParagraph(SourceText, RichParagraph):
    pass


class SourceTableData(SourceText, RichTableDataElement):
    pass


class SourceImage(SourceText, RichImageItem):
    pass


def number_inline_lines(token: Token) -> None:
    """Record each inline child's 1-based source line in its `meta`.

    Children don't carry lines, and a break token isn't the only way a
    paragraph moves to the next line: code spans, inline HTML, and image
    alt text can span lines too. So find each child in the raw source.
    Text with escapes or entities doesn't appear as is, so it keeps the
    line of the child before it.
    """
    raw = token.content
    line = (token.map[0] if token.map else 0) + 1
    position = 0
    for child in token.children or []:
        if child.type in {"softbreak", "hardbreak"}:
            found, end = raw.find("\n", position), 1
        elif child.type == "code_inline":
            # Its content has the span's line breaks as spaces, so find
            # the backticks around it instead.
            found = raw.find(child.markup, position)
            close = raw.find(child.markup, found + len(child.markup))
            end = close + len(child.markup) - found
        elif child.content:
            found, end = raw.find(child.content, position), len(child.content)
        else:
            continue
        if found < 0 or end < 0:
            continue
        line += raw.count("\n", position, found)
        if child.type in {"softbreak", "hardbreak"}:
            # A break's text, a space, belongs to the line it starts.
            line += 1
        child.meta["mdp_line"] = line
        line += raw.count("\n", found, found + end) - (
            child.type in {"softbreak", "hardbreak"}
        )
        position = found + end


_heading_ids = count()


class OutlinedHeading(SourceText, LeftAlignedHeading):
    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        # Mark the heading's own text, not its `#` prefix, so the reader can
        # list it in the table of contents and find the row it renders on.
        # The ID tells apart headings on adjacent rows, such as in a list,
        # from one heading that wraps onto several rows.
        heading = (next(_heading_ids), int(self.tag[1]), self.text.plain)
        self.text.stylize(Style(meta={"mdp_heading": heading}))
        yield from super().__rich_console__(console, options)


class SelectableMarkdown(LeftAlignedMarkdown):
    elements: ClassVar[dict[str, type[MarkdownElement]]] = dict(
        LeftAlignedMarkdown.elements
    )
    elements["heading_open"] = OutlinedHeading
    elements["fence"] = SelectableCodeBlock
    elements["code_block"] = SelectableCodeBlock
    elements["paragraph_open"] = SourceParagraph
    elements["td_open"] = SourceTableData
    elements["th_open"] = SourceTableData
    elements["image"] = SourceImage
    line = 1

    def _flatten_tokens(self, tokens: Iterable[Token]) -> Iterable[Token]:
        # Rich handles each token as it's yielded, so `line` is the 1-based
        # source line of the text being handled. Only block and inline
        # tokens carry their lines, so number an inline token's children.
        for token in tokens:
            if token.type == "inline":
                number_inline_lines(token)
            if token.map:
                self.line = token.map[0] + 1
            elif "mdp_line" in token.meta:
                self.line = token.meta["mdp_line"]
            yield from super()._flatten_tokens([token])
