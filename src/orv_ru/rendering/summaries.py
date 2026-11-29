"""Per-story chapter recap loading and atomic persistence."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


class SummaryLoader:
    """Loads and saves optional chapter recaps stored as `<root>/<slug>/<chapter>.txt`."""

    @classmethod
    def load_for_story(cls, root: Path | None, story_slug: str) -> dict[int, str]:
        """Return `{chapter_number: summary_text}` for all valid summary files."""
        if root is None:
            return {}
        story_dir = root / story_slug if root.is_dir() else root
        if not story_dir.is_dir():
            return {}

        summaries: dict[int, str] = {}
        for path in sorted(story_dir.iterdir()):
            if not path.is_file() or path.suffix.lower() != ".txt":
                continue
            if not path.stem.isdigit():
                continue
            ch_num = int(path.stem)
            if ch_num <= 0:
                continue
            content = path.read_text(encoding="utf-8").strip()
            if content:
                summaries[ch_num] = content
        return summaries

    @classmethod
    def save_summary(
        cls,
        root: Path,
        story_slug: str,
        chapter_number: int,
        text: str,
    ) -> Path:
        """Atomically persist a non-empty chapter recap to `<root>/<slug>/<N>.txt`."""
        if chapter_number <= 0:
            raise ValueError(f"Chapter number must be positive, got {chapter_number}")
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Chapter recap text must not be empty.")

        story_dir = root / story_slug
        story_dir.mkdir(parents=True, exist_ok=True)
        target = story_dir / f"{chapter_number}.txt"

        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_sum_", suffix=".txt", dir=str(story_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(cleaned + "\n")
            os.replace(tmp_name, target)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return target


__all__ = ["SummaryLoader"]
