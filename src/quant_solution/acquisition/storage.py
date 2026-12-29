"""Create empty user storage only on request."""

from pathlib import Path

from ..project import check_folder


def initialize(root):
    root = Path(root)
    children = [root / name for name in ("metadata", "documents", "reviews")]
    check_folder(root)
    for child in children:
        check_folder(child)
    for child in children:
        child.mkdir(parents=True, exist_ok=True)
    return root
