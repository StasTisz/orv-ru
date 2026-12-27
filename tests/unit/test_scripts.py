import importlib.util
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_script(name: str):
    path = PROJECT_ROOT / "scripts" / name
    mod_name = f"_test_script_{name.replace('.py', '')}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_agent_helper_scripts_end_to_end(tmp_path: Path, capsys) -> None:
    src_dir = tmp_path / "src_chapters"
    tr_dir = tmp_path / "tr_chapters"
    img_dir = tmp_path / "images"
    work_dir = tmp_path / "work"
    src_dir.mkdir()
    tr_dir.mkdir()
    img_dir.mkdir()

    (src_dir / "553.txt").write_text("<title>553 Prologue\nKim Dokja smiled.\n", encoding="utf-8")
    (tr_dir / "553.txt").write_text("<title>553 Пролог\nКим Докча улыбнулся.\n", encoding="utf-8")
    (tmp_path / "web").symlink_to(PROJECT_ROOT / "web")

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f"""[story]
slug = "cont"
title = "Побочная история"
original_title = "ORV Sequel"
author = "Sing Shong"
language = "ru"
status = "Онгоинг"

[paths]
source_chapters = "{src_dir}"
translated_chapters = "{tr_dir}"
assets_images = "{img_dir}"
glossary = "{PROJECT_ROOT / 'glossary' / 'orv_glossary.toml'}"
site_output = "{tmp_path / 'out_site'}"
epub_output = "{tmp_path / 'out_epub'}"

[reader]
words_per_minute = 250
default_theme = "dark"
""",
        encoding="utf-8",
    )

    next_packet = _load_script("next_packet.py")
    assert next_packet.main(
        ["--config", str(cfg_path), "--chapter", "553", "--work-dir", str(work_dir)]
    ) == 0
    out_next = json.loads(capsys.readouterr().out)
    assert len(out_next["exported"]) == 1
    assert (work_dir / "packet_553.json").is_file()

    verify_and_build = _load_script("verify_and_build.py")
    assert verify_and_build.main(
        ["--config", str(cfg_path), "--strict-glossary", "--json"]
    ) == 0
    out_build = json.loads(capsys.readouterr().out)
    assert out_build["ok"] is True
    assert out_build["chapters_built"] == 1
    assert Path(out_build["epub_file"]).is_file()
    assert (Path(out_build["site_dir"]) / "stories" / "cont" / "read" / "ch_553.html").is_file()


def test_audit_summaries_glossary_skips_inflected_other_canonical_targets() -> None:
    from orv_ru.domain.story import GlossaryEntry
    from orv_ru.translation.glossary import Glossary

    mod = _load_script("audit_summaries_glossary.py")
    glossary = Glossary(
        entries=(
            GlossaryEntry(
                source="Breaking the Sky Sword Saint",
                target="Святая, Рассекающая Небеса Мечом",
                category="characters",
            ),
            GlossaryEntry(
                source="Pacheon Swordsman",
                target="Мечница Пхачхон",
                category="terms",
                aliases=(
                    "Святая, Рассекающая Небеса Мечом",
                    "Святой, Рассекающей Небеса Мечом",
                    "Святую, Рассекающую Небеса Мечом",
                    "Неканоничная Форма",
                ),
            ),
            GlossaryEntry(
                source="One-Eyed Father",
                target="Одноглазый Отец",
                category="constellations",
                aliases=("Одноглазого Отца",),
            ),
            GlossaryEntry(
                source="73rd Demon Realm",
                target="73-й Мир Демонов",
                category="locations",
                aliases=("73-го Мира Демонов",),
            ),
            GlossaryEntry(
                source="Sage's Eye",
                target="Очи Мудреца",
                category="skills",
                aliases=("Очами Мудреца", "Очей Мудреца"),
            ),
            GlossaryEntry(
                source="The Three Little Pigs",
                target="Три поросёнка",
                category="terms",
                aliases=("Трёх поросят", "тремя поросятами"),
            ),
            GlossaryEntry(
                source="The One Who Brought Ten Lambs",
                target="Тот, Кто Принёс Десять Ягнят",
                category="constellations",
                aliases=("Того, Кто Принёс Десять Ягнят",),
            ),
            GlossaryEntry(
                source="Death Sword",
                target="Меч Демонического Обезглавливания Четырёх Инь",
                category="items",
                aliases=("Меч Смерти", "Мечом Смерти"),
            ),
        )
    )
    non_canon = mod._build_non_canonical_aliases(glossary)
    flagged_aliases = {alias for alias, _, _ in non_canon}

    # Inflections of canonical targets, irregular stems, ordinals, and allowed short aliases must NOT be flagged
    assert "Святой, Рассекающей Небеса Мечом" not in flagged_aliases
    assert "Святую, Рассекающую Небеса Мечом" not in flagged_aliases
    assert "Одноглазого Отца" not in flagged_aliases
    assert "73-го Мира Демонов" not in flagged_aliases
    assert "Очами Мудреца" not in flagged_aliases
    assert "Очей Мудреца" not in flagged_aliases
    assert "Трёх поросят" not in flagged_aliases
    assert "тремя поросятами" not in flagged_aliases
    assert "Того, Кто Принёс Десять Ягнят" not in flagged_aliases
    assert "Мечом Смерти" not in flagged_aliases
    # Genuine non-canonical alias must still be flagged
    assert "Неканоничная Форма" in flagged_aliases


def test_audit_mtl_and_compression_detects_all_phase0_anomalies(tmp_path: Path) -> None:
    from orv_ru.domain.blocks import ImageBlock, NoticeBlock, ParagraphBlock
    from orv_ru.domain.chapter import Chapter
    from orv_ru.domain.story import GlossaryEntry
    from orv_ru.qa.rules import QualityAuditor
    from orv_ru.translation.glossary import Glossary
    from orv_ru.translation.glossary_checker import GlossaryChecker

    mod = _load_script("audit_mtl_and_compression.py")
    traps = mod.load_mtl_traps(PROJECT_ROOT / "glossary" / "mtl_traps.toml")
    assert len(traps) >= 20

    # Test phantom cluster detector on a synthetic split entity
    synth_glossary = Glossary(
        entries=(
            GlossaryEntry(source="Min Jiwon", target="Мин Дживон", category="side_characters"),
            GlossaryEntry(source="Min Jiwoon", target="Мин Джиун", category="side_characters"),
            GlossaryEntry(
                source="King of Immortality",
                target="Король Без Убийств",
                category="terms",
                forbidden=("Бессмертный Король", "Бессмертного Короля", "Король Бессмертных"),
            ),
            GlossaryEntry(
                source="One-Eyed Matreya",
                target="Одноглазый Отец",
                category="constellations",
                distinct_from=("One-eyed Maitreya",),
            ),
            GlossaryEntry(
                source="One-eyed Maitreya",
                target="Одноглазый Майтрея",
                category="constellations",
                distinct_from=("One-Eyed Matreya",),
            ),
        )
    )
    phantoms = mod.find_glossary_phantom_clusters(synth_glossary)
    phantom_pairs = {tuple(sorted((p.source_a, p.source_b))) for p in phantoms}
    assert ("Min Jiwon", "Min Jiwoon") in phantom_pairs
    # distinct_from pairs must NOT be flagged as phantoms
    assert ("One-Eyed Matreya", "One-eyed Maitreya") not in phantom_pairs

    # Test chapter audit with dropped EN notice (alignment must succeed!), compression,
    # Constellation -> lowercase звёзд, MTL trap, leftover notice, untranslated img, and chapter<->summary mismatch
    src = Chapter(
        number=998,
        title="998 Test Chapter",
        blocks=(
            NoticeBlock("[1] Translator note dropped in RU."),
            ParagraphBlock(
                "The Constellations watched quietly as the King of Immortality stepped forward "
                "across the shattered arena, holding his broken blade high while sparks crackled."
            ),
            ParagraphBlock("Ilgeomtalhon Cheongada! He shouted loudly."),
            ParagraphBlock("Plain ending line for alignment parity check."),
        ),
    )
    dst = Chapter(
        number=998,
        title="998 Тестовая глава",
        blocks=(
            # Dropped NoticeBlock is tolerated by align_blocks_allowing_dropped_notices!
            ParagraphBlock("Звёзды смотрели на Бессмертного Короля в 41-м витке."),
            ParagraphBlock("— Ильгомтальхон Чхонга! — крикнул он."),
            ParagraphBlock("Тц-тц-тц — вспыхнули искры."),
            NoticeBlock("TL note left behind."),
            ImageBlock("795_art.png", "Jeahwan Image"),
        ),
    )
    # Wait: extra NoticeBlock in RU breaks 1:1 alignment! Let's first test WITH clean alignment
    dst_aligned = Chapter(
        number=998,
        title="998 Тестовая глава",
        blocks=(
            ParagraphBlock("Звёзды смотрели на Бессмертного Короля в 41-м витке."),
            ParagraphBlock("— Ильгомтальхон Чхонга! — крикнул он."),
            ParagraphBlock("Тц-тц-тц — вспыхнули искры."),
            ImageBlock("795_art.png", "Jeahwan Image"),
        ),
    )
    summary_text = (
        "Король Без Убийств выходит на арену в 41-м витке.\n\n"
        "Судьба чужой мировой линии и жизнь самого гостя теперь висят на одной тонкой нити."
    )

    res = mod.audit_single_chapter(
        chapter_num=998,
        source=src,
        translated=dst_aligned,
        summary_text=summary_text,
        glossary=synth_glossary,
        traps=traps,
        glossary_checker=GlossaryChecker(),
        quality_auditor=QualityAuditor(),
    )
    codes = {f.code for f in res.findings}
    assert res.alignment_ok is True
    assert res.severe_compressed_blocks >= 1
    assert "BLOCK_SEVERE_COMPRESSION" in codes
    assert "CONSTELLATION_LOWERCASE_STARS" in codes
    assert "VITOK_LEAK_CHAPTER" in codes
    assert "SUMMARY_VITOK_LEAK" in codes
    assert "MTL_TRAP:immortal_king_no_killing" in codes
    assert "MTL_TRAP:ilgeomtalhon_cheongada" in codes
    assert "MTL_TRAP:tsutsutsu_sparks" in codes
    assert "UNTRANSLATED_IMG_CAPTION" in codes
    assert "CHAPTER_SUMMARY_TERM_MISMATCH" in codes
    assert "SUMMARY_PARAGRAPH_COUNT" in codes
    assert "SUMMARY_TOO_SHORT_STUDIO" in codes
    assert any(c.startswith("SUMMARY_WATERY_CLICHE:") for c in codes)
    assert res.recommended_mode == "retranslate"

    # Now verify alignment failure is caught explicitly when RU has an unexpected extra block
    res_unaligned = mod.audit_single_chapter(
        chapter_num=998,
        source=src,
        translated=dst,
        summary_text=summary_text,
        glossary=synth_glossary,
        traps=traps,
        glossary_checker=GlossaryChecker(),
        quality_auditor=QualityAuditor(),
    )
    assert res_unaligned.alignment_ok is False
    assert any(f.code == "BLOCK_ALIGNMENT_FAILED" for f in res_unaligned.findings)
    assert res_unaligned.leftover_notices == 1

    # Edge case: adjective "Звёздного Потока" WITHOUT "Созвездие" must NOT trigger CONSTELLATION_LOWERCASE_STARS
    src_adj = Chapter(
        number=999,
        title="999 Edge",
        blocks=(ParagraphBlock("A Constellation gazed down upon the Star Stream."),),
    )
    dst_adj = Chapter(
        number=999,
        title="999 Граничный случай",
        blocks=(ParagraphBlock("Он взирал вниз на Звёздный Поток."),),
    )
    res_adj = mod.audit_single_chapter(
        chapter_num=999,
        source=src_adj,
        translated=dst_adj,
        summary_text=None,
        glossary=synth_glossary,
        traps=traps,
        glossary_checker=GlossaryChecker(),
        quality_auditor=QualityAuditor(),
    )
    assert res_adj.constellation_star_downgrades == 0
    assert any(f.code == "SUMMARY_MISSING" for f in res_adj.findings)


def test_audit_mtl_and_compression_regression_guards() -> None:
    from orv_ru.domain.blocks import BlankLineBlock, ConstellationBlock, ParagraphBlock, QuoteBlock
    from orv_ru.domain.chapter import Chapter
    from orv_ru.domain.story import GlossaryEntry
    from orv_ru.qa.rules import QualityAuditor
    from orv_ru.translation.glossary import Glossary
    from orv_ru.translation.glossary_checker import GlossaryChecker

    mod = _load_script("audit_mtl_and_compression.py")
    traps = mod.load_mtl_traps(PROJECT_ROOT / "glossary" / "mtl_traps.toml")

    glossary = Glossary(
        entries=(
            GlossaryEntry(
                source="Secretive Plotter",
                target="Скрытный Интриган",
                category="constellations",
                forbidden=("Коварный Интриган",),
                distinct_from=("Sneaky Schemer",),
            ),
            GlossaryEntry(
                source="Sneaky Schemer",
                target="Коварный Интриган",
                category="constellations",
                forbidden=("Скрытный Интриган",),
                distinct_from=("Secretive Plotter",),
            ),
            GlossaryEntry(
                source="Probability",
                target="Вероятность",
                category="terms",
                forbidden=("Правдоподобие",),
            ),
            GlossaryEntry(
                source="One-Eyed Father",
                target="Одноглазый Отец",
                category="constellations",
                forbidden=("Одноглазый Майтрея",),
                distinct_from=("One-eyed Maitreya",),
            ),
            GlossaryEntry(
                source="One-eyed Maitreya",
                target="Одноглазый Майтрея",
                category="constellations",
                distinct_from=("One-Eyed Father",),
            ),
        )
    )

    # 1. Benign inline prose kind variations (paragraph<->quote, constellation<->paragraph)
    #    must KEEP alignment_ok=True and NOT trigger BLOCK_ALIGNMENT_FAILED.
    # 2. distinct_from siblings (Secretive Plotter + Sneaky Schemer) & Odin + Gung Ye in distinct blocks
    #    must NOT false-positive on CHAPTER_SUMMARY_TERM_MISMATCH or MTL_TRAP:one_eyed_odin_vs_gungye.
    # 3. Unrelated block with "правдоподобна" must NOT false-positive on Probability parity.
    src = Chapter(
        number=879,
        title="879 Regression Guard",
        blocks=(
            ConstellationBlock("[Avatar.]"),
            ParagraphBlock("Secretive Plotter watched Sneaky Schemer use Probability."),
            ParagraphBlock("This story seems plausible to everyone watching."),
            ParagraphBlock("One-Eyed Father spoke from Asgard."),
            ParagraphBlock("One-Eyed Maitreya nodded silently."),
        ),
    )
    dst = Chapter(
        number=879,
        title="879 Тест",
        blocks=(
            ParagraphBlock("[Аватар.]"),
            QuoteBlock("「Скрытный Интриган наблюдал, как Коварный Интриган тратит Вероятность.」"),
            ParagraphBlock("Эта история кажется всем правдоподобной."),
            ParagraphBlock("Одноглазый Отец заговорил из Асгарда."),
            ParagraphBlock("Одноглазый Майтрея молча кивнул."),
        ),
    )
    summary_clean = "Коварный Интриган и Скрытный Интриган обсуждают Вероятность. Режим Боевого Действия упоминается отдельно."
    res = mod.audit_single_chapter(
        chapter_num=879,
        source=src,
        translated=dst,
        summary_text=summary_clean,
        glossary=glossary,
        traps=traps,
        glossary_checker=GlossaryChecker(),
        quality_auditor=QualityAuditor(),
    )
    codes = {f.code for f in res.findings}
    assert res.alignment_ok is True
    assert "BLOCK_ALIGNMENT_FAILED" not in codes
    assert res.parity_mismatches == 0
    assert "CHAPTER_SUMMARY_TERM_MISMATCH" not in codes
    assert "MTL_TRAP:one_eyed_odin_vs_gungye" not in codes
    # Summary RU-only MTL trap must still be caught even when EN lacked "Battle Action Mode"
    assert "SUMMARY_MTL_TRAP:battle_action_mode_drift" in codes

    # 4. Structural anchor mismatch (BlankLineBlock vs ParagraphBlock) MUST still fail alignment!
    src_shift = Chapter(
        number=880,
        title="880 Shift",
        blocks=(ParagraphBlock("One."), BlankLineBlock(), ParagraphBlock("Two.")),
    )
    dst_shift = Chapter(
        number=880,
        title="880 Сдвиг",
        blocks=(BlankLineBlock(), ParagraphBlock("Один."), ParagraphBlock("Два.")),
    )
    res_shift = mod.audit_single_chapter(
        chapter_num=880,
        source=src_shift,
        translated=dst_shift,
        summary_text=None,
        glossary=glossary,
        traps=traps,
        glossary_checker=GlossaryChecker(),
        quality_auditor=QualityAuditor(),
    )
    assert res_shift.alignment_ok is False
    assert any(f.code == "BLOCK_ALIGNMENT_FAILED" for f in res_shift.findings)
