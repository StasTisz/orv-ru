import json
from pathlib import Path

import pytest

from orv_ru.domain.blocks import ImageBlock, ParagraphBlock
from orv_ru.domain.chapter import Chapter
from orv_ru.domain.illustrations import IllustrationSpec, apply_illustrations, strip_illustrations
from orv_ru.domain.story import GlossaryEntry
from orv_ru.parsing import OrvMarkupParser, OrvMarkupSerializer
from orv_ru.rendering import AssetResolver, IllustrationLoader
from orv_ru.storage import FileSystemChapterRepository, IllustratedChapterRepository
from orv_ru.translation import Glossary, GlossaryChecker


def _spec(**overrides: object) -> IllustrationSpec:
    values = {
        "chapter": 553,
        "after_block_index": 0,
        "filename": "art.jpg",
        "classification": "canonical",
        "description": "Ким Докча",
        "artist": "",
        "source_url": "https://example.com/art",
    }
    values.update(overrides)
    return IllustrationSpec(**values)  # type: ignore[arg-type]


def test_illustration_loader_validates_and_labels_entries(tmp_path: Path) -> None:
    manifest = tmp_path / "cont.json"
    manifest.write_text(
        json.dumps(
            {
                "illustrations": [
                    {
                        "chapter": 553,
                        "after_block_index": 0,
                        "filename": "canonical.jpg",
                        "classification": "canonical",
                        "description": "Официальный арт",
                        "source_url": "https://example.com/canonical",
                    },
                    {
                        "chapter": 554,
                        "after_block_index": 2,
                        "filename": "fan.jpg",
                        "classification": "fan",
                        "description": "Фанатский арт",
                        "artist": "Artist",
                        "source_url": "https://example.com/fan",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    specs = IllustrationLoader.load_for_story(tmp_path, "cont")
    assert [spec.filename for spec in specs] == ["canonical.jpg", "fan.jpg"]
    assert specs[0].caption() == "Каноническая иллюстрация — Официальный арт"
    assert specs[1].caption() == "Пользовательская иллюстрация — Фанатский арт"

    manifest.write_text(
        json.dumps(
            {
                "illustrations": [
                    {
                        "chapter": 553,
                        "after_block_index": 0,
                        "filename": "../escape.jpg",
                        "classification": "canonical",
                        "description": "Небезопасный путь",
                        "source_url": "https://example.com/art",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unsafe filename"):
        IllustrationLoader.load_for_story(tmp_path, "cont")


def test_manifest_images_are_injected_and_not_persisted(tmp_path: Path) -> None:
    base = FileSystemChapterRepository(
        tmp_path / "chapters",
        OrvMarkupParser(),
        OrvMarkupSerializer(),
    )
    base.save(
        Chapter(
            number=553,
            title="553 Пролог",
            blocks=(ParagraphBlock("Первый абзац."), ParagraphBlock("Второй абзац.")),
        )
    )
    specs = (_spec(),)
    repo = IllustratedChapterRepository(base, specs)

    loaded = repo.load(553)
    assert isinstance(loaded.blocks[1], ImageBlock)
    assert loaded.blocks[1].filename == "art.jpg"
    assert "Каноническая иллюстрация" in loaded.blocks[1].alt

    repo.save(loaded)
    persisted = base.load(553)
    assert not any(isinstance(block, ImageBlock) for block in persisted.blocks)
    assert len(repo.load(553).blocks) == 3


def test_apply_and_strip_illustrations_preserve_anchor_order() -> None:
    chapter = Chapter(
        number=553,
        title="553 Пролог",
        blocks=(ParagraphBlock("A."), ParagraphBlock("B.")),
    )
    specs = (
        _spec(filename="first.jpg", after_block_index=0),
        _spec(filename="second.jpg", after_block_index=0),
        _spec(filename="third.jpg", after_block_index=1),
    )

    illustrated = apply_illustrations(chapter, specs)
    images = [block.filename for block in illustrated.blocks if isinstance(block, ImageBlock)]
    assert images == ["first.jpg", "second.jpg", "third.jpg"]
    assert strip_illustrations(illustrated, specs) == chapter


def test_glossary_checker_ignores_manifest_images_but_checks_prose() -> None:
    glossary = Glossary(
        entries=(
            GlossaryEntry(
                source="Kim Dokja",
                target="Ким Докча",
                category="characters",
            ),
        )
    )
    source = Chapter(
        number=553,
        title="553 Kim Dokja",
        blocks=(ParagraphBlock("Kim Dokja smiled."),),
    )
    translated = source.with_translated_content(
        title="553 Ким Докча",
        blocks=(
            ParagraphBlock("Ким Докча улыбнулся."),
            ImageBlock("art.jpg", "Каноническая иллюстрация — Ким Докча."),
        ),
    )

    report = GlossaryChecker().check(source, translated, glossary)
    assert report.is_valid
    assert report.issues == ()


def test_asset_resolver_prefers_local_then_reference(tmp_path: Path) -> None:
    local = tmp_path / "local"
    reference = tmp_path / "reference"
    local.mkdir()
    reference.mkdir()
    (local / "art.jpg").write_bytes(b"local")
    (reference / "art.jpg").write_bytes(b"reference")
    (reference / "cover.jpg").write_bytes(b"cover")

    resolver = AssetResolver((local, reference))
    assert resolver.resolve("art.jpg") == local / "art.jpg"
    assert resolver.resolve("cover.jpg") == reference / "cover.jpg"
    assert resolver.resolve("missing.jpg") is None
