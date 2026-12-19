"""Review comments saved as JSON next to the Markdown file they're about.

Every change reads the file again, so comments written since the reader
opened, by another reader or an agent, are kept.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

Comment = dict[str, Any]


def comments_path(document: Path) -> Path:
    """Return the file that holds the review comments for `document`."""
    return document.with_name(document.name + ".comments.json")


def load_comments(document: Path) -> list[Comment]:
    """Return the document's comments, or none if it has no comments file.

    Entries without a numeric ID can't be told apart, so they're skipped,
    and so are later entries that reuse an ID, since editing or deleting
    by that ID changes the first.

    Raises:
        OSError: The file couldn't be read.
        ValueError: The file exists but doesn't hold review comments.
    """
    comments: list[Comment] = []
    seen: set[int] = set()
    for comment in _read(document)["comments"]:
        if (
            isinstance(comment, dict)
            and isinstance(comment.get("id"), int)
            and comment["id"] not in seen
        ):
            seen.add(comment["id"])
            comments.append(comment)
    return comments


def add_comment(
    document: Path,
    *,
    lines: tuple[int, int] | None,
    quote: str,
    comment: str,
) -> int:
    """Append a comment to the document's comments file; return its ID.

    Raises:
        OSError: The file couldn't be read or written.
        ValueError: The file exists but doesn't hold review comments.
    """
    review = _read(document)
    comments: list[Any] = review["comments"]
    ids = [
        c["id"]
        for c in comments
        if isinstance(c, dict) and isinstance(c.get("id"), int)
    ]
    # IDs aren't reused after a delete, since the author or an agent
    # may have noted which comments they addressed by ID.
    next_id = review.get("next_id")
    comment_id = max(
        max(ids, default=0) + 1,
        next_id if isinstance(next_id, int) else 1,
    )
    review["next_id"] = comment_id + 1
    comments.append({
        "id": comment_id,
        "start_line": lines[0] if lines else None,
        "end_line": lines[1] if lines else None,
        "quote": quote,
        "comment": comment,
        "created_at": _now(),
    })
    _write(document, review)
    return comment_id


def edit_comment(document: Path, comment_id: int, comment: str) -> None:
    """Replace the text of a comment.

    Raises:
        OSError: The file couldn't be read or written.
        ValueError: The file doesn't hold the comment.
    """
    review = _read(document)
    entry = _find(review, comment_id)
    entry["comment"] = comment
    entry["updated_at"] = _now()
    _write(document, review)


def delete_comment(document: Path, comment_id: int) -> None:
    """Remove a comment.

    Raises:
        OSError: The file couldn't be read or written.
        ValueError: The file doesn't hold the comment.
    """
    review = _read(document)
    review["comments"].remove(_find(review, comment_id))
    _write(document, review)


def _read(document: Path) -> dict[str, Any]:
    path = comments_path(document)
    try:
        review: Any = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"document": document.name, "next_id": 1, "comments": []}
    match review:
        case {"comments": list()}:
            return review
        case _:
            raise ValueError(f"{path.name} doesn't hold review comments")


def _find(review: dict[str, Any], comment_id: int) -> Comment:
    for comment in review["comments"]:
        if isinstance(comment, dict) and comment.get("id") == comment_id:
            return comment
    raise ValueError(f"comment {comment_id} no longer exists")


def _write(document: Path, review: dict[str, Any]) -> None:
    # Write a whole new file so a failed write can't truncate the comments.
    path = comments_path(document)
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(
        json.dumps(review, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    partial.replace(path)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
