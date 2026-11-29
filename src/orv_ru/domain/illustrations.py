"""Illustration metadata and non-destructive chapter composition."""

from __future__ import annotations

from dataclasses import dataclass

from orv_ru.domain.blocks import Block, ImageBlock
from orv_ru.domain.chapter import Chapter

_CLASSIFICATION_LABELS = {
    "canonical": "Каноническая иллюстрация",
    "adjacent_canon": "Около канона",
    "fan": "Пользовательская иллюстрация",
}


@dataclass(frozen=True)
class IllustrationSpec:
    """One attributed illustration anchored after a stable source block index."""

    chapter: int
    after_block_index: int
    filename: str
    classification: str
    description: str
    artist: str
    source_url: str

    def caption(self) -> str:
        label = _CLASSIFICATION_LABELS[self.classification]
        description = self.description.strip().rstrip(".")
        parts = [f"{label} — {description}."]
        if self.artist:
            parts.append(f"Художник: {self.artist.strip()}.")
        parts.append(f"Источник: {self.source_url.strip()}")
        return " ".join(parts)

    def image_block(self) -> ImageBlock:
        return ImageBlock(filename=self.filename, alt=self.caption())


def apply_illustrations(
    chapter: Chapter,
    specs: tuple[IllustrationSpec, ...],
) -> Chapter:
    """Return a chapter with manifest images inserted after their original block anchors."""
    relevant = tuple(spec for spec in specs if spec.chapter == chapter.number)
    if not relevant:
        return chapter

    original = chapter.blocks
    existing = {
        (block.filename, block.alt)
        for block in original
        if isinstance(block, ImageBlock)
    }
    insertions: dict[int, list[ImageBlock]] = {}
    for spec in relevant:
        if spec.after_block_index >= len(original):
            raise ValueError(
                f"Illustration anchor {spec.after_block_index} is out of range "
                f"for chapter {chapter.number} ({len(original)} blocks)"
            )
        image = spec.image_block()
        if (image.filename, image.alt) in existing:
            continue
        insertions.setdefault(spec.after_block_index, []).append(image)

    if not insertions:
        return chapter

    blocks: list[Block] = []
    for idx, block in enumerate(original):
        blocks.append(block)
        blocks.extend(insertions.get(idx, ()))
    return chapter.with_translated_content(chapter.title, tuple(blocks))


def strip_illustrations(
    chapter: Chapter,
    specs: tuple[IllustrationSpec, ...],
) -> Chapter:
    """Remove only manifest-managed images before persisting a translated chapter."""
    managed = {
        (spec.filename, spec.caption())
        for spec in specs
        if spec.chapter == chapter.number
    }
    if not managed:
        return chapter
    blocks = tuple(
        block
        for block in chapter.blocks
        if not (
            isinstance(block, ImageBlock)
            and (block.filename, block.alt) in managed
        )
    )
    if len(blocks) == len(chapter.blocks):
        return chapter
    return chapter.with_translated_content(chapter.title, blocks)
