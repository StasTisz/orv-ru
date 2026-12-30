import pytest

from orv_ru.domain.blocks import (
    BlankLineBlock,
    CoverBlock,
    DividerBlock,
    GenericBoxBlock,
    ImageBlock,
    NoticeBlock,
    ParagraphBlock,
    QuoteBlock,
    SystemWindowBlock,
)
from orv_ru.domain.chapter import Chapter
from orv_ru.domain.story import GlossaryEntry
from orv_ru.translation import (
    Glossary,
    TranslatedPayload,
    TranslationError,
    apply_payload,
    estimate_packet_tokens,
    extract_packet,
)


def test_extract_packet_excludes_media_and_apply_payload_preserves_structure() -> None:
    src = Chapter(
        number=795,
        title="795 Chapter",
        blocks=(
            CoverBlock("cover.jpg", ""),
            ParagraphBlock("First paragraph."),
            BlankLineBlock(),
            QuoteBlock("「Quote」<br>— Author"),
            SystemWindowBlock(("[Title]", "Line 1")),
            GenericBoxBlock(("Box",)),
            ImageBlock("art.png", "Art"),
            DividerBlock(),
        ),
    )
    glossary = Glossary(
        entries=(GlossaryEntry(source="Author", target="Автор", category="terms"),)
    )

    packet = extract_packet(src, glossary)
    assert [item.block_index for item in packet.items] == [1, 3, 4, 5]
    assert packet.items[1].expected_br_counts == (1,)
    assert len(packet.matched_glossary) == 1

    packet_dict = packet.to_dict()
    assert packet_dict["schema_version"] == 1
    assert len(packet_dict["items"]) == 4

    est = estimate_packet_tokens(packet)
    assert est["source_chars"] > 0
    assert est["estimated_total_tokens"] > est["estimated_input_tokens"]

    payload = TranslatedPayload.from_dict(
        {
            "chapter_number": 795,
            "title": "795 Глава",
            "items": [
                {"block_index": 1, "lines": ["Первый абзац."]},
                {"block_index": 3, "lines": ["「Цитата」<br>— Автор"]},
                {"block_index": 4, "lines": ["[Заголовок]", "Строка 1"]},
                {"block_index": 5, "lines": ["Рамка"]},
            ],
        }
    )
    dst = apply_payload(src, payload)
    assert dst.title == "795 Глава"
    assert dst.blocks[0] == src.blocks[0]
    assert dst.blocks[2] == BlankLineBlock()
    assert dst.blocks[6] == src.blocks[6]
    assert dst.blocks[7] == DividerBlock()
    assert isinstance(dst.blocks[3], QuoteBlock)
    assert dst.blocks[3].text == "「Цитата」<br>— Автор"


def test_apply_payload_rejects_missing_or_non_translatable_indices() -> None:
    src = Chapter(
        number=553,
        title="553",
        blocks=(CoverBlock("c.jpg", ""), ParagraphBlock("Hello")),
    )
    bad_non_translatable = TranslatedPayload.from_dict(
        {
            "chapter_number": 553,
            "title": "553",
            "items": [
                {"block_index": 0, "lines": ["hijack"]},
                {"block_index": 1, "lines": ["Привет"]},
            ],
        }
    )
    with pytest.raises(TranslationError, match="non-translatable"):
        apply_payload(src, bad_non_translatable)

    missing_item = TranslatedPayload.from_dict(
        {"chapter_number": 553, "title": "553", "items": []}
    )
    with pytest.raises(TranslationError, match="Missing translated content"):
        apply_payload(src, missing_item)


def test_apply_payload_drops_empty_or_drop_marker_notice_blocks() -> None:
    src = Chapter(
        number=633,
        title="633 Test",
        blocks=(
            ParagraphBlock("Intro."),
            NoticeBlock("[1] EN translator note."),
            NoticeBlock("[2] Another note."),
            ParagraphBlock("Outro."),
        ),
    )
    payload = TranslatedPayload.from_dict(
        {
            "chapter_number": 633,
            "title": "633 Тест",
            "items": [
                {"block_index": 0, "lines": ["Введение."]},
                {"block_index": 1, "lines": [""]},
                {"block_index": 2, "lines": ["__DROP__"]},
                {"block_index": 3, "lines": ["Финал."]},
            ],
        }
    )
    dst = apply_payload(src, payload)
    assert len(dst.blocks) == 2
    assert [b.plain_text() for b in dst.blocks] == ["Введение.", "Финал."]


def test_translator_hash_comments_droppable_but_story_tags_preserved() -> None:
    from orv_ru.domain.blocks import (
        align_blocks_allowing_dropped_notices,
        is_droppable_translator_note,
    )

    comment_lower = ParagraphBlock("# not sure here about the outer god's speech")
    comment_first_person = ParagraphBlock("# I think it is same for An Unknown Fear")
    story_tag_1 = ParagraphBlock("# Protagonist's Choice")
    story_tag_2 = ParagraphBlock("# Transcendence")

    assert is_droppable_translator_note(comment_lower) is True
    assert is_droppable_translator_note(comment_first_person) is True
    assert is_droppable_translator_note(story_tag_1) is False
    assert is_droppable_translator_note(story_tag_2) is False

    # apply_payload drops EN translator `# ` comments, keeps canonical story tags
    src = Chapter(
        number=813,
        title="813 Test",
        blocks=(
            ParagraphBlock("Before."),
            comment_lower,
            comment_first_person,
            story_tag_1,
            story_tag_2,
            ParagraphBlock("After."),
        ),
    )
    payload = TranslatedPayload.from_dict(
        {
            "chapter_number": 813,
            "title": "813 Тест",
            "items": [
                {"block_index": 0, "lines": ["До."]},
                {"block_index": 1, "lines": ["__DROP__"]},
                {"block_index": 2, "lines": ["__DROP__"]},
                {"block_index": 3, "lines": ["__DROP__"]},
                {"block_index": 4, "lines": ["__DROP__"]},
                {"block_index": 5, "lines": ["После."]},
            ],
        }
    )
    dst = apply_payload(src, payload)
    assert len(dst.blocks) == 4
    assert [b.plain_text() for b in dst.blocks] == ["До.", "__DROP__", "__DROP__", "После."]

    # align_blocks_allowing_dropped_notices aligns when `# ` translator comments are dropped
    aligned = align_blocks_allowing_dropped_notices(src.blocks, dst.blocks)
    assert aligned is not None
    assert len(aligned) == 4
    assert [src_pos for src_pos, _, _, _ in aligned] == [0, 3, 4, 5]

    # align_blocks_allowing_dropped_notices rejects dropping canonical story `# ` tags
    src_with_tag = (ParagraphBlock("Before."), story_tag_1, ParagraphBlock("After."))
    dst_missing_tag = (ParagraphBlock("До."), ParagraphBlock("После."))
    assert align_blocks_allowing_dropped_notices(src_with_tag, dst_missing_tag) is None


def test_translator_plug_continuations_are_droppable() -> None:
    from orv_ru.domain.blocks import align_blocks_allowing_dropped_notices, is_droppable_translator_note

    notice = NoticeBlock("One of the original translators can be supported on their Patreon: [patreon.com/EnaJames]")
    plug_1 = ParagraphBlock(
        "Or by buying Their books: [Never Give Up 1: I will save you!: James, Ena: 9798392200443: Amazon.com: Books]"
    )
    plug_2 = ParagraphBlock("If you’re broke, no worries!")

    assert is_droppable_translator_note(notice) is True
    assert is_droppable_translator_note(plug_1) is True
    assert is_droppable_translator_note(plug_2) is True

    src = Chapter(number=853, title="853 Test", blocks=(ParagraphBlock("End."), notice, plug_1, plug_2))
    payload = TranslatedPayload.from_dict(
        {
            "chapter_number": 853,
            "title": "853 Тест",
            "items": [
                {"block_index": 0, "lines": ["Конец."]},
                {"block_index": 1, "lines": ["__DROP__"]},
                {"block_index": 2, "lines": ["__DROP__"]},
                {"block_index": 3, "lines": ["__DROP__"]},
            ],
        }
    )
    dst = apply_payload(src, payload)
    assert len(dst.blocks) == 1
    assert dst.blocks[0].plain_text() == "Конец."
    aligned = align_blocks_allowing_dropped_notices(src.blocks, dst.blocks)
    assert aligned is not None
    assert [src_pos for src_pos, _, _, _ in aligned] == [0]
