from orv_ru.domain.blocks import (
    ConstellationBlock,
    CoverBlock,
    ImageBlock,
    NoticeBlock,
    ParagraphBlock,
    QuoteBlock,
    SystemMessageBlock,
    SystemWindowBlock,
)
from orv_ru.domain.chapter import Chapter
from orv_ru.domain.validation import Severity
from orv_ru.parsing.validator import StructuralValidator


def test_validate_chapter_catches_errors_and_warnings() -> None:
    bad = Chapter(
        number=1,
        title="   ",
        blocks=(
            CoverBlock("", ""),
            ParagraphBlock("<!>leaked tag"),
            SystemWindowBlock(("<!>[Nested]", "Line")),
        ),
    )
    report = StructuralValidator().validate_chapter(bad)

    assert not report.is_valid
    error_codes = {i.code for i in report.errors}
    warning_codes = {i.code for i in report.warnings}
    assert {"EMPTY_TITLE", "EMPTY_ASSET_FILENAME"} <= error_codes
    assert {"RAW_TAG_IN_PARAGRAPH", "RAW_TAG_IN_CONTAINER"} <= warning_codes


def test_validate_translation_accepts_valid_russian_translation() -> None:
    src = Chapter(
        number=553,
        title="553 Prologue",
        blocks=(
            CoverBlock("cover.jpg", ""),
            ParagraphBlock("Hello world."),
            QuoteBlock("「Quote」<br>— Author"),
            SystemWindowBlock(("[Title]", "Line 1")),
        ),
    )
    dst = src.with_translated_content(
        title="553 Пролог",
        blocks=(
            CoverBlock("cover.jpg", ""),
            ParagraphBlock("Привет, мир."),
            QuoteBlock("「Цитата」<br>— Автор"),
            SystemWindowBlock(("[Заголовок]", "Строка 1")),
        ),
    )

    report = StructuralValidator().validate_translation(src, dst)
    assert report.is_valid
    assert report.issues == ()


def test_validate_translation_detects_all_structural_regressions() -> None:
    src = Chapter(
        number=553,
        title="553 Prologue",
        blocks=(
            CoverBlock("cover.jpg", ""),
            ParagraphBlock("Hello world."),
            QuoteBlock("「Quote」<br>— Author"),
            SystemWindowBlock(("[Title]", "Line 1")),
            SystemMessageBlock("[System]"),
        ),
    )

    # 1. Block count mismatch
    fewer = src.with_translated_content("553 Пролог", src.blocks[:-1])
    rep_count = StructuralValidator().validate_translation(src, fewer)
    assert "BLOCK_COUNT_MISMATCH" in {i.code for i in rep_count.errors}

    # 2. Mutated cover filename, emptied paragraph, dropped <br>, changed window line count, swapped tag kind
    corrupted = src.with_translated_content(
        title="553 Пролог",
        blocks=(
            CoverBlock("renamed.jpg", ""),
            ParagraphBlock("   "),
            QuoteBlock("「Цитата」 — Автор"),
            SystemWindowBlock(("[Заголовок]",)),
            ParagraphBlock("[Система]"),
        ),
    )
    rep_bad = StructuralValidator().validate_translation(src, corrupted)
    assert not rep_bad.is_valid
    by_idx = {(i.block_index, i.code) for i in rep_bad.errors}
    assert (0, "STRUCTURAL_SIGNATURE_MISMATCH") in by_idx
    assert (1, "EMPTY_TRANSLATED_BLOCK") in by_idx
    assert (2, "STRUCTURAL_SIGNATURE_MISMATCH") in by_idx
    assert (3, "STRUCTURAL_SIGNATURE_MISMATCH") in by_idx
    assert (4, "BLOCK_KIND_MISMATCH") in by_idx
    assert all(i.severity == Severity.ERROR for i in rep_bad.errors)


def test_validate_translation_allows_manifest_illustrations() -> None:
    src = Chapter(
        number=553,
        title="553 Prologue",
        blocks=(ParagraphBlock("Hello world."),),
    )
    dst = src.with_translated_content(
        title="553 Пролог",
        blocks=(
            ParagraphBlock("Привет, мир."),
            ImageBlock("art.jpg", "Каноническая иллюстрация — тест."),
        ),
    )

    report = StructuralValidator().validate_translation(src, dst)
    assert report.is_valid
    assert report.issues == ()


def test_validate_translation_allows_dropped_notice_but_rejects_dropped_paragraph() -> None:
    src = Chapter(
        number=601,
        title="601 Test",
        blocks=(
            ParagraphBlock("Before."),
            NoticeBlock("[1] Translator note."),
            ParagraphBlock("After."),
        ),
    )
    dst_dropped_notice = src.with_translated_content(
        title="601 Тест",
        blocks=(
            ParagraphBlock("До."),
            ParagraphBlock("После."),
        ),
    )
    rep_ok = StructuralValidator().validate_translation(src, dst_dropped_notice)
    assert rep_ok.is_valid
    assert rep_ok.issues == ()

    dst_dropped_para = src.with_translated_content(
        title="601 Тест",
        blocks=(
            NoticeBlock("[1] Примечание."),
            ParagraphBlock("После."),
        ),
    )
    rep_bad = StructuralValidator().validate_translation(src, dst_dropped_para)
    assert not rep_bad.is_valid
    assert "BLOCK_COUNT_MISMATCH" in {i.code for i in rep_bad.errors}


def test_validate_translation_warns_on_system_message_constellation_swap() -> None:
    src = Chapter(
        number=728,
        title="728 Test",
        blocks=(
            SystemMessageBlock("[Stop, idiots!]"),
            ConstellationBlock("[Story fragment...]"),
        ),
    )
    dst = src.with_translated_content(
        title="728 Тест",
        blocks=(
            ConstellationBlock("[Стойте, идиоты!]"),
            SystemMessageBlock("[Фрагмент Истории...]"),
        ),
    )
    rep = StructuralValidator().validate_translation(src, dst)
    assert rep.is_valid
    assert rep.errors == ()
    assert len(rep.warnings) == 2
    assert all(w.code == "BLOCK_KIND_MISMATCH" and w.severity == Severity.WARNING for w in rep.warnings)

    dst_err = src.with_translated_content(
        title="728 Тест",
        blocks=(
            ParagraphBlock("Стойте, идиоты!"),
            SystemMessageBlock("[Фрагмент Истории...]"),
        ),
    )
    rep_err = StructuralValidator().validate_translation(src, dst_err)
    assert not rep_err.is_valid
    assert any(e.code == "BLOCK_KIND_MISMATCH" and e.block_index == 0 for e in rep_err.errors)


def test_validate_translation_allows_dropped_notice_with_system_constellation_swap() -> None:
    src = Chapter(
        number=768,
        title="768 Test",
        blocks=(
            ParagraphBlock("Before."),
            NoticeBlock("yang = sheep in korean***"),
            SystemMessageBlock("[Long time no see.]"),
            ParagraphBlock("After."),
        ),
    )
    dst = src.with_translated_content(
        title="768 Тест",
        blocks=(
            ParagraphBlock("До."),
            ConstellationBlock("[Давно не виделись.]"),
            ParagraphBlock("После."),
        ),
    )
    rep = StructuralValidator().validate_translation(src, dst)
    assert rep.is_valid
    assert rep.errors == ()
    assert len(rep.warnings) == 1
    assert rep.warnings[0].code == "BLOCK_KIND_MISMATCH"
    assert rep.warnings[0].severity == Severity.WARNING
