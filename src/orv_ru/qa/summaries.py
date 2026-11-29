"""Deterministic validation and typography auto-fix for chapter recaps."""

from __future__ import annotations

import re
from pathlib import Path

from orv_ru.domain.blocks import ParagraphBlock
from orv_ru.domain.chapter import Chapter
from orv_ru.domain.validation import Severity, ValidationIssue, ValidationReport
from orv_ru.qa.autofix import fix_line_typography
from orv_ru.qa.models import AutoFixChange
from orv_ru.qa.morphology import MorphologyAuditor
from orv_ru.qa.rules import QualityAuditor
from orv_ru.translation.glossary import Glossary
from orv_ru.translation.glossary_checker import GlossaryChecker

_MIN_RECOMMENDED_CHARS = 120
_VALID_END_CHARS = (".", "!", "?", "»", "…")
_MARKDOWN_OR_TAG_RE = re.compile(
    r"(?:^#{1,6}\s|^\s*[-*]\s+|\*\*[^*\n]+\*\*|__[^_\n]+__|"
    r"<(?:title|!|@|#|\&|\?|list|cover\b[^>\n]*|img\b[^>\n]*|br\s*/?|/?(?:p|div|span|details|summary|h[1-6]|a)\b[^>\n]*)>)",
    re.MULTILINE | re.IGNORECASE,
)
_ASCII_WORD_RE = re.compile(r"\b[A-Za-z]{3,}\b")
_ALLOWED_LATIN = frozenset({"ORV"})


def _chapter_plain_text(chapter: Chapter) -> str:
    parts = [chapter.title]
    parts.extend(block.plain_text() for block in chapter.blocks if block.is_translatable)
    return "\n".join(parts)


class SummaryAuditor:
    """Validates chapter recaps for structure, formatting, glossary compliance, and Russian QA."""

    def __init__(
        self,
        quality_auditor: QualityAuditor | None = None,
        morphology_auditor: MorphologyAuditor | None = None,
        glossary_checker: GlossaryChecker | None = None,
    ) -> None:
        self._quality_auditor = quality_auditor or QualityAuditor()
        self._morphology_auditor = morphology_auditor or MorphologyAuditor()
        self._glossary_checker = glossary_checker or GlossaryChecker()

    @staticmethod
    def find_invalid_filenames(story_dir: Path) -> list[str]:
        """Return unexpected filenames in `<summaries_root>/<story_slug>`."""
        if not story_dir.is_dir():
            return []
        invalid: list[str] = []
        for path in sorted(story_dir.iterdir()):
            if not path.is_file() or path.name.startswith("."):
                continue
            if path.suffix.lower() != ".txt" or not path.stem.isdigit() or int(path.stem) <= 0:
                invalid.append(path.name)
        return invalid

    def fix_summary_text(self, text: str) -> tuple[str, tuple[AutoFixChange, ...]]:
        """Normalize Russian typography across summary paragraphs while preserving breaks."""
        raw_paragraphs = [p.strip() for p in text.strip().splitlines() if p.strip()]
        fixed_paragraphs: list[str] = []
        changes: list[AutoFixChange] = []
        for idx, para in enumerate(raw_paragraphs):
            fixed, rules = fix_line_typography(para, source_line=para)
            fixed_paragraphs.append(fixed)
            if fixed != para:
                changes.append(
                    AutoFixChange(
                        block_index=idx,
                        rule=",".join(rules),
                        before=para,
                        after=fixed,
                    )
                )
        cleaned = "\n\n".join(fixed_paragraphs)
        return cleaned, tuple(changes)

    def audit_summary(
        self,
        chapter_number: int,
        text: str,
        *,
        source: Chapter | None = None,
        translated: Chapter | None = None,
        glossary: Glossary | None = None,
        use_morphology: bool = True,
    ) -> ValidationReport:
        """Validate a single recap text and return errors + warnings."""
        cleaned = text.strip()
        if not cleaned:
            return ValidationReport(
                chapter_number=chapter_number,
                issues=(
                    ValidationIssue(
                        code="EMPTY_SUMMARY",
                        severity=Severity.ERROR,
                        message="Текст пересказа пуст.",
                    ),
                ),
            )

        issues: list[ValidationIssue] = []

        if _MARKDOWN_OR_TAG_RE.search(cleaned):
            issues.append(
                ValidationIssue(
                    code="SUMMARY_MARKUP_LEAK",
                    severity=Severity.ERROR,
                    message="Обнаружена Markdown- или HTML/ORV-разметка в тексте пересказа.",
                )
            )

        if cleaned[-1] not in _VALID_END_CHARS:
            issues.append(
                ValidationIssue(
                    code="SUMMARY_ABRUPT_END",
                    severity=Severity.ERROR,
                    message="Пересказ обрывается без завершающего знака препинания.",
                )
            )

        if len(cleaned) < _MIN_RECOMMENDED_CHARS:
            issues.append(
                ValidationIssue(
                    code="SUMMARY_TOO_SHORT",
                    severity=Severity.WARNING,
                    message=f"Пересказ слишком короткий ({len(cleaned)} < {_MIN_RECOMMENDED_CHARS} симв.).",
                )
            )

        if source is not None and glossary is not None:
            issues.extend(
                self._glossary_checker.check_text_forbidden(
                    src_text=_chapter_plain_text(source),
                    dst_text=cleaned,
                    glossary=glossary,
                    block_index=None,
                )
            )

        if translated is not None:
            translated_text = _chapter_plain_text(translated)
            leaked_words = sorted(
                {
                    w
                    for w in _ASCII_WORD_RE.findall(cleaned)
                    if w not in _ALLOWED_LATIN and w not in translated_text
                }
            )
            if leaked_words:
                issues.append(
                    ValidationIssue(
                        code="SUMMARY_UNTRANSLATED_LATIN",
                        severity=Severity.WARNING,
                        message=(
                            "Английские слова отсутствуют в переведённой главе: "
                            + ", ".join(leaked_words[:5])
                        ),
                    )
                )

        paragraphs = tuple(ParagraphBlock(p.strip()) for p in cleaned.splitlines() if p.strip())
        synthetic = Chapter(
            number=chapter_number,
            title=f"Пересказ главы {chapter_number}",
            blocks=paragraphs,
        )
        issues.extend(self._quality_auditor.audit_chapter(synthetic, None).issues)
        if use_morphology:
            issues.extend(self._morphology_auditor.audit_chapter(synthetic).issues)

        return ValidationReport(chapter_number=chapter_number, issues=tuple(issues))


__all__ = ["SummaryAuditor"]
