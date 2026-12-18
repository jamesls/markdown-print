"""Review comments saved as JSON next to the Markdown file they're about."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


def comments_path(document: Path) -> Path:
    """Return the file that holds the review comments for `document`."""
    return document.with_name(document.name + ".comments.json")


def add_comment(
    document: Path,
    *,
    lines: tuple[int, int] | None,
    quote: str,
    comment: str,
) -> int:
    """Append a comment to the document's comments file; return its ID.

    The file is read again on every save, so comments written since the
    reader opened, by another reader or an agent, are kept.

    Raises:
        OSError: The file couldn't be read or written.
        ValueError: The file exists but doesn't hold review comments.
    """
    path = comments_path(document)
    try:
        review: Any = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        review = {"document": document.name, "comments": []}
    match review:
        case {"comments": list() as comments}:
            pass
        case _:
            raise ValueError(f"{path.name} doesn't hold review comments")
    ids = [
        c["id"]
        for c in comments
        if isinstance(c, dict) and isinstance(c.get("id"), int)
    ]
    comment_id = max(ids, default=0) + 1
    created_at = datetime.now().astimezone().isoformat(timespec="seconds")
    comments.append({
        "id": comment_id,
        "start_line": lines[0] if lines else None,
        "end_line": lines[1] if lines else None,
        "quote": quote,
        "comment": comment,
        "created_at": created_at,
    })
    # Write a whole new file so a failed write can't truncate the comments.
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(
        json.dumps(review, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    partial.replace(path)
    return comment_id
