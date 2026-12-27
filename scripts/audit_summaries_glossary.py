"""Deep glossary & consistency auditor for chapter summaries (e.g., ORV 461-551).

Layers:
  1. SOURCE_FORBIDDEN (ERROR)          - GlossaryChecker against the English source chapter.
  2. DIRECT_FORBIDDEN (ERROR)          - Direct whole-word scan of ALL glossary `forbidden` forms.
  3. NON_CANONICAL_VARIANT (WARNING)   - Non-canonical glossary aliases & common variant pairs.
  4. MISSING_YO_IN_GLOSSARY_TERM (WARN)- Canonical targets with `ё` written with `е` instead.
  5. SUMMARY_QA (ERROR/WARNING)        - SummaryAuditor checks (excluding ORPHAN_SUMMARY).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from orv_ru.app.controllers import WorkspaceController
from orv_ru.domain.chapter import Chapter
from orv_ru.domain.story import GlossaryEntry
from orv_ru.qa.summaries import SummaryAuditor
from orv_ru.translation.glossary import Glossary
from orv_ru.translation.glossary_checker import (
    GlossaryChecker,
    _normalize_ru,
    _stem_prefix,
)

_TOKEN_RE = re.compile(r"\d+-[а-яё]+|[а-яёa-z0-9]+", re.IGNORECASE)
_ORDINAL_TOKEN_RE = re.compile(r"^(\d+)-[а-яё]+$", re.IGNORECASE)
_IRREGULAR_INFLECTION_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"три", "трех", "трем", "тремя"}),
    frozenset({"тот", "того", "тому", "тем", "том", "та", "той", "ту", "то", "те", "тех", "теми"}),
    frozenset({"очи", "очей", "очам", "очами", "очах"}),
    frozenset(
        {
            "поросенок",
            "поросенка",
            "поросенку",
            "поросенком",
            "поросенке",
            "поросята",
            "поросят",
            "поросятам",
            "поросятами",
            "поросятах",
        }
    ),
)

# Short given-name / accepted short aliases that should NOT trigger NON_CANONICAL_VARIANT
_ALLOWED_SHORT_ALIASES = frozenset(
    _normalize_ru(x)
    for x in (
        "Докча",
        "Джунхёк",
        "Суён",
        "Хивон",
        "Сана",
        "Хёнсон",
        "Джихе",
        "Гильён",
        "Юсон",
        "Сольхва",
        "Пильду",
        "Хаён",
        "Намун",
        "Миа",
        "Мёнго",
        "Сукён",
        "Дживон",
        "Джунгён",
        "Крофт",
        "Киргиос",
        "Райнхайт",
        "Эйлин",
        "Айрис",
        "Юри",
        "Нирвана",
        "Осу",
        "Брэки",
        "Сисвиц",
        "Гилобат",
        "Мелледон",
        "Один",
        "Всеотец",
        "Безымянные",
        "ТЗВЧ",
        "Меч Смерти",
        "Сонгук",
        "Минсоб",
        "Донхун",
        "Ильсан",
        "Мину",
        "Ёнран",
        "Боксун",
        "Сангён",
        "Ёнпхаль",
        "Джинчхоль",
        "Хёнхо",
        "Хангю",
        "Донпха",
        "Дэсон",
        "Юсин",
        "Сунсин",
        "Хакхён",
        "Венни",
        "Дансу",
        "Ыню",
        "Хёну",
        "Ерин",
        "Сэин",
        "Джиюн",
        "Даён",
        "Идзуми",
        "Король Хынму",
        "«Камешек и я»",
        "гончие бездны",
        "Ассоциации Гурманов",
        "Сумка токкэби",
        "Пальто Бесконечного Измерения",
        "Чёрный Огненный Дракон",
        "Король Демонов",
        "Воплощение",
        "Созвездие",
        "Трансцендентный",
        "Интриган",
        "Асмодей",
        "Асмодея",
        "Асмодею",
        "Асмодеем",
        "Демон Иллюзий",
        "Король Демонов Кинотеатра",
        "Рейнхайт",
        "Режиссёр ложного финала",
    )
)

# Common ORV Russian spelling variants not necessarily listed in `aliases`
_EXTRA_VARIANT_PAIRS: tuple[tuple[str, str], ...] = (
    ("Кымхо", "Гымхо"),
    ("Габриэль", "Гавриил"),
    ("Мин Чживон", "Мин Дживон"),
    ("Мин Чжи Вон", "Мин Дживон"),
    ("Ким Нам Ун", "Ким Намун"),
    ("Ли Сунгук", "Ли Сонгук"),
    ("Чхок Чунгён", "Чхок Джунгён"),
    ("Ранвир Хан", "Ранвир Кхан"),
    ("Фэй Ху", "Фэйху"),
    ("Джилобат", "Гилобат"),
    ("Сисвитц", "Сисвиц"),
    ("Меледон", "Мелледон"),
    ("Писец Небес", "Небесный Писарь"),
    ("Небесный Писец", "Небесный Писарь"),
)


@dataclass(frozen=True)
class AuditHit:
    chapter: int
    line: int | None
    severity: str
    code: str
    matched: str
    expected: str
    source: str
    message: str
    snippet: str


def _chapter_plain_text(chapter: Chapter | None) -> str:
    if chapter is None:
        return ""
    parts = [chapter.title]
    parts.extend(b.plain_text() for b in chapter.blocks if b.is_translatable)
    return "\n".join(parts)


def _snippet(line: str, start: int, end: int, radius: int = 38) -> str:
    lo = max(0, start - radius)
    hi = min(len(line), end + radius)
    prefix = "..." if lo > 0 else ""
    suffix = "..." if hi < len(line) else ""
    return f"{prefix}{line[lo:start]}>>>{line[start:end]}<<<{line[end:hi]}{suffix}"


def _build_whole_phrase_re(phrase: str) -> re.Pattern[str]:
    norm = _normalize_ru(phrase.strip())
    escaped = re.escape(norm)
    left = r"(?<![а-яёa-z0-9])" if norm and norm[0].isalnum() else ""
    right = r"(?![а-яёa-z0-9])" if norm and norm[-1].isalnum() else ""
    return re.compile(f"{left}{escaped}{right}", re.IGNORECASE)


def _tok_match(at: str, tt: str) -> bool:
    if at == tt:
        return True
    ma = _ORDINAL_TOKEN_RE.match(at)
    mt = _ORDINAL_TOKEN_RE.match(tt)
    if ma and mt and ma.group(1) == mt.group(1):
        return True
    if any(at in grp and tt in grp for grp in _IRREGULAR_INFLECTION_GROUPS):
        return True
    pa = _stem_prefix(at)
    pt = _stem_prefix(tt)
    if pa == pt:
        return True
    if len(pa) >= 3 and len(pt) >= 3 and (at.startswith(pt) or tt.startswith(pa)):
        return True
    # Handle fleeting vowels / oblique stems like "Путей" vs "Пути", "Аидом" vs "Аид", "Мечом" vs "Меч", "Аду" vs "Ад", "Отца" vs "Отец"
    if (
        len(at) >= 2
        and len(tt) >= 2
        and (at.startswith(tt[: min(3, len(tt))]) or tt.startswith(at[: min(3, len(at))]))
        and abs(len(at) - len(tt)) <= 3
        and len(os_common_prefix(at, tt)) >= min(len(pt), len(pa), 2)
    ):
        return True
    # Fleeting vowel before final consonant (e.g. "отца" vs "отец", "очей" vs "очи")
    if len(at) >= 3 and len(tt) >= 3 and at[:2] == tt[:2] and abs(len(at) - len(tt)) <= 3:
        def _drop_fleeting(w: str) -> str:
            return re.sub(r"[ео](?=[а-я]$)", "", w)
        if _drop_fleeting(pa) == _drop_fleeting(pt) and len(_drop_fleeting(pa)) >= 2:
            return True
    return False


def _is_plain_inflection(alias: str, target: str, *, require_same_length: bool = False) -> bool:
    """Return True if `alias` is just a case/number inflection, bracket wrapper, or short prefix of `target`."""
    a_clean = alias.strip().strip("[]«»")
    t_clean = target.strip().strip("[]«»")
    if _normalize_ru(a_clean) == _normalize_ru(t_clean):
        return True
    a_toks = _TOKEN_RE.findall(_normalize_ru(a_clean))
    t_toks = _TOKEN_RE.findall(_normalize_ru(t_clean))
    if not a_toks or not t_toks:
        return False
    if require_same_length and len(a_toks) != len(t_toks):
        return False
    # Check if alias tokens are a prefix or full inflection of target tokens (e.g. "Великий Мудрец" in "Великий Мудрец, Равный Небу")
    return len(a_toks) <= len(t_toks) and all(
        _tok_match(at, tt) for at, tt in zip(a_toks, t_toks, strict=False)
    )


def os_common_prefix(a: str, b: str) -> str:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return a[:i]


def _build_non_canonical_aliases(glossary: Glossary) -> list[tuple[str, GlossaryEntry, re.Pattern[str]]]:
    """Collect aliases that meaningfully differ from canonical `entry.target`."""
    results: list[tuple[str, GlossaryEntry, re.Pattern[str]]] = []
    seen_alias_norm: set[str] = set()
    all_targets_clean = sorted({e.target.strip().strip("[]«»") for e in glossary.entries if e.target.strip()})
    all_targets_norm = {_normalize_ru(t) for t in all_targets_clean}
    targets_by_tok_count: dict[int, list[str]] = {}
    for t in all_targets_clean:
        cnt = len(_TOKEN_RE.findall(_normalize_ru(t)))
        if cnt:
            targets_by_tok_count.setdefault(cnt, []).append(t)

    for entry in glossary.entries:
        for alias in entry.aliases:
            clean = alias.strip().strip("[]«»")
            norm = _normalize_ru(clean)
            if not norm or len(norm) < 3:
                continue
            if norm in _ALLOWED_SHORT_ALIASES or any(
                _is_plain_inflection(alias, allowed, require_same_length=True)
                for allowed in _ALLOWED_SHORT_ALIASES
            ):
                continue
            if norm in all_targets_norm:
                continue
            if _is_plain_inflection(alias, entry.target):
                continue
            a_toks = _TOKEN_RE.findall(norm)
            # Skip if this alias is an inflection of ANY canonical target in the glossary
            # (e.g. "Святой, Рассекающей Небеса Мечом" listed as alias of "Мечница Пхачхон"
            # is actually an inflected canonical target of "Breaking the Sky Sword Saint").
            if any(
                _is_plain_inflection(alias, other_target, require_same_length=True)
                for other_target in targets_by_tok_count.get(len(a_toks), ())
            ):
                continue
            # Also skip single-word short surname/given-name aliases matching a token of target
            t_toks = _TOKEN_RE.findall(_normalize_ru(entry.target))
            if len(a_toks) == 1 and any(_stem_prefix(a_toks[0]) == _stem_prefix(tt) for tt in t_toks):
                continue
            if norm in seen_alias_norm:
                continue
            seen_alias_norm.add(norm)
            results.append((clean, entry, _build_whole_phrase_re(clean)))
    return results


def _build_yo_checks(glossary: Glossary) -> list[tuple[str, GlossaryEntry, re.Pattern[str]]]:
    """For canonical targets containing `ё`, catch exact `е`-only occurrences."""
    results: list[tuple[str, GlossaryEntry, re.Pattern[str]]] = []
    seen: set[str] = set()
    for entry in glossary.entries:
        tgt = entry.target.strip().strip("[]")
        if "ё" not in tgt.lower():
            continue
        tgt_no_yo = tgt.lower().replace("ё", "е")
        if tgt_no_yo in seen or len(tgt_no_yo) < 4:
            continue
        seen.add(tgt_no_yo)
        # Match case-insensitively WITHOUT folding ё->е, then verify actual substring lacks `ё`
        pat = re.compile(rf"(?<![а-яёa-z0-9]){re.escape(tgt_no_yo)}(?![а-яёa-z0-9])", re.IGNORECASE)
        results.append((tgt, entry, pat))
    return results


def _find_line_hit(lines: list[str], phrase: str) -> tuple[int | None, str]:
    pat = _build_whole_phrase_re(phrase)
    for idx, line in enumerate(lines, 1):
        norm_line = _normalize_ru(line)
        m = pat.search(norm_line)
        if m:
            return idx, _snippet(line, m.start(), m.end())
    # fallback substring
    pnorm = _normalize_ru(phrase)
    for idx, line in enumerate(lines, 1):
        norm_line = _normalize_ru(line)
        pos = norm_line.find(pnorm)
        if pos != -1:
            return idx, _snippet(line, pos, pos + len(pnorm))
    return None, ""


def audit_chapter(
    *,
    chapter_num: int,
    summary_text: str,
    source_chapter: Chapter | None,
    glossary: Glossary,
    checker: GlossaryChecker,
    summary_auditor: SummaryAuditor,
    non_canonical_aliases: list[tuple[str, GlossaryEntry, re.Pattern[str]]],
    yo_checks: list[tuple[str, GlossaryEntry, re.Pattern[str]]],
    forbidden_index: list[tuple[str, GlossaryEntry, re.Pattern[str]]],
    include_variants: bool,
) -> list[AuditHit]:
    hits: list[AuditHit] = []
    lines = summary_text.splitlines()
    src_text = _chapter_plain_text(source_chapter)
    src_lower = src_text.lower()
    src_entries = glossary.find_in_text(src_text) if src_text else ()
    src_sources_lower = {e.source.strip().lower() for e in src_entries}

    # Layer 1: SOURCE_FORBIDDEN via GlossaryChecker
    seen_forbidden: set[tuple[int | None, str]] = set()
    if source_chapter is not None:
        src_issues = checker.check_text_forbidden(
            src_text=src_text,
            dst_text=summary_text,
            glossary=glossary,
            block_index=None,
        )
        for iss in src_issues:
            # Parse "Forbidden translation 'X' used for 'Y' (expected 'Z')."
            m = re.match(
                r"Forbidden translation '([^']+)' used for '([^']+)' \(expected '([^']+)'\)\.",
                iss.message,
            )
            bad, src_name, expected = m.groups() if m else ("", "", "")
            ln, snip = _find_line_hit(lines, bad) if bad else (None, "")
            seen_forbidden.add((ln, _normalize_ru(bad)))
            hits.append(
                AuditHit(
                    chapter=chapter_num,
                    line=ln,
                    severity="error",
                    code="SOURCE_FORBIDDEN",
                    matched=bad,
                    expected=expected,
                    source=src_name,
                    message=iss.message,
                    snippet=snip,
                )
            )

    # Layer 2: DIRECT_FORBIDDEN across ALL glossary forbidden terms (whole-word!)
    for bad, entry, pat in forbidden_index:
        # Respect distinct_from sibling if present in the English source chapter
        if entry.distinct_from and any(
            d.strip().lower() in src_sources_lower for d in entry.distinct_from
        ):
            continue
        # Special guard: One-Eyed Father/Matreya forbidding "Одноглазый Майтрея" when Korean Gung Ye is in source
        if (
            "майтре" in _normalize_ru(bad)
            and "one-eyed maitreya" in src_lower
        ):
            continue
        for idx, line in enumerate(lines, 1):
            norm_line = _normalize_ru(line)
            m = pat.search(norm_line)
            if not m:
                continue
            key = (idx, _normalize_ru(bad))
            if key in seen_forbidden:
                continue
            # Also avoid double-flagging substring of an already reported longer forbidden hit on same line
            if any(
                ln == idx and (_normalize_ru(bad) in prev or prev in _normalize_ru(bad))
                for ln, prev in seen_forbidden
            ):
                continue
            seen_forbidden.add(key)
            hits.append(
                AuditHit(
                    chapter=chapter_num,
                    line=idx,
                    severity="error",
                    code="DIRECT_FORBIDDEN",
                    matched=line[m.start() : m.end()],
                    expected=entry.target,
                    source=entry.source,
                    message=f"Запрещённый вариант «{bad}» для '{entry.source}' (ожидается «{entry.target}»).",
                    snippet=_snippet(line, m.start(), m.end()),
                )
            )

    # Layer 3: NON_CANONICAL_VARIANT
    if include_variants:
        seen_var: set[tuple[int, str]] = set()
        for _alias, entry, pat in non_canonical_aliases:
            for idx, line in enumerate(lines, 1):
                norm_line = _normalize_ru(line)
                m = pat.search(norm_line)
                if not m:
                    continue
                matched_txt = line[m.start() : m.end()]
                key = (idx, _normalize_ru(matched_txt))
                if key in seen_var or any(ln == idx and _normalize_ru(matched_txt) == prev for ln, prev in seen_forbidden):
                    continue
                seen_var.add(key)
                hits.append(
                    AuditHit(
                        chapter=chapter_num,
                        line=idx,
                        severity="warning",
                        code="NON_CANONICAL_VARIANT",
                        matched=matched_txt,
                        expected=entry.target,
                        source=entry.source,
                        message=f"Неканонический вариант «{matched_txt}» для '{entry.source}' (лучше «{entry.target}»).",
                        snippet=_snippet(line, m.start(), m.end()),
                    )
                )

        # Extra known variant pairs
        for bad_var, good_var in _EXTRA_VARIANT_PAIRS:
            pat = _build_whole_phrase_re(bad_var)
            for idx, line in enumerate(lines, 1):
                norm_line = _normalize_ru(line)
                m = pat.search(norm_line)
                if not m:
                    continue
                matched_txt = line[m.start() : m.end()]
                key = (idx, _normalize_ru(matched_txt))
                if key in seen_var or any(ln == idx and _normalize_ru(matched_txt) in prev for ln, prev in seen_forbidden):
                    continue
                seen_var.add(key)
                hits.append(
                    AuditHit(
                        chapter=chapter_num,
                        line=idx,
                        severity="warning",
                        code="NON_CANONICAL_VARIANT",
                        matched=matched_txt,
                        expected=good_var,
                        source="(variant rule)",
                        message=f"Вариант «{matched_txt}» отличается от канонического «{good_var}».",
                        snippet=_snippet(line, m.start(), m.end()),
                    )
                )

    # Layer 4: MISSING_YO_IN_GLOSSARY_TERM
    seen_yo: set[tuple[int, str]] = set()
    for tgt_yo, entry, pat in yo_checks:
        for idx, line in enumerate(lines, 1):
            for m in pat.finditer(line):
                actual = m.group(0)
                if "ё" in actual.lower():
                    continue
                # Skip if already reported as forbidden on same line
                if any(ln == idx and _normalize_ru(actual) in prev for ln, prev in seen_forbidden):
                    continue
                key = (idx, actual.lower())
                if key in seen_yo:
                    continue
                seen_yo.add(key)
                hits.append(
                    AuditHit(
                        chapter=chapter_num,
                        line=idx,
                        severity="warning",
                        code="MISSING_YO_IN_GLOSSARY_TERM",
                        matched=actual,
                        expected=tgt_yo,
                        source=entry.source,
                        message=f"Пропущена буква «ё»: «{actual}» (канон: «{tgt_yo}»).",
                        snippet=_snippet(line, m.start(), m.end()),
                    )
                )

    # Layer 5: SummaryAuditor QA (skip ORPHAN_SUMMARY & FORBIDDEN_TERM_USED dupes)
    rep = summary_auditor.audit_summary(
        chapter_num,
        summary_text,
        source=source_chapter,
        translated=None,
        glossary=glossary,
        use_morphology=True,
    )
    for iss in rep.issues:
        if iss.code in ("ORPHAN_SUMMARY", "FORBIDDEN_TERM_USED"):
            continue
        hits.append(
            AuditHit(
                chapter=chapter_num,
                line=None,
                severity=iss.severity.value,
                code=iss.code,
                matched="",
                expected="",
                source="",
                message=iss.message,
                snippet="",
            )
        )

    return hits


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit chapter summaries against the unified ORV glossary."
    )
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--story", type=str, default="orv")
    parser.add_argument("--start", type=int, default=461)
    parser.add_argument("--end", type=int, default=551)
    parser.add_argument(
        "--include-variants",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Also report non-canonical aliases and common spelling variants.",
    )
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    controller = WorkspaceController.from_config(args.config, story_slug=args.story)
    glossary = controller.load_glossary()
    checker = GlossaryChecker()
    summary_auditor = SummaryAuditor(glossary_checker=checker)

    summaries_root = controller.config.paths.summaries
    assert summaries_root is not None, "No summaries path configured"
    story_dir = summaries_root / args.story
    source_repo = controller._source_repo
    source_set = set(source_repo.list_chapter_numbers())

    # Pre-compile forbidden, non-canonical alias, and ё indexes
    forbidden_index: list[tuple[str, GlossaryEntry, re.Pattern[str]]] = []
    seen_fb_pair: set[tuple[str, str]] = set()
    for entry in glossary.entries:
        for bad in entry.forbidden:
            bn = _normalize_ru(bad.strip())
            if not bn:
                continue
            pair = (entry.target.lower(), bn)
            if pair in seen_fb_pair:
                continue
            seen_fb_pair.add(pair)
            forbidden_index.append((bad.strip(), entry, _build_whole_phrase_re(bad)))

    non_canonical_aliases = _build_non_canonical_aliases(glossary)
    yo_checks = _build_yo_checks(glossary)

    all_hits: list[AuditHit] = []
    checked = 0
    for ch_num in range(args.start, args.end + 1):
        p = story_dir / f"{ch_num}.txt"
        if not p.is_file():
            continue
        checked += 1
        text = p.read_text(encoding="utf-8")
        src = source_repo.load(ch_num) if ch_num in source_set else None
        hits = audit_chapter(
            chapter_num=ch_num,
            summary_text=text,
            source_chapter=src,
            glossary=glossary,
            checker=checker,
            summary_auditor=summary_auditor,
            non_canonical_aliases=non_canonical_aliases,
            yo_checks=yo_checks,
            forbidden_index=forbidden_index,
            include_variants=args.include_variants,
        )
        all_hits.extend(hits)

    err_count = sum(1 for h in all_hits if h.severity == "error")
    warn_count = sum(1 for h in all_hits if h.severity != "error")

    if args.as_json:
        print(
            json.dumps(
                {
                    "story": args.story,
                    "start": args.start,
                    "end": args.end,
                    "checked_chapters": checked,
                    "error_count": err_count,
                    "warning_count": warn_count,
                    "hits": [asdict(h) for h in all_hits],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        by_ch: dict[int, list[AuditHit]] = {}
        for h in all_hits:
            by_ch.setdefault(h.chapter, []).append(h)
        print(
            f"Аудит глоссария пересказов ({args.story} {args.start}–{args.end}): "
            f"проверено глав={checked}, ошибок={err_count}, предупреждений={warn_count}"
        )
        for ch_num in sorted(by_ch):
            print(f"\n--- {args.story}/{ch_num}.txt ---")
            for h in by_ch[ch_num]:
                loc = f":{h.line}" if h.line is not None else ""
                tag = h.severity.upper()
                print(f"  [{tag}] {h.code} ({ch_num}.txt{loc}): {h.message}")
                if h.snippet:
                    print(f"    {h.snippet}")

    return 1 if err_count > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
