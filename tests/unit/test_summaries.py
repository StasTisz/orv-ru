import json
from pathlib import Path

from orv_ru.app.cli import main
from orv_ru.domain.blocks import ImageBlock, ParagraphBlock
from orv_ru.domain.chapter import Chapter
from orv_ru.domain.story import StoryMetadata
from orv_ru.qa import QualityAuditor
from orv_ru.rendering import AssetResolver, HtmlBlockRenderer, StaticSiteBuilder, SummaryLoader


def test_summary_loader_and_collapsible_recap_rendering(tmp_path: Path) -> None:
    summaries_root = tmp_path / "summaries"
    images_dir = tmp_path / "images"
    images_dir.mkdir()

    saved = SummaryLoader.save_summary(
        summaries_root,
        "cont",
        553,
        "Первый абзац <тег>.\n\nВторой абзац.",
    )
    assert saved.is_file()
    loaded = SummaryLoader.load_for_story(summaries_root, "cont")
    assert loaded == {553: "Первый абзац <тег>.\n\nВторой абзац."}

    story = StoryMetadata(
        slug="cont",
        title="Побочная история",
        original_title="ORV Sequel",
        author="Sing Shong",
        language="ru",
        status="Онгоинг",
    )
    chapters = [
        Chapter(number=553, title="553 Пролог", blocks=(ParagraphBlock("Текст 553."),)),
        Chapter(number=554, title="554 Глава", blocks=(ParagraphBlock("Текст 554."),)),
    ]

    out_dir = tmp_path / "site_out"
    builder = StaticSiteBuilder(
        web_dir=Path(__file__).resolve().parents[2] / "web",
        block_renderer=HtmlBlockRenderer(),
        asset_resolver=AssetResolver(images_dir),
        summaries_dir=summaries_root,
    )
    builder.build(story, chapters, out_dir)

    html_553 = (out_dir / "stories" / "cont" / "read" / "ch_553.html").read_text(encoding="utf-8")
    html_554 = (out_dir / "stories" / "cont" / "read" / "ch_554.html").read_text(encoding="utf-8")

    assert '<details class="chapter-recap">' in html_553
    assert "Пересказ главы" in html_553
    assert "&lt;тег&gt;" in html_553
    assert "Второй абзац." in html_553
    assert '<details class="chapter-recap">' not in html_554


def test_qa_auditor_handles_injected_illustration_blocks() -> None:
    src = Chapter(
        number=583,
        title="583 Ep",
        blocks=(
            ParagraphBlock("First sentence."),
            ParagraphBlock("I can't stop here."),
        ),
    )
    dst_with_art = Chapter(
        number=583,
        title="583 Гл",
        blocks=(
            ParagraphBlock("Первое предложение."),
            ImageBlock("art.jpg", "Иллюстрация"),
            ParagraphBlock("Я могу остановиться здесь."),
        ),
    )

    rep = QualityAuditor().audit_chapter(dst_with_art, src)
    assert any(
        i.code == "NEGATION_POLARITY_MISMATCH" and i.block_index == 2
        for i in rep.issues
    )


def test_cli_summary_status_and_set_summary(tmp_path: Path, capsys) -> None:
    src_dir = tmp_path / "src"
    tr_dir = tmp_path / "tr"
    img_dir = tmp_path / "img"
    sum_dir = tmp_path / "summaries"
    src_dir.mkdir()
    tr_dir.mkdir()
    img_dir.mkdir()
    (tmp_path / "web").symlink_to(Path(__file__).resolve().parents[2] / "web")

    (src_dir / "553.txt").write_text("<title>553 Prologue\nHello.\n", encoding="utf-8")
    (tr_dir / "553.txt").write_text("<title>553 Пролог\nПривет.\n", encoding="utf-8")

    cfg = tmp_path / "config.toml"
    cfg.write_text(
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
summaries = "{sum_dir}"
glossary = "glossary/orv_glossary.toml"
site_output = "{tmp_path / 'site'}"
epub_output = "{tmp_path / 'epub'}"

[reader]
words_per_minute = 250
default_theme = "dark"
""",
        encoding="utf-8",
    )

    assert main(["--config", str(cfg), "summary-status", "--json"]) == 0
    st1 = json.loads(capsys.readouterr().out)
    assert st1["summaries_count"] == 0
    assert st1["next_missing"] == [553]

    assert main(["--config", str(cfg), "set-summary", "553", "--text", "Краткий итог главы.", "--json"]) == 0
    set_res = json.loads(capsys.readouterr().out)
    assert set_res["chapter_number"] == 553

    assert main(["--config", str(cfg), "summary-status", "--json"]) == 0
    st2 = json.loads(capsys.readouterr().out)
    assert st2["summaries_count"] == 1
    assert st2["missing_count"] == 0


def test_summary_validation_autofix_and_strict_cli(tmp_path: Path, capsys) -> None:
    src_dir = tmp_path / "src"
    tr_dir = tmp_path / "tr"
    img_dir = tmp_path / "img"
    sum_dir = tmp_path / "summaries"
    src_dir.mkdir()
    tr_dir.mkdir()
    img_dir.mkdir()
    (sum_dir / "cont").mkdir(parents=True)
    (tmp_path / "web").symlink_to(Path(__file__).resolve().parents[2] / "web")

    (src_dir / "553.txt").write_text(
        "<title>553 Prologue\nSecretive Plotter watched.\n", encoding="utf-8"
    )
    (tr_dir / "553.txt").write_text(
        "<title>553 Пролог\nСкрытный Интриган наблюдал.\n", encoding="utf-8"
    )
    (src_dir / "554.txt").write_text("<title>554 Ep\nHello world.\n", encoding="utf-8")
    (tr_dir / "554.txt").write_text("<title>554 Гл\nПривет мир.\n", encoding="utf-8")

    # Good typography after fix, long enough recap for 553; missing recap for 554.
    long_recap = (
        'Скрытный Интриган наблюдает за героем в метро и проверяет "навык" чтения..'
        + " История продолжается без остановок и раскрывает первую завязку сценария."
    )
    (sum_dir / "cont" / "553.txt").write_text(long_recap, encoding="utf-8")

    cfg = tmp_path / "config.toml"
    cfg.write_text(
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
summaries = "{sum_dir}"
glossary = "{Path(__file__).resolve().parents[2] / 'glossary' / 'orv_glossary.toml'}"
site_output = "{tmp_path / 'site'}"
epub_output = "{tmp_path / 'epub'}"

[reader]
words_per_minute = 250
default_theme = "dark"
""",
        encoding="utf-8",
    )

    # Fix typography + check missing 554 warning under --strict
    assert main(["--config", str(cfg), "validate-summaries", "--fix", "--no-morphology", "--strict", "--json"]) == 1
    rep = json.loads(capsys.readouterr().out)
    assert rep["fixes_count"] == 1
    assert any(
        iss["code"] == "MISSING_SUMMARY"
        for ch in rep["chapters"]
        for iss in ch["issues"]
    )
    cleaned = (sum_dir / "cont" / "553.txt").read_text(encoding="utf-8")
    assert "«навык»" in cleaned and "…" in cleaned

    # Forbidden glossary term is rejected by set-summary
    assert main(["--config", str(cfg), "set-summary", "553", "--text", "Скрытый Проектировщик наблюдал."]) == 1
    assert "FORBIDDEN_TERM_USED" in capsys.readouterr().out

    # Markup leak is caught as ERROR
    (sum_dir / "cont" / "554.txt").write_text("**Жирный заголовок** без конца", encoding="utf-8")
    assert main(["--config", str(cfg), "validate-summaries", "--no-morphology", "--json"]) == 1
    rep_err = json.loads(capsys.readouterr().out)
    codes = {iss["code"] for ch in rep_err["chapters"] for iss in ch["issues"]}
    assert "SUMMARY_MARKUP_LEAK" in codes
    assert "SUMMARY_ABRUPT_END" in codes
