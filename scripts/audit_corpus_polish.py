"""Read-only whole-corpus polish & consistency scanner for ORV Side Story (`cont 553-1068`).

Highlights remaining suspicious spots across chapters, summaries, glossary,
MTL traps ledger, continuity ledger, and README progress counters so final
spot-fixes can be targeted cleanly without modifying any corpus files.

Usage:
    PYTHONPATH=src uv run python scripts/audit_corpus_polish.py
    PYTHONPATH=src uv run python scripts/audit_corpus_polish.py --start 947 --end 1068 --verbose
    PYTHONPATH=src uv run python scripts/audit_corpus_polish.py --json-out data/work/polish_scan.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from orv_ru.domain.blocks import align_blocks_allowing_dropped_notices  # noqa: E402
from orv_ru.parsing.parser import OrvMarkupParser  # noqa: E402
from orv_ru.translation.glossary import GlossaryLoader  # noqa: E402
from orv_ru.translation.glossary_checker import GlossaryChecker, lint_glossary  # noqa: E402

BLOCKS: tuple[tuple[str, int, int], ...] = (
    ("553-599 (Блок 1)", 553, 599),
    ("600-662 (Блок 2)", 600, 662),
    ("663-722 (Блок 3)", 663, 722),
    ("723-775 (Блок 4)", 723, 775),
    ("776-816 (Блок 5)", 776, 816),
    ("817-850 (Блок 6)", 817, 850),
    ("851-897 (Блок 7)", 851, 897),
    ("898-946 (Блок 8)", 898, 946),
    ("947-1068 (Фаза 1)", 947, 1068),
)

CALQUE_PATTERNS: dict[str, re.Pattern[str]] = {
    "является/являлся": re.compile(r"\bявля(?:ется|лся|лась|лось|лись|ются)\b", re.I),
    "своего рода": re.compile(r"\bсвоего\s+рода\b", re.I),
    "по какой-то причине": re.compile(r"\bпо\s+какой-то\s+причине\b", re.I),
    "не мог не": re.compile(r"\bне\s+мог(?:ла|ли)?\s+не\b", re.I),
    "сделал шаг вперёд": re.compile(r"\bсделал[аи]?\s+шаг\s+впер[её]д\b", re.I),
    "кивнул головой": re.compile(r"\bкивнул[аи]?\s+головой\b", re.I),
    "уголки губ": re.compile(r"\bуголк[а-яё]*\s+губ\b", re.I),
}

LORE_PATTERNS: dict[str, re.Pattern[str]] = {
    "washington_east_dome": re.compile(r"Восточн\w+\s+Вашингтон", re.I),
    "min_jiwoon": re.compile(r"Мин\s+Джиун", re.I),
    "killera_kinga": re.compile(r"Киллера\s+Кинг", re.I),
    "svyatoy_mecha_pacheon": re.compile(r"Святой\s+Меча\s+Пхачхон|Мечник\s+Пхачхон", re.I),
    "fem_canon_titles": re.compile(r"Повелительниц\w+\s+Зверей|Хранительниц\w+\s+Мандалы", re.I),
    "devil_horizon": re.compile(r"Дьявол\w*\s+Горизонта", re.I),
    "twin_dragon_old": re.compile(r"Меч[ауе]?\s+Двойного\s+Дракона|Двойн\w+\s+Дракон\w+\s+Меч", re.I),
    "daily_invoice_old": re.compile(r"Суточн\w+\s+Сч[её]т", re.I),
    "bog_tsar_groma": re.compile(r"Бог[а-яё]*-Цар[а-яё]*\s+Грома", re.I),
    "pochinshchik": re.compile(r"Починщик\w*\s+Записей", re.I),
    "asuka_ren_e": re.compile(r"Асук\w*\s+Рэн|\bРэн-сси", re.I),
    "immortal_king_old": re.compile(r"Корол\w+\s+Бессмертных|Бессмертн\w+\s+Корол", re.I),
    "turtle_dragon_old": re.compile(r"Черепаш\w+\s+Дракон", re.I),
    "battle_action_old": re.compile(r"Режим\w*\s+Боевого\s+Действия", re.I),
    "sokbak_old": re.compile(r"(?:Искуплени|Подавлени|Сдерживани)[еяю]\s+(?:Истины|Жизни|Эмоций)", re.I),
    "cannery_old": re.compile(r"консервн\w*\s+фабрик|фабрик\w*\s+консерв", re.I),
    "jang_hayeon_decl": re.compile(r"Чан\s+Хаён[ауеом]\b"),
    "yophiel_bad": re.compile(r"\b(?:Иофиль|Йофиэль)\b", re.I),
    "venni_bad": re.compile(r"\bВэнни\b", re.I),
    "samyeong_hyphen": re.compile(r"Самён-тэс|Учител\w+\s+Самён", re.I),
    "rep_kdj_spaced": re.compile(r"Представител\w*\s+Ким\s+Докч"),
    "perevozhd": re.compile(r"\bПерерождённ\w*\b"),
    "vitok": re.compile(r"\bвит(?:ок|ка|ку|ком|ке|ки|ков|кам|ками|ках)\b", re.I),
}

EN_ALLOWLIST: frozenset[str] = frozenset(
    {
        "Deus", "Machina", "Steam", "Patreon", "Amazon", "Blue", "Marble", "System",
        "True", "False", "Level", "Skill", "Over", "Game", "Stop", "Start", "Error",
        "Loading", "Play", "Pause", "Next", "Prev", "Back", "Open", "Close", "Save",
        "Load", "Menu", "Exit", "Help", "Info", "Note", "Link", "http", "https",
        "html", "webp", "jpeg", "Cover", "Part", "Blackbox", "Yuzuru", "title",
        "list", "Backspace", "Munpia", "Naver", "Series", "Textia", "QWERTY",
        "barampoong", "JudgeHeewon", "Best", "Novel", "SVRP", "SCHOOL", "Parallel",
        "Puede", "prestarme", "dinero", "MBTI", "Prima",
    }
)

CODE_LATIN_RE = re.compile(
    r"^(?:tls|rlaehrwk|orv|nep|dps|npc|bgm|sns|vip|ceo|mvp|pvp|pve|rpg|mmorpg|ai|vr|ar|hp|mp|sp|xp|exp|lv|lvl|id|ip|ok|vs|pm|am|kg|km|cm|mm|mg|ml|gb|mb|kb|hz|mhz|ghz)\d*$",
    re.I,
)
LATIN_WORD_RE = re.compile(r"\b[A-Za-z]{4,}\b")
JAMMED_DASH_RE = re.compile(r"[А-Яа-яЁёA-Za-z0-9]—(?![\s\n]|$)|(?<=[\s])—[А-Яа-яЁёA-Za-z0-9]")
VOCAL_DASH_RE = re.compile(r"(?:[А-Яа-яЁё]-[а-яё](?:-[а-яё]){2,}|([а-яё])\1{2,})—", re.I)
BRACKET_SPACE_RE = re.compile(r"\s+[」»]|「\s+|«\s+")
KOREAN_SFX_RE = re.compile(r"\b(?:ц-ц-ц|цу-цу|тц-тц-тц|тз-з-з|Ку-гу-гу|Ква-ква-ква|Ку-ква-ква)\b", re.I)
COLLECTIVE_NUM_RE = re.compile(r"\b(?:трое|двое|четверо|пятеро|двоих|троих)\s+(?:Созвезди|существ)", re.I)
DANGLING_TAG_RE = re.compile(r"^(?:Спросил|Ответил|Сказал|Пробормотал|Воскликнул|Прошептал)[аи]?\s+")
EMOJI_SQUARE_RE = re.compile(r"[◾⬛⬜]")
CONST_WORD_RE = re.compile(r"\bConstellations?\b")
RU_STAR_RE = re.compile(r"\bзвёзд\w*\b", re.I)
NESTED_GERMAN_RE = re.compile(r"«[^»]*„[^“]*“[^«]*»")
DOT_GUILLEMET_RE = re.compile(r"(?<!\.)\.»")
DUP_TAG_RE = re.compile(r"(<[@!&#?]>)\1")
SENT_SPLIT_RE = re.compile(r"[.!?…]+(?:\s+|$)")


def block_label(ch: int) -> str:
    for name, a, b in BLOCKS:
        if a <= ch <= b:
            return name
    return f"{ch}"


def count_sentences(text: str) -> int:
    try:
        from razdel import sentenize  # type: ignore

        return len(list(sentenize(text)))
    except ImportError:
        return max(1, len([s for s in SENT_SPLIT_RE.split(text.strip()) if s.strip()]))


def scan_corpus(start: int, end: int) -> dict[str, Any]:
    parser = OrvMarkupParser()
    glossary = GlossaryLoader.load(PROJECT_ROOT / "glossary" / "orv_glossary.toml")
    gchecker = GlossaryChecker()

    en_dir = PROJECT_ROOT.parent / "reference-orv-reader" / "chapters" / "cont"
    ru_dir = PROJECT_ROOT / "data" / "chapters" / "cont"
    sum_dir = PROJECT_ROOT / "data" / "summaries" / "cont"

    findings: dict[str, list[dict[str, Any]]] = defaultdict(list)
    calques_by_block: dict[str, Counter[str]] = defaultdict(Counter)
    block_stats: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for ch in range(start, end + 1):
        ru_path = ru_dir / f"{ch}.txt"
        en_path = en_dir / f"{ch}.txt"
        sum_path = sum_dir / f"{ch}.txt"
        if not ru_path.is_file() or not en_path.is_file():
            continue

        blk = block_label(ch)
        en_txt = en_path.read_text(encoding="utf-8")
        ru_txt = ru_path.read_text(encoding="utf-8")
        en_doc = parser.parse(ch, en_txt)
        ru_doc = parser.parse(ch, ru_txt)

        ratio = len(ru_txt) / max(1, len(en_txt))
        aligned = align_blocks_allowing_dropped_notices(en_doc.blocks, ru_doc.blocks)
        align_fail = aligned is None
        comp_blocks = 0
        if aligned is not None:
            for _, eb, ridx, rb in aligned:
                et, rt = eb.plain_text().strip(), rb.plain_text().strip()
                if len(et) > 120 and (len(rt) / len(et)) < 0.55:
                    comp_blocks += 1
                    findings["compressed_blocks"].append(
                        {"block": blk, "chapter": ch, "line": ridx, "text": f"{len(rt)}/{len(et)}"}
                    )
                if CONST_WORD_RE.search(et) and RU_STAR_RE.search(rt) and "созвезди" not in rt.lower():
                    findings["constellation_lowercase_stars"].append(
                        {"block": blk, "chapter": ch, "line": ridx, "text": rt[:90]}
                    )
        else:
            findings["alignment_failures"].append(
                {"block": blk, "chapter": ch, "line": 0, "text": f"EN={len(en_doc.blocks)} RU={len(ru_doc.blocks)}"}
            )

        # Glossary check
        g_rep = gchecker.check(en_doc, ru_doc, glossary)
        for gi in g_rep.issues:
            key = "glossary_errors" if gi.severity == "error" else "glossary_warnings"
            findings[key].append(
                {"block": blk, "chapter": ch, "line": gi.block_index, "text": gi.message[:95]}
            )

        # Line-level typography, grammar, lore & calque checks
        for ln, line in enumerate(ru_txt.splitlines(), 1):
            if "..." in line:
                findings["ascii_ellipsis"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if ("„" in line or "‚" in line) and not NESTED_GERMAN_RE.search(line):
                findings["german_quotes_ext"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if JAMMED_DASH_RE.search(line):
                key = "jammed_dash_vocal" if VOCAL_DASH_RE.search(line) else "jammed_dash_real"
                findings[key].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if DOT_GUILLEMET_RE.search(line) and not re.search(r"[!?]\.\.»", line):
                findings["american_dot_guil"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if BRACKET_SPACE_RE.search(line):
                findings["bracket_space"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if EMOJI_SQUARE_RE.search(line):
                findings["emoji_squares"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if line.count("«") != line.count("»"):
                findings["unbalanced_guillemets"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if DUP_TAG_RE.search(line):
                findings["dup_tag"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if KOREAN_SFX_RE.search(line):
                findings["korean_sfx"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if COLLECTIVE_NUM_RE.search(line):
                findings["collective_numeral"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if DANGLING_TAG_RE.search(line):
                findings["dangling_dialogue_tag"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})
            if line.startswith("<?>"):
                findings["leftover_notice"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})

            for lk, pat in LORE_PATTERNS.items():
                if not pat.search(line):
                    continue
                if lk == "perevozhd" and "Остров" in line:
                    continue
                if lk == "rep_kdj_spaced" and line.startswith("<title>"):
                    continue
                findings[f"lore:{lk}"].append({"block": blk, "chapter": ch, "line": ln, "text": line[:90]})

            for ck, pat in CALQUE_PATTERNS.items():
                if pat.search(line):
                    calques_by_block[blk][ck] += 1

            if not line.startswith(("<img>", "<cover>", "<?>")):
                clean = re.sub(r"<[^>]+>", " ", line)
                stray = [
                    w for w in LATIN_WORD_RE.findall(clean)
                    if w not in EN_ALLOWLIST and not CODE_LATIN_RE.match(w)
                ]
                if stray:
                    findings["stray_latin"].append(
                        {"block": blk, "chapter": ch, "line": ln, "text": f"{stray}: {line[:75]}"}
                    )

        # Summary checks
        sum_chars = 0
        sum_paras = 0
        sum_sents = 0
        if sum_path.is_file():
            stxt = sum_path.read_text(encoding="utf-8").strip()
            paras = [p.strip() for p in stxt.split("\n\n") if p.strip()]
            sum_chars = len(stxt)
            sum_paras = len(paras)
            sum_sents = sum(count_sentences(p) for p in paras)
            if sum_paras != 3 or not (1200 <= sum_chars <= 1550):
                findings["summary_out_of_norm"].append(
                    {"block": blk, "chapter": ch, "line": 0, "text": f"paras={sum_paras} chars={sum_chars}"}
                )
            if "..." in stxt:
                findings["sum_ascii_ellipsis"].append({"block": blk, "chapter": ch, "line": 0, "text": ""})
            if ("„" in stxt or "‚" in stxt) and not NESTED_GERMAN_RE.search(stxt):
                findings["sum_german_quotes_ext"].append({"block": blk, "chapter": ch, "line": 0, "text": ""})
            if DOT_GUILLEMET_RE.search(stxt):
                findings["sum_american_dot_guil"].append({"block": blk, "chapter": ch, "line": 0, "text": ""})
            for lk, pat in LORE_PATTERNS.items():
                if not pat.search(stxt):
                    continue
                if lk == "perevozhd" and "Остров" in stxt:
                    continue
                findings[f"sum_lore:{lk}"].append({"block": blk, "chapter": ch, "line": 0, "text": stxt[:90]})

        block_stats[blk].append(
            {
                "chapter": ch,
                "ratio": ratio,
                "align_fail": align_fail,
                "comp_blocks": comp_blocks,
                "sum_chars": sum_chars,
                "sum_sents": sum_sents,
            }
        )

    # Artifacts audit
    g_raw = tomllib.loads((PROJECT_ROOT / "glossary" / "orv_glossary.toml").read_text(encoding="utf-8"))
    g_entries = sum(len(v) for v in g_raw.values() if isinstance(v, list))
    g_lint = lint_glossary(glossary)

    traps_raw = tomllib.loads((PROJECT_ROOT / "glossary" / "mtl_traps.toml").read_text(encoding="utf-8"))
    traps = traps_raw.get("traps", [])
    seen_ids: set[str] = set()
    dup_trap_ids: list[str] = []
    bad_trap_regex: list[str] = []
    for t in traps:
        tid = t.get("id", "")
        if tid in seen_ids:
            dup_trap_ids.append(tid)
        seen_ids.add(tid)
        for field in ("en_pattern", "ru_forbidden_pattern"):
            pat = t.get(field, "")
            if pat:
                try:
                    re.compile(pat, re.I)
                except re.error as exc:
                    bad_trap_regex.append(f"{tid}.{field}: {exc}")

    ledger_text = (PROJECT_ROOT / "glossary" / "continuity_ledger.md").read_text(encoding="utf-8")
    readme_lines = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8").splitlines()
    stale_readme = [
        {"line": idx, "text": l.strip()[:120]}
        for idx, l in enumerate(readme_lines, 1)
        if re.search(r"169\s*/\s*516|1\s*136\s+запис|В работе\s*/\s*впереди", l, re.I)
    ]

    summary_blocks = []
    for name, _, _ in BLOCKS:
        rows = block_stats.get(name, [])
        if not rows:
            continue
        min_row = min(rows, key=lambda r: r["ratio"])
        tot_calques = sum(calques_by_block[name].values())
        summary_blocks.append(
            {
                "block": name,
                "chapters": len(rows),
                "avg_ratio": round(sum(r["ratio"] for r in rows) / len(rows), 3),
                "min_ratio": round(min_row["ratio"], 3),
                "min_chapter": min_row["chapter"],
                "below_078": sum(1 for r in rows if r["ratio"] < 0.78),
                "compressed_blocks": sum(r["comp_blocks"] for r in rows),
                "align_failures": sum(1 for r in rows if r["align_fail"]),
                "avg_sum_chars": round(sum(r["sum_chars"] for r in rows) / len(rows)),
                "avg_sum_sents": round(sum(r["sum_sents"] for r in rows) / len(rows), 1),
                "calques_total": tot_calques,
                "calques_per_ch": round(tot_calques / len(rows), 2),
                "calques_breakdown": dict(calques_by_block[name]),
            }
        )

    return {
        "range": [start, end],
        "chapter_count": sum(len(v) for v in block_stats.values()),
        "blocks": summary_blocks,
        "findings": dict(sorted(findings.items())),
        "artifacts": {
            "glossary_entries": g_entries,
            "glossary_lint_errors": len([i for i in g_lint.issues if i.severity == "error"]),
            "glossary_lint_warnings": len([i for i in g_lint.issues if i.severity == "warning"]),
            "mtl_traps_count": len(traps),
            "mtl_traps_dup_ids": dup_trap_ids,
            "mtl_traps_bad_regex": bad_trap_regex,
            "continuity_ledger_chars": len(ledger_text),
            "continuity_ledger_budget": 35000,
            "stale_readme_lines": stale_readme,
        },
    }


def print_report(report: dict[str, Any], *, verbose: bool) -> None:
    s, e = report["range"]
    print(f"=== ORV-RU POLISH AUDIT (cont {s}-{e}, {report['chapter_count']} ch) ===")
    print(
        f"{'Блок':20s} | {'Гл':>3s} | {'Ср RU/EN':>8s} | {'Мин RU/EN':>13s} | "
        f"{'<0.78':>5s} | {'Сжат':>4s} | {'Ср.пер':>10s} | {'Кальки':>10s}"
    )
    print("-" * 92)
    for b in report["blocks"]:
        print(
            f"{b['block']:20s} | {b['chapters']:3d} | {b['avg_ratio']:8.3f} | "
            f"{b['min_ratio']:.3f} ({b['min_chapter']:4d}) | {b['below_078']:5d} | "
            f"{b['compressed_blocks']:4d} | {b['avg_sum_chars']:4d}/{b['avg_sum_sents']:.1f}  | "
            f"{b['calques_total']:3d} ({b['calques_per_ch']:.2f}/гл)"
        )

    print("\n=== НАХОДКИ ===")
    findings: dict[str, list[dict[str, Any]]] = report["findings"]
    if not findings:
        print("  Чисто! Подозрительных мест не найдено.")
    else:
        for key, items in findings.items():
            by_blk = dict(Counter(x["block"].split()[0] for x in items))
            print(f"  {key:32s}: {len(items):4d} | {by_blk}")
            if verbose or len(items) <= 10:
                for it in items:
                    loc = f"L{it['line']}" if it["line"] else "sum"
                    print(f"      ch{it['chapter']} {loc}: {it['text']}")

    art = report["artifacts"]
    pct = art["continuity_ledger_chars"] * 100 / art["continuity_ledger_budget"]
    print("\n=== АРТЕФАКТЫ ПАМЯТИ И ДОКУМЕНТАЦИИ ===")
    print(
        f"  orv_glossary.toml    : {art['glossary_entries']} записей "
        f"(lint err={art['glossary_lint_errors']}, warn={art['glossary_lint_warnings']})"
    )
    print(
        f"  mtl_traps.toml       : {art['mtl_traps_count']} ловушек "
        f"(dup_ids={len(art['mtl_traps_dup_ids'])}, bad_regex={len(art['mtl_traps_bad_regex'])})"
    )
    print(
        f"  continuity_ledger.md : {art['continuity_ledger_chars']} / "
        f"{art['continuity_ledger_budget']} симв. ({pct:.1f}%)"
    )
    if art["stale_readme_lines"]:
        print(f"  README.md (устарело) : {len(art['stale_readme_lines'])} строк(и)")
        for sl in art["stale_readme_lines"]:
            print(f"      L{sl['line']}: {sl['text']}")
    else:
        print("  README.md            : актуальный")


def main() -> int:
    ap = argparse.ArgumentParser(description="Read-only whole-corpus polish scanner for orv-ru.")
    ap.add_argument("--start", type=int, default=553)
    ap.add_argument("--end", type=int, default=1068)
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    report = scan_corpus(args.start, args.end)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"JSON отчёт сохранён: {args.json_out}")
    print_report(report, verbose=args.verbose)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
