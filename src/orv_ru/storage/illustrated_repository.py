"""Chapter repository decorator applying non-destructive illustration manifests."""

from __future__ import annotations

from pathlib import Path

from orv_ru.domain.chapter import Chapter
from orv_ru.domain.illustrations import (
    IllustrationSpec,
    apply_illustrations,
    strip_illustrations,
)
from orv_ru.ports.repository import ChapterRepository


class IllustratedChapterRepository:
    """Expose manifest illustrations on reads without persisting them into translation files."""

    def __init__(
        self,
        base: ChapterRepository,
        specs: tuple[IllustrationSpec, ...],
    ) -> None:
        self._base = base
        self._specs = specs

    def list_chapter_numbers(self) -> list[int]:
        return self._base.list_chapter_numbers()

    def load(self, chapter_number: int) -> Chapter:
        return apply_illustrations(self._base.load(chapter_number), self._specs)

    def load_all(self) -> list[Chapter]:
        return [apply_illustrations(chapter, self._specs) for chapter in self._base.load_all()]

    def save(self, chapter: Chapter) -> Path:
        return self._base.save(strip_illustrations(chapter, self._specs))
