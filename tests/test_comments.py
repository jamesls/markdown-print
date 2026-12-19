from __future__ import annotations

import json
from pathlib import Path

from mdp.comments import (
    add_comment,
    comments_path,
    delete_comment,
    edit_comment,
    load_comments,
)


def test_ids_are_not_reused_after_a_delete(tmp_path: Path) -> None:
    document = tmp_path / "plan.md"
    for text in ["one", "two", "three"]:
        add_comment(document, lines=(1, 1), quote="q", comment=text)
    delete_comment(document, 3)
    assert add_comment(document, lines=(1, 1), quote="q", comment="four") == 4
    assert [c["id"] for c in load_comments(document)] == [1, 2, 4]


def test_a_reused_id_shows_only_the_entry_edits_change(tmp_path: Path) -> None:
    document = tmp_path / "plan.md"
    comments_path(document).write_text(
        json.dumps({
            "comments": [
                {"id": 1, "comment": "first"},
                {"id": 1, "comment": "second"},
            ]
        }),
        encoding="utf-8",
    )
    edit_comment(document, 1, "edited")
    assert [c["comment"] for c in load_comments(document)] == ["edited"]
