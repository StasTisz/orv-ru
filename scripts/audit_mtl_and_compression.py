"""Deterministic read-only pre-auditor for KR->EN MTL traps, compression, and summary parity.

Designed for Phase 0+ of the studio polish pipeline for ORV Side Story (`cont 553-1068+`).

Capabilities:
  1. Block alignment via `orv_ru.domain.blocks.align_blocks_allowing_dropped_notices`
     (resilient to dropped `<?>` translator notices; explicitly flags alignment failures).
  2. Chapter-level and block-level RU/EN compression audit (`< 0.78` warning, `< 0.72`
     critical; block-level `< 0.55` for EN blocks > 120 chars).
  3. Broken-telephone / MTL detector:
     - Glossary phantom-entity clustering (Levenshtein + Korean romanization folding).
     - Automated trap checks loaded from `glossary/mtl_traps.toml`.
     - Leftover `<?>` notice blocks, untranslated `<img>` alt captions, `виток` leaks,
       and `Constellation` -> lowercase `звёзд*` downgrades.
     - `GlossaryChecker` chapter errors/warnings and `QualityAuditor` checks.
  4. Studio summary quality & chapter<->summary parity audit (3 paragraphs, 1100-1650 chars,
     watery LLM cliché endings, `виток`, forbidden terms, and chapter-summary contradictions).
  5. Optional JSON, Markdown, and `batch_status.json` baseline outputs in `data/work/`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from orv_ru.app.controllers import WorkspaceController
from orv_ru.domain.blocks import (
    BlockKind,
    ImageBlock,
    NoticeBlock,
    align_blocks_allowing_dropped_notices,
)
from orv_ru.domain.chapter import Chapter
from orv_ru.qa.rules import QualityAuditor
from orv_ru.translation.glossary import Glossary
from orv_ru.translation.glossary_checker import (
    GlossaryChecker,
    _normalize_ru,
    matches_russian_term,
)

# Thresholds aligned with the Phase 0 studio plan
RATIO_WARNING_THRESHOLD = 0.78
RATIO_CRITICAL_THRESHOLD = 0.72
BLOCK_MIN_EN_CHARS = 120
BLOCK_SEVERE_RATIO_THRESHOLD = 0.55

SUMMARY_MIN_CHARS = 1100
SUMMARY_IDEAL_MIN_CHARS = 1200
SUMMARY_IDEAL_MAX_CHARS = 1550
SUMMARY_MAX_CHARS = 1650
SUMMARY_EXPECTED_PARAGRAPHS = 3
SUMMARY_MIN_SENTENCES = 7
SUMMARY_MAX_SENTENCES = 12

_BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_VITOK_RE = re.compile(r"\bвит(?:ок|к[ауеио][а-яё]*)\b", re.IGNORECASE)
_EN_CONSTELLATION_RE = re.compile(r"\bConstellations?\b")
_RU_STAR_NOUN_RE = re.compile(
    r"\bзв[её]зд(?:а|ы|е|у|ой|ою|ам|ами|ах)?\b",
    re.IGNORECASE,
)
_RU_SOZVEZDIE_RE = re.compile(r"\bсозвезд[а-яё]*\b", re.IGNORECASE)
_IMG_PLACEHOLDER_LATIN_RE = re.compile(r"\b(?:Image|Illustration|Photo|Cover)\b", re.IGNORECASE)
_IMG_HAS_LATIN_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_IMG_HAS_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<!\.\.)[.!?…]+(?:\s+|$)")
_KOR_DA_NAME_RE = re.compile(r"\b[A-Z][a-z]{5,}da!")
_EN_ONE_EYED_MAITREYA_RE = re.compile(r"\bOne-?Eyed\s+Maitreya\b", re.IGNORECASE)
_FORBIDDEN_ISSUE_RE = re.compile(
    r"Forbidden translation '([^']+)' used for '([^']+)' \(expected '([^']+)'\)\."
)

# Only structural anchor block kinds invalidate a same-length 1:1 alignment.
# Benign inline prose variations (e.g. `paragraph` <-> `quote`, `constellation` <-> `outer_god`)
# do not represent shifted blocks and must not disable block-level compression/star checks.
_STRUCTURAL_ANCHOR_KINDS = frozenset(
    {
        BlockKind.BLANK_LINE,
        BlockKind.DIVIDER,
        BlockKind.COVER,
        BlockKind.SYSTEM_WINDOW,
        BlockKind.GENERIC_BOX,
        BlockKind.NOTICE,
    }
)

_STRONG_RU_ONLY_TRAPS = frozenset(
    {
        "min_jiwoon_split",
        "immortal_king_no_killing",
        "record_repairer_calque",
        "ilgeomtalhon_cheongada",
        "yongcheondo_murim",
        "tsutsutsu_sparks",
        "mass_production_maker_drift",
        "asuka_ren_spelling",
        "battle_action_mode_drift",
        "white_blue_energy_drift",
        "turtle_dragon_drift",
        "spider_lilies_of_death_drift",
    }
)

_WATERY_CLICHE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "hanging_by_thread",
        re.compile(r"вис(?:ит|ят|ела?)\s+на\s+(?:одной\s+)?(?:тонкой\s+нити|волоске)", re.IGNORECASE),
    ),
    (
        "new_trials_ahead",
        re.compile(r"впереди\s+(?:их|его|её|героя)\s+жд(?:ут|ёт)\s+(?:новые\s+)?испытани", re.IGNORECASE),
    ),
    (
        "fate_of_world_cliche",
        re.compile(r"судьба\s+(?:чужой\s+мировой\s+линии|всего\s+мира|мира)\s+и\s+жизнь", re.IGNORECASE),
    ),
    (
        "blue_calque",
        re.compile(r"проступает\s+заметная\s+синева", re.IGNORECASE),
    ),
    (
        "meta_break_ending",
        re.compile(r"так\s+стартует\s+новый\s+этап|оставляя\s+читател[яей]\s+в\s+напряжении", re.IGNORECASE),
    ),
)

WAVES: tuple[tuple[str, int, int], ...] = (
    ("553–599", 553, 599),
    ("600–659", 600, 659),
    ("660–720", 660, 720),
    ("721–775", 721, 775),
    ("776–850", 776, 850),
    ("851–946", 851, 946),
    ("947–1068", 947, 1068),
)

PHASES: tuple[tuple[str, str, int, int], ...] = (
    ("phase_1", "Фаза 1 (Приоритет №1): 947–1068", 947, 1068),
    ("phase_2", "Фаза 2 (Приоритет №2): 851–946", 851, 946),
    ("phase_3", "Фаза 3 (Приоритет №3): 776–850", 776, 850),
    ("phase_4", "Фаза 4 (Финальная гармонизация): 553–775", 553, 775),
)


@dataclass(frozen=True)
class MtlTrap:
    id: str
    en_pattern: str
    kr_origin: str
    ru_canonical: str
    ru_forbidden_pattern: str
    context_rule: str
    chapters_seen: tuple[int, ...]
    severity: str
    en_re: re.Pattern[str] | None = None
    ru_forbidden_re: re.Pattern[str] | None = None


@dataclass(frozen=True)
class Finding:
    severity: str  # "error" | "warning" | "info"
    code: str
    message: str
    block_index: int | None = None
    snippet: str = ""


@dataclass(frozen=True)
class PhantomCluster:
    source_a: str
    target_a: str
    source_b: str
    target_b: str
    raw_similarity: float
    korean_similarity: float


@dataclass
class ChapterAuditResult:
    chapter: int
    src_chars: int
    dst_chars: int
    ru_en_ratio: float
    aligned_blocks: int
    src_non_img_blocks: int
    dst_non_img_blocks: int
    alignment_ok: bool
    severe_compressed_blocks: int
    vitok_chapter_count: int
    vitok_summary_count: int
    constellation_star_downgrades: int
    leftover_notices: int
    untranslated_img_captions: int
    glossary_errors: int
    glossary_warnings: int
    qa_errors: int
    qa_warnings: int
    mtl_errors: int
    mtl_warnings: int
    summary_present: bool
    summary_chars: int
    summary_paragraphs: int
    summary_sentences: int
    summary_errors: int
    summary_warnings: int
    parity_mismatches: int
    recommended_mode: str  # "retranslate" | "editorial_pass" | "spot_fix" | "clean"
    findings: list[Finding] = field(default_factory=list)


def load_mtl_traps(path: Path) -> tuple[MtlTrap, ...]:
    """Load and compile KR->EN MTL traps from `glossary/mtl_traps.toml`."""
    if not path.is_file():
        return ()
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    traps: list[MtlTrap] = []
    for item in raw.get("traps", ()):
        if not isinstance(item, dict):
            continue
        trap_id = str(item.get("id", "")).strip()
        if not trap_id:
            continue
        en_pat = str(item.get("en_pattern", "")).strip()
        ru_bad_pat = str(item.get("ru_forbidden_pattern", "")).strip()
        traps.append(
            MtlTrap(
                id=trap_id,
                en_pattern=en_pat,
                kr_origin=str(item.get("kr_origin", "")).strip(),
                ru_canonical=str(item.get("ru_canonical", "")).strip(),
                ru_forbidden_pattern=ru_bad_pat,
                context_rule=str(item.get("context_rule", "")).strip(),
                chapters_seen=tuple(int(x) for x in item.get("chapters_seen", ())),
                severity=str(item.get("severity", "warning")).strip().lower(),
                en_re=re.compile(en_pat, re.IGNORECASE) if en_pat else None,
                ru_forbidden_re=re.compile(ru_bad_pat, re.IGNORECASE) if ru_bad_pat else None,
            )
        )
    return tuple(traps)


def _strip_br(text: str) -> str:
    return _BR_TAG_RE.sub(" ", text)


def _sentence_count(text: str) -> int:
    cleaned = _strip_br(text).strip()
    if not cleaned:
        return 0
    return len([p for p in _SENTENCE_SPLIT_RE.split(cleaned) if p.strip()])


def _clean_snippet(text: str, limit: int = 110) -> str:
    compact = " ".join(_strip_br(text).split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _similarity(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    m = max(len(a), len(b))
    if m == 0:
        return 0.0
    return 1.0 - (_levenshtein(a, b) / m)


def _normalize_korean_romanization(text: str) -> str:
    """Fold frequent KR->EN romanization ambiguities (`oo/u`, `eo/u`, `w/oo`, `g/k`, `j/ch`, etc.)."""
    s = text.lower().strip()
    s = re.sub(r"[^a-z0-9]", "", s)
    # Order matters: multi-char vowels/consonants first
    for old, new in (
        ("ch", "j"),
        ("eo", "u"),
        ("oo", "u"),
        ("ou", "u"),
        ("ae", "e"),
        ("oe", "e"),
        ("eu", "u"),
        ("yeo", "yu"),
        ("w", "u"),
        ("k", "g"),
        ("p", "b"),
        ("t", "d"),
        ("r", "l"),
    ):
        s = s.replace(old, new)
    # Collapse doubled characters (e.g. ss -> s, nn -> n)
    s = re.sub(r"(.)\1+", r"\1", s)
    return s


def find_glossary_phantom_clusters(
    glossary: Glossary,
    *,
    raw_threshold: float = 0.78,
    korean_threshold: float = 0.88,
) -> list[PhantomCluster]:
    """Detect suspiciously similar English sources mapped to *different* Russian targets.

    Skips pairs explicitly marked `distinct_from` each other, entries sharing the same
    normalized target, very short words (< 6 chars), and numeric-index variants
    (e.g. `41st round` vs `40th round`).
    """
    candidates: list[tuple[str, str, str, str, set[str]]] = []
    for entry in glossary.entries:
        src_clean = entry.source.strip().strip("[]")
        raw_norm = re.sub(r"[^a-z0-9]", "", src_clean.lower())
        if len(raw_norm) < 6:
            continue
        kr_norm = _normalize_korean_romanization(src_clean)
        tgt_norm = _normalize_ru(entry.target.strip().strip("[]«»"))
        distinct = {d.strip().lower() for d in entry.distinct_from}
        candidates.append((entry.source, entry.target, raw_norm, kr_norm, distinct | {tgt_norm}))

    clusters: list[PhantomCluster] = []
    seen_pairs: set[tuple[str, str]] = set()
    n = len(candidates)
    for i in range(n):
        src_a, tgt_a, raw_a, kr_a, meta_a = candidates[i]
        tgt_a_norm = _normalize_ru(tgt_a.strip().strip("[]«»"))
        # Extract digits to skip numbered series like "1st ..." vs "2nd ..."
        digits_a = re.findall(r"\d+", src_a)
        for j in range(i + 1, n):
            src_b, tgt_b, raw_b, kr_b, meta_b = candidates[j]
            tgt_b_norm = _normalize_ru(tgt_b.strip().strip("[]«»"))
            if tgt_a_norm == tgt_b_norm:
                continue
            if src_b.strip().lower() in meta_a or src_a.strip().lower() in meta_b:
                continue
            digits_b = re.findall(r"\d+", src_b)
            if digits_a != digits_b:
                continue
            # Skip trivial English singular/plural or possessive pairs (e.g. "Star Relic" vs "Star Relics")
            def _strip_plural_poss(s: str) -> str:
                toks = [t.rstrip("s") for t in re.findall(r"[a-z]+", s.lower().replace("'s", "").replace("’s", ""))]
                return "".join(toks)
            if _strip_plural_poss(src_a) == _strip_plural_poss(src_b):
                continue
            # Fast length pre-filter before Levenshtein
            if abs(len(raw_a) - len(raw_b)) > max(3, int(max(len(raw_a), len(raw_b)) * 0.25)):
                continue
            raw_sim = _similarity(raw_a, raw_b)
            kr_sim = _similarity(kr_a, kr_b)
            # Flag if raw Levenshtein is high OR Korean romanization folds nearly identically
            if (raw_sim >= raw_threshold and kr_sim >= 0.80) or (
                kr_sim >= korean_threshold and raw_sim >= 0.72
            ):
                # Skip multi-word English phrases that share a long generic suffix/prefix
                # (e.g. "King of Beauty" vs "King of Purity") unless they are 1-2 short tokens
                toks_a = re.findall(r"[a-z]+", src_a.lower())
                toks_b = re.findall(r"[a-z]+", src_b.lower())
                if len(toks_a) >= 3 and len(toks_b) >= 3 and raw_sim < 0.86 and kr_sim < 0.92:
                    continue
                la, lb = src_a.lower(), src_b.lower()
                pair_key = (la, lb) if la <= lb else (lb, la)
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                clusters.append(
                    PhantomCluster(
                        source_a=src_a,
                        target_a=tgt_a,
                        source_b=src_b,
                        target_b=tgt_b,
                        raw_similarity=round(raw_sim, 3),
                        korean_similarity=round(kr_sim, 3),
                    )
                )

    clusters.sort(key=lambda c: (-c.korean_similarity, -c.raw_similarity, c.source_a))
    return clusters


def _translatable_non_notice_chars(chapter: Chapter) -> int:
    total = len(_strip_br(chapter.title).strip())
    for block in chapter.blocks:
        if block.is_translatable and not isinstance(block, NoticeBlock):
            total += len(_strip_br(block.plain_text()).strip())
    return total


def _chapter_full_text(chapter: Chapter) -> str:
    parts = [chapter.title]
    for block in chapter.blocks:
        if block.is_translatable and not isinstance(block, NoticeBlock):
            parts.append(block.plain_text())
    return "\n".join(parts)


def audit_single_chapter(
    *,
    chapter_num: int,
    source: Chapter,
    translated: Chapter,
    summary_text: str | None,
    glossary: Glossary,
    traps: tuple[MtlTrap, ...],
    glossary_checker: GlossaryChecker,
    quality_auditor: QualityAuditor,
) -> ChapterAuditResult:
    """Run all Phase 0 deterministic checks on one chapter + summary pair."""
    findings: list[Finding] = []

    # 1. Block alignment via domain helper (resilient to dropped `<?>` notices)
    src_non_img = [b for b in source.blocks if not isinstance(b, ImageBlock)]
    dst_non_img = [
        (idx, b) for idx, b in enumerate(translated.blocks) if not isinstance(b, ImageBlock)
    ]
    aligned = align_blocks_allowing_dropped_notices(
        src_non_img, [b for _, b in dst_non_img]
    )
    if aligned is not None and any(
        src_b.kind != dst_b.kind
        and (src_b.kind in _STRUCTURAL_ANCHOR_KINDS or dst_b.kind in _STRUCTURAL_ANCHOR_KINDS)
        for _, src_b, _, dst_b in aligned
    ):
        aligned = None
    alignment_ok = aligned is not None
    if not alignment_ok:
        findings.append(
            Finding(
                severity="error",
                code="BLOCK_ALIGNMENT_FAILED",
                message=(
                    f"Не удалось выровнять блоки EN↔RU: "
                    f"EN={len(src_non_img)}, RU={len(dst_non_img)} (возможен сдвиг абзацев)."
                ),
            )
        )

    # 2. Compression ratio (chapter-level & block-level)
    src_chars = _translatable_non_notice_chars(source)
    dst_chars = _translatable_non_notice_chars(translated)
    ratio = (dst_chars / src_chars) if src_chars > 0 else 1.0

    if ratio < RATIO_CRITICAL_THRESHOLD:
        findings.append(
            Finding(
                severity="error",
                code="CRITICAL_COMPRESSION",
                message=(
                    f"Критическое сжатие главы: RU/EN={ratio:.3f} "
                    f"({dst_chars}/{src_chars} симв., порог < {RATIO_CRITICAL_THRESHOLD})."
                ),
            )
        )
    elif ratio < RATIO_WARNING_THRESHOLD:
        findings.append(
            Finding(
                severity="warning",
                code="LOW_COMPRESSION_RATIO",
                message=(
                    f"Пониженная полнота перевода: RU/EN={ratio:.3f} "
                    f"({dst_chars}/{src_chars} симв., порог < {RATIO_WARNING_THRESHOLD})."
                ),
            )
        )

    severe_compressed_blocks = 0
    constellation_downgrades = 0
    if aligned is not None:
        for _, src_b, dst_pos, dst_b in aligned:
            if not src_b.is_translatable or isinstance(src_b, NoticeBlock):
                continue
            dst_idx = dst_non_img[dst_pos][0]
            en_txt = _strip_br(src_b.plain_text()).strip()
            ru_txt = _strip_br(dst_b.plain_text()).strip()
            if len(en_txt) > BLOCK_MIN_EN_CHARS:
                b_ratio = len(ru_txt) / len(en_txt)
                if b_ratio < BLOCK_SEVERE_RATIO_THRESHOLD:
                    severe_compressed_blocks += 1
                    findings.append(
                        Finding(
                            severity="warning",
                            code="BLOCK_SEVERE_COMPRESSION",
                            block_index=dst_idx,
                            message=(
                                f"Сильное сжатие абзаца (ratio={b_ratio:.2f}, "
                                f"{len(ru_txt)}/{len(en_txt)} симв.)."
                            ),
                            snippet=_clean_snippet(ru_txt),
                        )
                    )
            if (
                _EN_CONSTELLATION_RE.search(en_txt)
                and _RU_STAR_NOUN_RE.search(ru_txt)
                and not _RU_SOZVEZDIE_RE.search(ru_txt)
            ):
                constellation_downgrades += 1
                findings.append(
                    Finding(
                        severity="warning",
                        code="CONSTELLATION_LOWERCASE_STARS",
                        block_index=dst_idx,
                        message="В EN стоит 'Constellation', а в RU — «звёзд*» без «Созвездие».",
                        snippet=_clean_snippet(ru_txt),
                    )
                )

    # 3. Structural leftovers: NoticeBlock (<?>) & untranslated <img> captions
    leftover_notices = 0
    untranslated_imgs = 0
    for idx, block in enumerate(translated.blocks):
        if isinstance(block, NoticeBlock):
            leftover_notices += 1
            findings.append(
                Finding(
                    severity="warning",
                    code="LEFTOVER_NOTICE_BLOCK",
                    block_index=idx,
                    message="Остался невырезанный блок заметки <?>.",
                    snippet=_clean_snippet(block.plain_text()),
                )
            )
        elif isinstance(block, ImageBlock):
            alt = block.alt.strip()
            if alt and (
                _IMG_PLACEHOLDER_LATIN_RE.search(alt)
                or (_IMG_HAS_LATIN_WORD_RE.search(alt) and not _IMG_HAS_CYRILLIC_RE.search(alt))
            ):
                untranslated_imgs += 1
                findings.append(
                    Finding(
                        severity="warning",
                        code="UNTRANSLATED_IMG_CAPTION",
                        block_index=idx,
                        message=f"Непереведённая латинская подпись <img>: '{alt}'.",
                        snippet=f"<img>[{block.filename}][{alt}]",
                    )
                )

    # 4. MTL traps from `glossary/mtl_traps.toml` + `виток` + glued `-da!`
    src_full = _chapter_full_text(source)
    dst_full = _chapter_full_text(translated)

    vitok_chapter_count = len(_VITOK_RE.findall(dst_full))
    if vitok_chapter_count > 0:
        findings.append(
            Finding(
                severity="error",
                code="VITOK_LEAK_CHAPTER",
                message=f"В тексте главы найдено {vitok_chapter_count} вхожд. «виток» (канон: «регрессия»).",
            )
        )

    mtl_errors = 0
    mtl_warnings = 0
    for trap in traps:
        if trap.id in ("regression_vitok_drift", "constellation_lowercase_stars"):
            continue
        if trap.ru_forbidden_re is None:
            continue

        # Special block-scoped guard for Odin (`One-Eyed Father/Matreya`) vs Gung Ye (`One-Eyed Maitreya`)
        if trap.id == "one_eyed_odin_vs_gungye":
            snippet_hit = ""
            hit_count = 0
            if aligned is not None:
                for _, src_b, _, dst_b in aligned:
                    if not src_b.is_translatable or isinstance(src_b, NoticeBlock):
                        continue
                    en_txt = src_b.plain_text()
                    ru_txt = dst_b.plain_text()
                    if (
                        trap.en_re is not None
                        and trap.en_re.search(en_txt)
                        and not _EN_ONE_EYED_MAITREYA_RE.search(en_txt)
                    ):
                        ms = list(trap.ru_forbidden_re.finditer(ru_txt))
                        if ms:
                            hit_count += len(ms)
                            if not snippet_hit:
                                snippet_hit = _clean_snippet(ru_txt)
            elif (
                trap.en_re is not None
                and trap.en_re.search(src_full)
                and not _EN_ONE_EYED_MAITREYA_RE.search(src_full)
            ):
                ms = list(trap.ru_forbidden_re.finditer(dst_full))
                if ms:
                    hit_count = len(ms)
                    first_m = ms[0]
                    snippet_hit = _clean_snippet(
                        dst_full[max(0, first_m.start() - 30) : min(len(dst_full), first_m.end() + 30)]
                    )
            if hit_count > 0:
                sev = "error" if trap.severity == "error" else "warning"
                if sev == "error":
                    mtl_errors += 1
                else:
                    mtl_warnings += 1
                findings.append(
                    Finding(
                        severity=sev,
                        code=f"MTL_TRAP:{trap.id}",
                        message=(
                            f"MTL-ловушка «{trap.id}» ({hit_count}x): {trap.kr_origin} -> "
                            f"канон «{trap.ru_canonical}»."
                        ),
                        snippet=snippet_hit,
                    )
                )
            continue

        ru_matches = list(trap.ru_forbidden_re.finditer(dst_full))
        if not ru_matches:
            continue
        # If an EN pattern is provided, require either EN hit OR strong RU-only trap
        if (
            trap.en_re is not None
            and not trap.en_re.search(src_full)
            and trap.id not in _STRONG_RU_ONLY_TRAPS
        ):
            continue
        sev = "error" if trap.severity == "error" else "warning"
        if sev == "error":
            mtl_errors += 1
        else:
            mtl_warnings += 1
        first_m = ru_matches[0]
        lo = max(0, first_m.start() - 30)
        hi = min(len(dst_full), first_m.end() + 30)
        findings.append(
            Finding(
                severity=sev,
                code=f"MTL_TRAP:{trap.id}",
                message=(
                    f"MTL-ловушка «{trap.id}» ({len(ru_matches)}x): {trap.kr_origin} -> "
                    f"канон «{trap.ru_canonical}»."
                ),
                snippet=_clean_snippet(dst_full[lo:hi]),
            )
        )

    # Glued Korean `-da!` detector in EN (e.g. "Ilgeomtalhon Cheongada!")
    da_hits = sorted(set(_KOR_DA_NAME_RE.findall(src_full)))
    if da_hits:
        mtl_warnings += 1
        findings.append(
            Finding(
                severity="warning",
                code="KOREAN_DA_SUFFIX_EN",
                message=f"В EN обнаружена возможная склейка имени с корейским -da!: {', '.join(da_hits[:3])}.",
            )
        )

    # 5. Existing engine checks: GlossaryChecker & QualityAuditor
    gl_rep = glossary_checker.check(source, translated, glossary)
    glossary_errors = len(gl_rep.errors)
    glossary_warnings = len(gl_rep.warnings)

    qa_rep = quality_auditor.audit_chapter(translated, source)
    qa_errors = len(qa_rep.errors)
    qa_warnings = len(qa_rep.warnings)

    # 6. Studio summary audit & chapter <-> summary parity
    summary_present = summary_text is not None and bool(summary_text.strip())
    summary_chars = 0
    summary_paragraphs = 0
    summary_sentences = 0
    summary_errors = 0
    summary_warnings = 0
    vitok_summary_count = 0
    parity_mismatches = 0

    if not summary_present:
        summary_errors += 1
        findings.append(
            Finding(
                severity="error",
                code="SUMMARY_MISSING",
                message="Отсутствует файл пересказа для главы.",
            )
        )
    else:
        assert summary_text is not None
        cleaned_sum = summary_text.strip()
        summary_chars = len(cleaned_sum)
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", cleaned_sum) if p.strip()]
        summary_paragraphs = len(paragraphs)
        summary_sentences = _sentence_count(cleaned_sum)

        if summary_chars < SUMMARY_MIN_CHARS:
            summary_warnings += 1
            findings.append(
                Finding(
                    severity="warning",
                    code="SUMMARY_TOO_SHORT_STUDIO",
                    message=(
                        f"Пересказ короче студийного коридора ({summary_chars} < {SUMMARY_MIN_CHARS} симв.; "
                        f"цель {SUMMARY_IDEAL_MIN_CHARS}–{SUMMARY_IDEAL_MAX_CHARS})."
                    ),
                )
            )
        elif summary_chars > SUMMARY_MAX_CHARS:
            summary_warnings += 1
            findings.append(
                Finding(
                    severity="warning",
                    code="SUMMARY_TOO_LONG_STUDIO",
                    message=(
                        f"Пересказ длиннее студийного коридора ({summary_chars} > {SUMMARY_MAX_CHARS} симв.)."
                    ),
                )
            )

        if summary_paragraphs != SUMMARY_EXPECTED_PARAGRAPHS:
            summary_warnings += 1
            findings.append(
                Finding(
                    severity="warning",
                    code="SUMMARY_PARAGRAPH_COUNT",
                    message=(
                        f"В пересказе {summary_paragraphs} абз. вместо студийного стандарта "
                        f"({SUMMARY_EXPECTED_PARAGRAPHS} абз.)."
                    ),
                )
            )

        if summary_sentences < SUMMARY_MIN_SENTENCES or summary_sentences > SUMMARY_MAX_SENTENCES:
            summary_warnings += 1
            findings.append(
                Finding(
                    severity="warning",
                    code="SUMMARY_SENTENCE_COUNT",
                    message=(
                        f"В пересказе {summary_sentences} предл. (цель 8–10, коридор "
                        f"{SUMMARY_MIN_SENTENCES}–{SUMMARY_MAX_SENTENCES})."
                    ),
                )
            )

        vitok_summary_count = len(_VITOK_RE.findall(cleaned_sum))
        if vitok_summary_count > 0:
            summary_errors += 1
            findings.append(
                Finding(
                    severity="error",
                    code="SUMMARY_VITOK_LEAK",
                    message=f"В пересказе найдено {vitok_summary_count} вхожд. «виток».",
                )
            )

        for cliche_name, cliche_re in _WATERY_CLICHE_PATTERNS:
            m = cliche_re.search(cleaned_sum)
            if m:
                summary_warnings += 1
                findings.append(
                    Finding(
                        severity="warning",
                        code=f"SUMMARY_WATERY_CLICHE:{cliche_name}",
                        message=f"Водянистое LLM-клише в пересказе: «{m.group(0)}».",
                        snippet=_clean_snippet(cleaned_sum[max(0, m.start() - 25) : m.end() + 25]),
                    )
                )

        # Summary forbidden terms against EN chapter
        sum_forb_issues = glossary_checker.check_text_forbidden(
            src_text=src_full,
            dst_text=cleaned_sum,
            glossary=glossary,
            block_index=None,
        )
        sum_forb_by_target: dict[str, tuple[str, str, str]] = {}
        for iss in sum_forb_issues:
            summary_errors += 1
            findings.append(
                Finding(
                    severity="error",
                    code="SUMMARY_FORBIDDEN_TERM",
                    message=iss.message,
                )
            )
            m_iss = _FORBIDDEN_ISSUE_RE.match(iss.message)
            if m_iss:
                bad_s, src_s, exp_s = m_iss.groups()
                sum_forb_by_target.setdefault(_normalize_ru(exp_s), (bad_s, src_s, exp_s))

        # Also scan summary for strong RU-only MTL traps not caught via EN lookup
        for trap in traps:
            if (
                trap.id not in _STRONG_RU_ONLY_TRAPS
                or trap.id == "tsutsutsu_sparks"
                or trap.ru_forbidden_re is None
            ):
                continue
            if _normalize_ru(trap.ru_canonical) in sum_forb_by_target:
                continue
            m_sum = trap.ru_forbidden_re.search(cleaned_sum)
            if m_sum:
                summary_errors += 1
                findings.append(
                    Finding(
                        severity="error",
                        code=f"SUMMARY_MTL_TRAP:{trap.id}",
                        message=(
                            f"MTL-ловушка в пересказе «{trap.id}»: «{m_sum.group(0)}» -> "
                            f"канон «{trap.ru_canonical}»."
                        ),
                        snippet=_clean_snippet(
                            cleaned_sum[max(0, m_sum.start() - 25) : m_sum.end() + 25]
                        ),
                    )
                )

        # Chapter <-> Summary parity check using block-scoped, distinct_from-aware GlossaryChecker errors
        ch_forb_by_target: dict[str, tuple[str, str, str]] = {}
        for iss in gl_rep.errors:
            if iss.code != "FORBIDDEN_TERM_USED":
                continue
            m_iss = _FORBIDDEN_ISSUE_RE.match(iss.message)
            if m_iss:
                bad_c, src_c, exp_c = m_iss.groups()
                ch_forb_by_target.setdefault(_normalize_ru(exp_c), (bad_c, src_c, exp_c))

        if ch_forb_by_target or sum_forb_by_target:
            accepted_by_target: dict[str, set[str]] = {}
            for entry in glossary.entries:
                t_key = _normalize_ru(entry.target)
                if t_key in ch_forb_by_target or t_key in sum_forb_by_target:
                    bucket = accepted_by_target.setdefault(t_key, set())
                    bucket.add(entry.target)
                    bucket.update(entry.aliases)

            for t_key in sorted(set(ch_forb_by_target) | set(sum_forb_by_target)):
                ch_bad_info = ch_forb_by_target.get(t_key)
                sum_bad_info = sum_forb_by_target.get(t_key)
                if bool(ch_bad_info) == bool(sum_bad_info):
                    continue
                accepted_forms = accepted_by_target.get(t_key, set())
                if ch_bad_info is not None:
                    bad_c, src_c, exp_c = ch_bad_info
                    if any(matches_russian_term(a, cleaned_sum) for a in accepted_forms):
                        parity_mismatches += 1
                        findings.append(
                            Finding(
                                severity="error",
                                code="CHAPTER_SUMMARY_TERM_MISMATCH",
                                message=(
                                    f"Рассинхрон глава↔пересказ для '{src_c}' (канон «{exp_c}»): "
                                    f"глава=ЗАПР:{bad_c}, пересказ=канон."
                                ),
                            )
                        )
                elif sum_bad_info is not None:
                    bad_s, src_s, exp_s = sum_bad_info
                    if any(matches_russian_term(a, dst_full) for a in accepted_forms):
                        parity_mismatches += 1
                        findings.append(
                            Finding(
                                severity="error",
                                code="CHAPTER_SUMMARY_TERM_MISMATCH",
                                message=(
                                    f"Рассинхрон глава↔пересказ для '{src_s}' (канон «{exp_s}»): "
                                    f"глава=канон, пересказ=ЗАПР:{bad_s}."
                                ),
                            )
                        )

    # 7. Decision 3A work-mode classification
    needs_retranslate = (
        ratio < RATIO_WARNING_THRESHOLD
        or (not alignment_ok and (chapter_num >= 776 or ratio < 0.85))
        or severe_compressed_blocks >= 3
        or (glossary_errors >= 2 and ratio < 0.84)
        or (mtl_errors >= 2 and ratio < 0.84)
    )
    has_any_chapter_issue = (
        glossary_errors > 0
        or qa_errors > 0
        or mtl_errors > 0
        or mtl_warnings > 0
        or vitok_chapter_count > 0
        or leftover_notices > 0
        or untranslated_imgs > 0
        or constellation_downgrades > 0
        or severe_compressed_blocks > 0
    )
    if needs_retranslate:
        recommended_mode = "retranslate"
    elif chapter_num >= 776 and (has_any_chapter_issue or summary_errors > 0 or summary_warnings > 0):
        recommended_mode = "editorial_pass"
    elif has_any_chapter_issue or summary_errors > 0 or parity_mismatches > 0:
        recommended_mode = "spot_fix"
    else:
        recommended_mode = "clean"

    return ChapterAuditResult(
        chapter=chapter_num,
        src_chars=src_chars,
        dst_chars=dst_chars,
        ru_en_ratio=round(ratio, 4),
        aligned_blocks=len(aligned) if aligned is not None else 0,
        src_non_img_blocks=len(src_non_img),
        dst_non_img_blocks=len(dst_non_img),
        alignment_ok=alignment_ok,
        severe_compressed_blocks=severe_compressed_blocks,
        vitok_chapter_count=vitok_chapter_count,
        vitok_summary_count=vitok_summary_count,
        constellation_star_downgrades=constellation_downgrades,
        leftover_notices=leftover_notices,
        untranslated_img_captions=untranslated_imgs,
        glossary_errors=glossary_errors,
        glossary_warnings=glossary_warnings,
        qa_errors=qa_errors,
        qa_warnings=qa_warnings,
        mtl_errors=mtl_errors,
        mtl_warnings=mtl_warnings,
        summary_present=summary_present,
        summary_chars=summary_chars,
        summary_paragraphs=summary_paragraphs,
        summary_sentences=summary_sentences,
        summary_errors=summary_errors,
        summary_warnings=summary_warnings,
        parity_mismatches=parity_mismatches,
        recommended_mode=recommended_mode,
        findings=findings,
    )


def _aggregate_range(results: list[ChapterAuditResult], start: int, end: int) -> dict[str, Any]:
    subset = [r for r in results if start <= r.chapter <= end]
    if not subset:
        return {"chapters": 0}
    avg_ratio = sum(r.ru_en_ratio for r in subset) / len(subset)
    min_r = min(subset, key=lambda r: r.ru_en_ratio)
    present_sums = [r for r in subset if r.summary_present]
    avg_sum_chars = (
        sum(r.summary_chars for r in present_sums) / len(present_sums) if present_sums else 0.0
    )
    avg_sum_sents = (
        sum(r.summary_sentences for r in present_sums) / len(present_sums) if present_sums else 0.0
    )
    return {
        "chapters": len(subset),
        "avg_ru_en_ratio": round(avg_ratio, 3),
        "min_ru_en_ratio": {"chapter": min_r.chapter, "ratio": round(min_r.ru_en_ratio, 3)},
        "below_078": sum(1 for r in subset if r.ru_en_ratio < RATIO_WARNING_THRESHOLD),
        "below_072": sum(1 for r in subset if r.ru_en_ratio < RATIO_CRITICAL_THRESHOLD),
        "alignment_failures": sum(1 for r in subset if not r.alignment_ok),
        "severe_compressed_blocks": sum(r.severe_compressed_blocks for r in subset),
        "vitok_chapters": sum(r.vitok_chapter_count for r in subset),
        "vitok_summaries": sum(r.vitok_summary_count for r in subset),
        "constellation_star_downgrades": sum(r.constellation_star_downgrades for r in subset),
        "leftover_notices": sum(r.leftover_notices for r in subset),
        "untranslated_img_captions": sum(r.untranslated_img_captions for r in subset),
        "glossary_errors": sum(r.glossary_errors for r in subset),
        "glossary_warnings": sum(r.glossary_warnings for r in subset),
        "qa_errors": sum(r.qa_errors for r in subset),
        "mtl_errors": sum(r.mtl_errors for r in subset),
        "mtl_warnings": sum(r.mtl_warnings for r in subset),
        "avg_summary_chars": round(avg_sum_chars, 1),
        "avg_summary_sentences": round(avg_sum_sents, 1),
        "summary_errors": sum(r.summary_errors for r in subset),
        "summary_warnings": sum(r.summary_warnings for r in subset),
        "parity_mismatches": sum(r.parity_mismatches for r in subset),
        "recommended_retranslate": sum(1 for r in subset if r.recommended_mode == "retranslate"),
        "recommended_editorial_pass": sum(1 for r in subset if r.recommended_mode == "editorial_pass"),
        "recommended_spot_fix": sum(1 for r in subset if r.recommended_mode == "spot_fix"),
    }


def render_markdown_report(
    *,
    story: str,
    start: int,
    end: int,
    results: list[ChapterAuditResult],
    phantoms: list[PhantomCluster],
    generated_at: str,
) -> str:
    lines: list[str] = [
        f"# Базовый пре-аудит корпуса `{story} {start}–{end}` (Фаза 0)",
        "",
        f"- **Сгенерировано:** `{generated_at}`",
        f"- **Проверено глав:** `{len(results)}`",
        f"- **Критическое сжатие (`RU/EN < {RATIO_CRITICAL_THRESHOLD}`):** `{sum(1 for r in results if r.ru_en_ratio < RATIO_CRITICAL_THRESHOLD)}`",
        f"- **Пониженная полнота (`RU/EN < {RATIO_WARNING_THRESHOLD}`):** `{sum(1 for r in results if r.ru_en_ratio < RATIO_WARNING_THRESHOLD)}`",
        f"- **Сбой выравнивания блоков EN↔RU:** `{sum(1 for r in results if not r.alignment_ok)}`",
        f"- **Рекомендовано к полному перепереводу (3А):** `{sum(1 for r in results if r.recommended_mode == 'retranslate')}`",
        f"- **«Виток» в главах / пересказах:** `{sum(r.vitok_chapter_count for r in results)}` / `{sum(r.vitok_summary_count for r in results)}`",
        f"- **Ошибки / предупреждения глоссария (главы):** `{sum(r.glossary_errors for r in results)}` / `{sum(r.glossary_warnings for r in results)}`",
        f"- **Ошибки / предупреждения MTL-ловушек:** `{sum(r.mtl_errors for r in results)}` / `{sum(r.mtl_warnings for r in results)}`",
        f"- **Рассинхрон глава↔пересказ:** `{sum(r.parity_mismatches for r in results)}`",
        f"- **Кандидаты-фантомы в `orv_glossary.toml`:** `{len(phantoms)}`",
    ]
    wave_rows: list[str] = []
    for label, s, e in WAVES:
        agg = _aggregate_range(results, s, e)
        if agg["chapters"] == 0:
            continue
        wave_rows.append(
            f"| `{label}` | {agg['chapters']} | {agg['avg_ru_en_ratio']:.3f} | "
            f"{agg['below_078']} / {agg['below_072']} | {agg['alignment_failures']} | "
            f"{agg['glossary_errors']} / {agg['glossary_warnings']} | "
            f"{agg['mtl_errors']} / {agg['mtl_warnings']} | "
            f"{agg['vitok_chapters']} / {agg['vitok_summaries']} | "
            f"{agg['constellation_star_downgrades']} | "
            f"{agg['avg_summary_chars']:.0f} / {agg['avg_summary_sentences']:.1f} | "
            f"{agg['parity_mismatches']} | {agg['recommended_retranslate']} |"
        )
    if wave_rows:
        lines.extend([
            "",
            "## Сводка по волнам корпуса",
            "",
            "| Диапазон | Глав | Ср. RU/EN | <0.78 / <0.72 | Сбой блоков | Глосс. err/warn | MTL err/warn | Виток гл/пер | `Const→звёзд` | Ср. пересказ (симв/предл) | Рассинхрон | Переперевод (3А) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            *wave_rows,
        ])

    lines.extend([
        "",
        "## Топ-25 самых сжатых глав (`RU/EN` по возрастанию)",
        "",
        "| Глава | RU/EN | RU / EN симв. | Сжатых блоков (<0.55) | Глосс. err/warn | Режим (3А) |",
        "| ---: | ---: | ---: | ---: | ---: | --- |",
    ])
    for r in sorted(results, key=lambda x: (x.ru_en_ratio, x.chapter))[:25]:
        lines.append(
            f"| `{r.chapter}` | **{r.ru_en_ratio:.3f}** | {r.dst_chars} / {r.src_chars} | "
            f"{r.severe_compressed_blocks} | {r.glossary_errors} / {r.glossary_warnings} | `{r.recommended_mode}` |"
        )

    # Alignment failures
    align_bad = [r for r in results if not r.alignment_ok]
    if align_bad:
        lines.extend(["", "## Главы со сбоем выравнивания блоков EN↔RU", ""])
        for r in align_bad:
            lines.append(
                f"- Глава `{r.chapter}`: EN={r.src_non_img_blocks} блоков, RU={r.dst_non_img_blocks} блоков (RU/EN={r.ru_en_ratio:.3f})"
            )

    # Top finding codes across corpus
    code_counts = Counter(f.code for r in results for f in r.findings)
    lines.extend(["", "## Распределение кодов находок", "", "| Код | Кол-во |", "| --- | ---: |"])
    for code, cnt in code_counts.most_common(35):
        lines.append(f"| `{code}` | {cnt} |")

    # Glossary phantom clusters
    if phantoms:
        lines.extend([
            "",
            "## Подозрительные пары терминов в `orv_glossary.toml` (кандидаты-фантомы)",
            "",
            "| Source A | Target A | Source B | Target B | Raw sim | KR sim |",
            "| --- | --- | --- | --- | ---: | ---: |",
        ])
        for p in phantoms[:40]:
            lines.append(
                f"| `{p.source_a}` | {p.target_a} | `{p.source_b}` | {p.target_b} | "
                f"{p.raw_similarity:.3f} | {p.korean_similarity:.3f} |"
            )

    # Highlight specific MTL / parity / img / notice chapters
    interesting = [
        r
        for r in results
        if r.mtl_errors > 0
        or r.parity_mismatches > 0
        or r.leftover_notices > 0
        or r.untranslated_img_captions > 0
    ]
    if interesting:
        lines.extend(["", "## Точечные MTL-ловушки, `<?>`, `<img>` и рассинхроны глава↔пересказ", ""])
        for r in interesting[:80]:
            tags = [
                f.code
                for f in r.findings
                if f.code.startswith("MTL_TRAP:")
                or f.code in ("CHAPTER_SUMMARY_TERM_MISMATCH", "LEFTOVER_NOTICE_BLOCK", "UNTRANSLATED_IMG_CAPTION")
            ]
            lines.append(f"- **Гл. {r.chapter}** (`{r.recommended_mode}`): {', '.join(sorted(set(tags)))}")

    return "\n".join(lines) + "\n"


def build_batch_status_payload(
    *,
    story: str,
    start: int,
    end: int,
    results: list[ChapterAuditResult],
    generated_at: str,
) -> dict[str, Any]:
    """Build initial `data/work/batch_status.json` tracking baseline metrics by phase and chapter."""
    phases_summary: dict[str, Any] = {}
    for phase_id, title, s, e in PHASES:
        agg = _aggregate_range(results, s, e)
        phases_summary[phase_id] = {
            "title": title,
            "start": s,
            "end": e,
            "status": "pending",
            "baseline": agg,
            "completed_batches": [],
        }

    chapters_map = {
        str(r.chapter): {
            "status": "baseline",
            "recommended_mode": r.recommended_mode,
            "baseline": {
                "ru_en_ratio": r.ru_en_ratio,
                "alignment_ok": r.alignment_ok,
                "severe_compressed_blocks": r.severe_compressed_blocks,
                "glossary_errors": r.glossary_errors,
                "glossary_warnings": r.glossary_warnings,
                "qa_errors": r.qa_errors,
                "mtl_errors": r.mtl_errors,
                "mtl_warnings": r.mtl_warnings,
                "vitok_chapter_count": r.vitok_chapter_count,
                "vitok_summary_count": r.vitok_summary_count,
                "constellation_star_downgrades": r.constellation_star_downgrades,
                "leftover_notices": r.leftover_notices,
                "untranslated_img_captions": r.untranslated_img_captions,
                "summary_chars": r.summary_chars,
                "summary_paragraphs": r.summary_paragraphs,
                "summary_errors": r.summary_errors,
                "summary_warnings": r.summary_warnings,
                "parity_mismatches": r.parity_mismatches,
            },
        }
        for r in results
    }

    return {
        "schema_version": 1,
        "story": story,
        "range": {"start": start, "end": end},
        "generated_at": generated_at,
        "editorial_decisions": {
            "1A": "Оковы Истины / Оковы Эмоций / Оковы Жизни",
            "2A": "Студийная адаптация муримских эпитетов (810) и веб-новельного сленга (667 Цех закатки)",
            "3A": "Полный переперевод сжатых/проблемных глав (RU/EN < 0.78) + редактура остальных 776–1068 + студийные пересказы",
            "4A": "Версионирование glossary/continuity_ledger.md и glossary/mtl_traps.toml",
            "mass_production_maker": "Массовый Производитель",
        },
        "phases": phases_summary,
        "chapters": chapters_map,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Pre-audit chapters and summaries for MTL traps, compression, and parity."
    )
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--story", type=str, default="cont")
    parser.add_argument("--start", type=int, default=553)
    parser.add_argument("--end", type=int, default=1068)
    parser.add_argument(
        "--mtl-traps",
        type=Path,
        default=Path("glossary/mtl_traps.toml"),
        help="Path to mtl_traps.toml.",
    )
    parser.add_argument(
        "--check-glossary-phantoms",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Cluster phonetically close English glossary terms with different RU targets.",
    )
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--markdown-out", type=Path, default=None)
    parser.add_argument("--batch-status-out", type=Path, default=None)
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Return exit code 1 if critical compression, MTL errors, alignment failures, or parity mismatches exist.",
    )
    args = parser.parse_args(argv)

    controller = WorkspaceController.from_config(args.config, story_slug=args.story)
    glossary = controller.load_glossary()
    traps = load_mtl_traps(args.mtl_traps)
    glossary_checker = GlossaryChecker()
    quality_auditor = QualityAuditor()

    source_repo = controller._source_repo
    translated_repo = controller._translated_repo
    source_set = set(source_repo.list_chapter_numbers())
    translated_set = set(translated_repo.list_chapter_numbers())

    summaries_root = controller.config.paths.summaries
    summary_dir = (summaries_root / args.story) if summaries_root is not None else None

    results: list[ChapterAuditResult] = []
    for ch_num in range(args.start, args.end + 1):
        if ch_num not in source_set or ch_num not in translated_set:
            continue
        src_ch = source_repo.load(ch_num)
        dst_ch = translated_repo.load(ch_num)
        sum_text: str | None = None
        if summary_dir is not None:
            sum_path = summary_dir / f"{ch_num}.txt"
            if sum_path.is_file():
                sum_text = sum_path.read_text(encoding="utf-8")
        results.append(
            audit_single_chapter(
                chapter_num=ch_num,
                source=src_ch,
                translated=dst_ch,
                summary_text=sum_text,
                glossary=glossary,
                traps=traps,
                glossary_checker=glossary_checker,
                quality_auditor=quality_auditor,
            )
        )

    phantoms = (
        find_glossary_phantom_clusters(glossary) if args.check_glossary_phantoms else []
    )
    generated_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    payload: dict[str, Any] = {
        "schema_version": 1,
        "story": args.story,
        "start": args.start,
        "end": args.end,
        "generated_at": generated_at,
        "checked_chapters": len(results),
        "summary": _aggregate_range(results, args.start, args.end),
        "waves": {
            label: _aggregate_range(results, s, e)
            for label, s, e in WAVES
            if any(s <= r.chapter <= e for r in results)
        },
        "glossary_phantom_clusters": [asdict(p) for p in phantoms],
        "chapters": [asdict(r) for r in results],
    }

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    md_report = render_markdown_report(
        story=args.story,
        start=args.start,
        end=args.end,
        results=results,
        phantoms=phantoms,
        generated_at=generated_at,
    )
    if args.markdown_out is not None:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(md_report, encoding="utf-8")

    if args.batch_status_out is not None:
        batch_payload = build_batch_status_payload(
            story=args.story,
            start=args.start,
            end=args.end,
            results=results,
            generated_at=generated_at,
        )
        args.batch_status_out.parent.mkdir(parents=True, exist_ok=True)
        args.batch_status_out.write_text(
            json.dumps(batch_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(md_report, end="")

    if args.strict:
        has_critical = any(
            r.ru_en_ratio < RATIO_CRITICAL_THRESHOLD
            or not r.alignment_ok
            or r.mtl_errors > 0
            or r.vitok_chapter_count > 0
            or r.vitok_summary_count > 0
            or r.parity_mismatches > 0
            or r.glossary_errors > 0
            or r.qa_errors > 0
            for r in results
        )
        return 1 if has_critical else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
