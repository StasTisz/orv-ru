from pathlib import Path

from orv_ru.translation import GlossaryLoader
from orv_ru.translation.glossary_checker import matches_forbidden_term

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GLOSSARY_PATH = PROJECT_ROOT / "glossary" / "orv_glossary.toml"


def test_project_glossary_integrity_and_invariants() -> None:
    glossary = GlossaryLoader.load(GLOSSARY_PATH)

    assert len(glossary.rules) >= 8
    assert len(glossary.entries) >= 130

    categories = {e.category for e in glossary.entries}
    expected_categories = {
        "characters",
        "side_characters",
        "constellations",
        "nebulae",
        "terms",
        "skills",
        "items",
        "locations",
    }
    assert expected_categories <= categories

    # Zero duplicate `source` keys (case-insensitive)
    seen_sources: dict[str, str] = {}
    for entry in glossary.entries:
        key = entry.source.lower()
        assert key not in seen_sources, f"Duplicate source term: {entry.source!r}"
        seen_sources[key] = entry.target

        # A canonical target must never trip its own forbidden list
        for bad in entry.forbidden:
            assert not matches_forbidden_term(
                bad, entry.target, canonical_target=entry.target
            ), (
                f"Entry {entry.source!r}: forbidden term {bad!r} matches target {entry.target!r}"
            )

    by_source = {e.source: e for e in glossary.entries}
    assert by_source["Secretive Plotter"].target != by_source["Sneaky Schemer"].target
    assert by_source["Oldest Dream"].target == "Древнейшая Мечта"
    assert by_source["Lee Dansu"].target == by_source["Lee Dansoo"].target == "Ли Дансу"
    assert by_source["Jaehwan"].target == by_source["Jeahwan"].target == "Джэхван"

    # Phase 0 editorial unifications (1A, 2A, 4A, SKILL.md sync)
    assert by_source["Min Jiwon"].target == by_source["Min Jiwoon"].target == "Мин Дживон"
    assert "Мин Джиун" in by_source["Min Jiwoon"].forbidden
    assert (
        by_source["King of No Killing"].target
        == by_source["Immortal King"].target
        == by_source["King of Immortality"].target
        == "Король Без Убийств"
    )
    assert by_source["Mass Production Maker"].target == "Массовый Производитель"
    assert by_source["Mass-Production Maker"].target == "Массовый Производитель"
    assert "Создатель Массового Производства" in by_source["Mass Production Maker"].forbidden
    assert by_source["Fighting Action Mode"].target == "Режим боевого экшена"
    assert by_source["Red Spider Lilies of Death"].target == "Ликорис Смерти"
    assert by_source["Asuka Ren"].target == "Асука Рен"
    assert "Асука Рэн" in by_source["Asuka Ren"].forbidden
    assert "Асука Рэн" not in by_source["Asuka Ren"].aliases
    # 1A: 속박 triad unified
    assert by_source["Redemption of Truth"].target == by_source["Restraint of Truth"].target == "Оковы Истины"
    assert by_source["Redemption of Life"].target == by_source["Binding of Life"].target == "Оковы Жизни"
    assert by_source["Restraint of Emotions"].target == by_source["Binding of Emotions"].target == "Оковы Эмоций"
    # 2A: studio adaptations for Murim epithets & Korean webnovel slang
    assert by_source["Cannery Factory"].target == "Цех закатки"
    assert by_source["Ilgeomtalhon Cheongada"].target == "Чхонха, Одномечный Похититель Душ"
    assert by_source["Yongcheondo"].target == "Клинок Драконьего Источника"

    from orv_ru.translation import lint_glossary

    lint_report = lint_glossary(glossary)
    assert lint_report.is_valid, f"Glossary lint failed: {lint_report.issues}"


def test_phase0_memory_artifacts_valid_and_compact() -> None:
    import re
    import tomllib

    traps_path = PROJECT_ROOT / "glossary" / "mtl_traps.toml"
    ledger_path = PROJECT_ROOT / "glossary" / "continuity_ledger.md"

    assert traps_path.is_file()
    assert ledger_path.is_file()

    traps_raw = tomllib.loads(traps_path.read_text(encoding="utf-8"))
    traps = traps_raw.get("traps", [])
    assert len(traps) >= 20

    seen_ids: set[str] = set()
    for trap in traps:
        tid = trap["id"]
        assert tid not in seen_ids, f"Duplicate trap id: {tid}"
        seen_ids.add(tid)
        for field_name in ("en_pattern", "ru_forbidden_pattern"):
            pat = trap.get(field_name, "")
            if pat:
                re.compile(pat, re.IGNORECASE)

    ledger_text = ledger_path.read_text(encoding="utf-8")
    # Must stay compact (< 12k tokens; ~30k chars safety budget for Russian markdown)
    assert len(ledger_text) < 35_000
    assert "ep_00" in ledger_text and "ep_67" in ledger_text
    assert "Оковы Истины" in ledger_text and "Оковы Эмоций" in ledger_text and "Оковы Жизни" in ledger_text
    assert "Массовый Производитель" in ledger_text

    # Gender & declension parity with `orv_glossary.toml` (commits 9a63b74, 5b1c9b8, and Phase 0 audit)
    assert not re.search(r"Иофиил[^|\n]*не\s+склоняется", ledger_text)
    assert "Иофиила" in ledger_text and "Иофиилу" in ledger_text
    assert "Киллер Кинга" in ledger_text and "Киллера Кинга" in ledger_text
    assert re.search(r"Чан Хаён[^\n|]*не\s+склоняется", ledger_text)
    assert re.search(r"Вэйлун Ван[^\n|]*склоняется", ledger_text)
    assert re.search(r"Пичхонхори[^\n|]*не\s+склоняется", ledger_text)
    assert "Святой Меча Пхачхон" not in ledger_text

    # Glossary internal notes must not contradict Jophiel 2nd-declension rule
    glossary = GlossaryLoader.load(GLOSSARY_PATH)
    for entry in glossary.entries:
        assert not re.search(r"Иофиил(?![ауео])", entry.notes), (
            f"Stale undeclined 'Иофиил' in glossary notes for {entry.source!r}: {entry.notes!r}"
        )

    # Check SKILL.md parity when present in workspace (may be absent in standalone CI checkouts)
    for candidate in (
        PROJECT_ROOT / ".agents" / "skills" / "orv-translate" / "SKILL.md",
        PROJECT_ROOT.parent / ".agents" / "skills" / "orv-translate" / "SKILL.md",
    ):
        if candidate.is_file():
            skill_text = candidate.read_text(encoding="utf-8")
            assert not re.search(r"Иофиил[^);\n]*не\s+склоняется", skill_text)
            assert "Иофиила" in skill_text and "Иофиилу" in skill_text
            assert "Киллер Кинга" in skill_text and "Киллера Кинга" in skill_text
            assert re.search(r"Чан Хаён[^\n]*не\s+склоняется", skill_text)
            assert "Гавриил" in skill_text
            assert "Ю Миа" in skill_text and "Хан Мёнго" in skill_text
            break
