# markdown-print

A thin wrapper around [Rich's](https://github.com/Textualize/rich) markdown
renderer with opinionated defaults for terminal display. Rich does all the
actual parsing and rendering, this package just configures it with:

- Nord-darker theme for code blocks with matching inline code styling
- Left-aligned headings with visible `#` prefix markers
- H1 rendered in a panel, other headings styled normally
- An interactive reader with mouse selection and clipboard copying
- Horizontally centered content within a 100-character width
- A `render_markdown()` function for programmatic use

I found myself continually copying this around or making one-off scripts
with these defaults, so I packaged it up in a repo so I can install it
as needed.

There's intentionally no config files nor are there a lot of options, it's
meant to represent how I prefer markdown rendered in the terminal.

<p align="center">
  <img src="./docs/img/mdp-render.png", alt="Markdown rendered in terminal with mdp" width="1100">
</p>

## Installation

```sh
uv tool install markdown-print
```

## Usage

```sh
mdp path/to/file.md
```

Drag across any part of the document and release to copy the highlighted
text. Paste normally in another app. The copy omits the centering margin
and code-block padding, preserves code indentation, and contains no color
escape sequences. Rendered line breaks and visible Markdown decorations
(such as list bullets) are preserved.

You can also press `Ctrl+C` or `y` to copy the selection again. `Esc` clears
it. Use the mouse wheel or arrow keys to scroll, `Space`/`b` or
`Ctrl+F`/`Ctrl+B` to page down/up, `g`/`G` to jump to the beginning/end, and
`q` to quit. `/` opens search; press `Enter` to find text and `n`/`N` for the
next/previous matching line. `t` toggles a table of contents of the
document's headings; move with the arrow keys or `j`/`k` and press `Enter`
(or click a heading) to jump to that section.

To review a document, select the text you have feedback on and press `c`.
Type your comment and press `Enter` to save it; `Ctrl+J` starts a new line
and `Esc` discards the comment. Each comment is saved as soon as you finish
it to a JSON file next to the document, so `mdp plan.md` writes
`plan.md.comments.json`. Every entry records the Markdown source lines it
covers, the text you selected without layout such as list bullets and
quote bars, and your comment. IDs aren't reused after a delete:

```json
{
  "document": "plan.md",
  "next_id": 2,
  "comments": [
    {
      "id": 1,
      "start_line": 19,
      "end_line": 19,
      "quote": "redis.set(key, price.dump(), ex=86_400)",
      "comment": "A 24 hour TTL is too long. Start with 5 minutes.",
      "created_at": "2026-12-18T10:23:55-05:00"
    }
  ]
}
```

Commented text is underlined, including comments from earlier sessions,
and the status bar counts them. Click underlined text to open its
comment: edit it and press `Enter` to save (the entry gains an
`updated_at` time), or press `Ctrl+D` to delete it. A comment stays in
the file but isn't underlined once its text no longer appears in the
document. If the document changed above a comment and moved its text to
other lines, the comment marks the matching text nearest its old lines.

`C` (`Shift+C`) toggles a list of the comments in reading order, starting
at the first one in view. Move with the arrow keys or `j`/`k` and press
`Enter` to jump to a comment and open it. Comments whose text is gone are
listed last, so you can still edit or delete them.

Send the file back to the author, or ask an agent to read
`plan.md.comments.json` and address each comment in `plan.md`.

Copying uses `pbcopy` on macOS, or `wl-copy`, `xclip`, or `xsel` when
available on Linux. Otherwise, including over SSH, it sends a clipboard
request to your terminal using OSC 52. The terminal must support and allow
these requests; the status bar distinguishes a native copy from a request
sent to the terminal. Drag without holding `Shift`, which many terminals
reserve for their own selection (including the centering spaces).

Use `--pager less` for the original `less -R` reader, or `--no-page` to
print directly. The default reader prints normally when input or output
is redirected. Clean mouse copying is available in the interactive reader.

## Development

This project requires Python 3.12 and uses
[uv](https://github.com/astral-sh/uv) to manage dependencies.

You can create a virtual environment with all the necessary dependencies
by running:

```sh
uv sync --all-extras --dev
```

This will install all necessary dependencies and install this project
in editable mode.

You can activate the venv with:

```sh
. .venv/bin/activate
```

## Releases

To publish a new pypi release, bump all the version, create a git tag,
and push everything up to GitHub.  There's a helper script you should use:

```
$ ./scripts/stage-release patch

... omitted ...
You can now run:

git push origin main --tags


$ git push origin main --tags
```
