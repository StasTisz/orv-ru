"""Validated illustration manifest loading."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from orv_ru.domain.illustrations import IllustrationSpec

_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg"})
_CLASSIFICATIONS = frozenset({"canonical", "adjacent_canon", "fan"})


class IllustrationLoader:
    """Loads per-story JSON manifests while rejecting ambiguous or unsafe entries."""

    @classmethod
    def load_for_story(
        cls,
        root: Path | None,
        story_slug: str,
    ) -> tuple[IllustrationSpec, ...]:
        if root is None:
            return ()
        path = root / f"{story_slug}.json" if root.is_dir() else root
        if not path.is_file():
            return ()
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Illustration manifest must be an object: {path}")
        entries = raw.get("illustrations")
        if not isinstance(entries, list):
            raise ValueError(f"Illustration manifest must include list 'illustrations': {path}")

        specs: list[IllustrationSpec] = []
        filenames: set[str] = set()
        for idx, entry in enumerate(entries):
            spec = cls._parse_entry(entry, idx=idx, path=path)
            if spec.filename in filenames:
                raise ValueError(f"Duplicate illustration filename '{spec.filename}' in {path}")
            filenames.add(spec.filename)
            specs.append(spec)
        return tuple(specs)

    @staticmethod
    def _parse_entry(entry: Any, *, idx: int, path: Path) -> IllustrationSpec:
        if not isinstance(entry, dict):
            raise ValueError(f"Illustration entry {idx} must be an object in {path}")
        chapter = entry.get("chapter")
        anchor = entry.get("after_block_index")
        filename = entry.get("filename")
        classification = entry.get("classification")
        description = entry.get("description")
        artist = entry.get("artist", "")
        source_url = entry.get("source_url")
        if not isinstance(chapter, int) or isinstance(chapter, bool) or chapter <= 0:
            raise ValueError(f"Illustration entry {idx} has invalid chapter: {chapter!r}")
        if not isinstance(anchor, int) or isinstance(anchor, bool) or anchor < 0:
            raise ValueError(f"Illustration entry {idx} has invalid after_block_index: {anchor!r}")
        if (
            not isinstance(filename, str)
            or not filename.strip()
            or Path(filename).name != filename
            or Path(filename).suffix.lower() not in _IMAGE_SUFFIXES
        ):
            raise ValueError(f"Illustration entry {idx} has unsafe filename: {filename!r}")
        if classification not in _CLASSIFICATIONS:
            raise ValueError(f"Illustration entry {idx} has invalid classification: {classification!r}")
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"Illustration entry {idx} has empty description")
        if not isinstance(artist, str):
            raise ValueError(f"Illustration entry {idx} has invalid artist")
        if classification == "fan" and not artist.strip():
            raise ValueError(f"Fan illustration entry {idx} requires artist attribution")
        if (
            not isinstance(source_url, str)
            or not source_url.startswith(("https://", "http://"))
        ):
            raise ValueError(f"Illustration entry {idx} requires an http(s) source_url")
        return IllustrationSpec(
            chapter=chapter,
            after_block_index=anchor,
            filename=filename,
            classification=classification,
            description=description.strip(),
            artist=artist.strip(),
            source_url=source_url.strip(),
        )


__all__ = ["IllustrationLoader", "IllustrationSpec"]
