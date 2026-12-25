"""GRASP Controller coordinating parsing, storage, validation, rendering, and translation."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from orv_ru.app.models import ValidationSummary, WorkspaceStatus, serialize_report
from orv_ru.config import AppConfig, StoryConfigEntry, load_config
from orv_ru.domain.chapter import Chapter
from orv_ru.domain.story import StoryMetadata
from orv_ru.domain.validation import Severity, ValidationIssue, ValidationReport
from orv_ru.parsing import OrvMarkupParser, OrvMarkupSerializer, StructuralValidator
from orv_ru.ports.renderer import BookBuilder, EpubBuildReport, SiteBuilder, SiteBuildReport
from orv_ru.ports.repository import ChapterReader, ChapterRepository
from orv_ru.ports.translator import LLMClient
from orv_ru.qa import (
    AuditSummary,
    AutoFixChange,
    ChapterAuditReport,
    MorphologyAuditor,
    PolishResult,
    QualityAuditor,
    SummaryAuditor,
    SuspectsPolisher,
    TypographyAutoFixer,
    build_suspects_payload,
)
from orv_ru.rendering import (
    AssetResolver,
    EpubBookBuilder,
    HtmlBlockRenderer,
    IllustrationLoader,
    StaticSiteBuilder,
    SummaryLoader,
)
from orv_ru.storage import FileSystemChapterRepository, IllustratedChapterRepository
from orv_ru.translation import (
    ChapterChunker,
    ChapterTranslationPipeline,
    Glossary,
    GlossaryChecker,
    GlossaryLoader,
    PromptBuilder,
    TranslatedPayload,
    apply_payload,
    estimate_packet_tokens,
    extract_packet,
    lint_glossary,
)


class WorkspaceController:
    """Coordinates black-box subsystems strictly through `ports/` Protocols (DIP)."""

    def __init__(
        self,
        config: AppConfig,
        source_repo: ChapterReader,
        translated_repo: ChapterRepository,
        validator: StructuralValidator,
        site_builder: SiteBuilder,
        epub_builder: BookBuilder,
        glossary_checker: GlossaryChecker | None = None,
        quality_auditor: QualityAuditor | None = None,
        morphology_auditor: MorphologyAuditor | None = None,
        auto_fixer: TypographyAutoFixer | None = None,
        summary_auditor: SummaryAuditor | None = None,
        *,
        active_story: StoryMetadata | None = None,
        parser: OrvMarkupParser | None = None,
        serializer: OrvMarkupSerializer | None = None,
    ) -> None:
        self._config = config
        self._source_repo = source_repo
        self._translated_repo = translated_repo
        self._validator = validator
        self._site_builder = site_builder
        self._epub_builder = epub_builder
        self._glossary_checker = glossary_checker or GlossaryChecker()
        self._quality_auditor = quality_auditor or QualityAuditor()
        self._morphology_auditor = morphology_auditor or MorphologyAuditor()
        self._auto_fixer = auto_fixer or TypographyAutoFixer()
        self._summary_auditor = summary_auditor or SummaryAuditor(
            quality_auditor=self._quality_auditor,
            morphology_auditor=self._morphology_auditor,
            glossary_checker=self._glossary_checker,
        )
        self._active_story = active_story or config.story
        self._parser = parser or OrvMarkupParser()
        self._serializer = serializer or OrvMarkupSerializer()

    @classmethod
    def from_config(
        cls,
        config_path: Path,
        *,
        story_slug: str | None = None,
    ) -> WorkspaceController:
        """Composition root wiring concrete adapters from `config.toml`."""
        resolved_cfg = config_path.resolve()
        cfg = load_config(resolved_cfg)
        entry = cfg.resolve_story(story_slug)
        web_dir = resolved_cfg.parent / "web"

        parser = OrvMarkupParser()
        serializer = OrvMarkupSerializer()
        validator = StructuralValidator()

        source_repo = FileSystemChapterRepository(entry.source_chapters, parser, serializer)
        translated_repo = cls._build_translated_repository(cfg, entry, parser, serializer)
        image_dirs = tuple(
            path
            for path in (cfg.paths.assets_images_local, cfg.paths.assets_images)
            if path is not None
        )
        asset_resolver = AssetResolver(image_dirs)
        site_builder = StaticSiteBuilder(
            web_dir=web_dir,
            block_renderer=HtmlBlockRenderer(),
            asset_resolver=asset_resolver,
            words_per_minute=cfg.reader.words_per_minute,
            epub_source_dir=cfg.paths.epub_output,
            branding_dir=cfg.paths.assets_branding,
            summaries_dir=cfg.paths.summaries,
            arcs_dir=cfg.paths.arcs,
            illustrations_dir=cfg.paths.illustrations,
        )
        epub_builder = EpubBookBuilder(asset_resolver=asset_resolver)
        return cls(
            config=cfg,
            source_repo=source_repo,
            translated_repo=translated_repo,
            validator=validator,
            site_builder=site_builder,
            epub_builder=epub_builder,
            glossary_checker=GlossaryChecker(),
            active_story=entry.story,
            parser=parser,
            serializer=serializer,
        )

    @staticmethod
    def _build_translated_repository(
        config: AppConfig,
        entry: StoryConfigEntry,
        parser: OrvMarkupParser,
        serializer: OrvMarkupSerializer,
    ) -> ChapterRepository:
        base = FileSystemChapterRepository(entry.translated_chapters, parser, serializer)
        specs = IllustrationLoader.load_for_story(config.paths.illustrations, entry.story.slug)
        if not specs:
            return base
        return IllustratedChapterRepository(base, specs)

    @property
    def active_story(self) -> StoryMetadata:
        return self._active_story

    def for_story(self, slug: str) -> WorkspaceController:
        """Return a controller view bound to another configured story slug."""
        entry = self._config.resolve_story(slug)
        if entry.story.slug == self._active_story.slug:
            return self
        return WorkspaceController(
            config=self._config,
            source_repo=FileSystemChapterRepository(
                entry.source_chapters, self._parser, self._serializer
            ),
            translated_repo=self._build_translated_repository(
                self._config, entry, self._parser, self._serializer
            ),
            validator=self._validator,
            site_builder=self._site_builder,
            epub_builder=self._epub_builder,
            glossary_checker=self._glossary_checker,
            quality_auditor=self._quality_auditor,
            morphology_auditor=self._morphology_auditor,
            auto_fixer=self._auto_fixer,
            summary_auditor=self._summary_auditor,
            active_story=entry.story,
            parser=self._parser,
            serializer=self._serializer,
        )

    @property
    def config(self) -> AppConfig:
        return self._config

    def validate_glossary(self) -> ValidationReport:
        """Lint `orv_glossary.toml` for duplicate sources and forbidden-term conflicts."""
        return lint_glossary(self.load_glossary())

    def load_glossary(self) -> Glossary:
        """Load the configured TOML glossary (or empty glossary if absent)."""
        return GlossaryLoader.load_optional(self._config.paths.glossary)

    def status(self) -> WorkspaceStatus:
        """Return translation progress and structural health across source/translated dirs."""
        source_nums = self._source_repo.list_chapter_numbers()
        source_set = set(source_nums)
        translated_nums = self._translated_repo.list_chapter_numbers()
        translated_set = set(translated_nums)
        remaining = [n for n in source_nums if n not in translated_set]

        valid_count = 0
        invalid_chapters: list[int] = []
        for num in translated_nums:
            dst = self._translated_repo.load(num)
            if num in source_set:
                src = self._source_repo.load(num)
                report = self._validator.validate_translation(src, dst)
            else:
                report = self._validator.validate_chapter(dst)
            if report.is_valid:
                valid_count += 1
            else:
                invalid_chapters.append(num)

        return WorkspaceStatus(
            story_slug=self._active_story.slug,
            source_count=len(source_nums),
            translated_count=len(translated_nums),
            remaining_count=len(remaining),
            valid_translated_count=valid_count,
            invalid_translated_chapters=tuple(invalid_chapters),
            next_untranslated=tuple(remaining[:5]),
        )

    def validate(
        self,
        chapter_numbers: list[int] | None = None,
        *,
        source_only: bool = False,
    ) -> ValidationSummary:
        """Validate source chapters or source-vs-translated pairs."""
        reports: list[ValidationReport] = []

        if source_only:
            targets = (
                sorted(chapter_numbers)
                if chapter_numbers is not None
                else self._source_repo.list_chapter_numbers()
            )
            for num in targets:
                reports.append(self._validator.validate_chapter(self._source_repo.load(num)))
            mode = "source"
        else:
            translated_nums = self._translated_repo.list_chapter_numbers()
            translated_set = set(translated_nums)
            targets = sorted(chapter_numbers) if chapter_numbers is not None else translated_nums
            source_set = set(self._source_repo.list_chapter_numbers())
            for num in targets:
                if num not in translated_set:
                    reports.append(
                        ValidationReport(
                            chapter_number=num,
                            issues=(
                                ValidationIssue(
                                    code="MISSING_TRANSLATION",
                                    severity=Severity.ERROR,
                                    message=f"Translated chapter {num}.txt does not exist.",
                                ),
                            ),
                        )
                    )
                    continue
                dst = self._translated_repo.load(num)
                if num in source_set:
                    src = self._source_repo.load(num)
                    reports.append(self._validator.validate_translation(src, dst))
                else:
                    reports.append(self._validator.validate_chapter(dst))
            mode = "translation"

        error_count = sum(len(r.errors) for r in reports)
        warning_count = sum(len(r.warnings) for r in reports)
        return ValidationSummary(
            mode=mode,
            checked_chapters=len(reports),
            error_count=error_count,
            warning_count=warning_count,
            is_valid=(error_count == 0),
            reports=tuple(reports),
        )

    def export_packet(self, chapter_number: int) -> dict[str, Any]:
        """Export a protected translation packet + token estimate for one chapter."""
        chapter = self._source_repo.load(chapter_number)
        glossary = self.load_glossary()
        packet = extract_packet(chapter, glossary)
        data = packet.to_dict()
        data["token_estimate"] = estimate_packet_tokens(packet)
        return data

    def import_translation(
        self,
        chapter_number: int,
        payload_data: dict[str, Any],
        *,
        strict_glossary: bool = False,
        auto_fix: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Apply, optionally auto-fix typography, validate, and persist a translated payload."""
        source = self._source_repo.load(chapter_number)
        payload = TranslatedPayload.from_dict(
            payload_data, fallback_chapter_number=chapter_number
        )
        if payload.chapter_number != chapter_number:
            raise ValueError(
                f"Payload chapter_number ({payload.chapter_number}) does not match "
                f"target chapter {chapter_number}."
            )

        translated = apply_payload(source, payload)
        fixes_applied: tuple[AutoFixChange, ...] = ()
        if auto_fix:
            fix_res = self._auto_fixer.fix_chapter(translated, source)
            translated = fix_res.chapter
            fixes_applied = fix_res.changes

        structural_report = self._validator.validate_translation(source, translated)
        glossary_report = self._glossary_checker.check(source, translated, self.load_glossary())
        qa_report = self._quality_auditor.audit_chapter(translated, source)

        accepted = (
            structural_report.is_valid
            and glossary_report.is_valid
            and qa_report.is_valid
            and (not strict_glossary or not glossary_report.warnings)
        )

        saved_path: Path | None = None
        if accepted and not dry_run:
            saved_path = self._translated_repo.save(translated)

        return {
            "chapter_number": chapter_number,
            "accepted": accepted,
            "saved": saved_path is not None,
            "output_path": str(saved_path) if saved_path is not None else None,
            "structural_validation": serialize_report(structural_report),
            "glossary_validation": serialize_report(glossary_report),
            "qa_fixes": [f.to_dict() for f in fixes_applied],
            "qa_audit": serialize_report(qa_report),
        }

    def audit_chapters(
        self,
        chapter_numbers: list[int] | None = None,
        *,
        fix: bool = False,
        use_morphology: bool = True,
        suspects_output: Path | None = None,
    ) -> AuditSummary:
        """Run Level 1 + Level 2 deterministic QA checks (and optional typography auto-fix)."""
        source_set = set(self._source_repo.list_chapter_numbers())
        translated_nums = self._translated_repo.list_chapter_numbers()
        translated_set = set(translated_nums)
        targets = sorted(chapter_numbers) if chapter_numbers is not None else translated_nums

        chapter_reports: list[ChapterAuditReport] = []
        suspect_inputs: list[tuple[Chapter, Chapter | None, ValidationReport]] = []

        for num in targets:
            if num not in translated_set:
                chapter_reports.append(
                    ChapterAuditReport(
                        report=ValidationReport(
                            chapter_number=num,
                            issues=(
                                ValidationIssue(
                                    code="MISSING_TRANSLATION",
                                    severity=Severity.ERROR,
                                    message=f"Translated chapter {num}.txt does not exist.",
                                ),
                            ),
                        )
                    )
                )
                continue

            src = self._source_repo.load(num) if num in source_set else None
            dst = self._translated_repo.load(num)
            fixes: tuple[AutoFixChange, ...] = ()
            if fix:
                fix_res = self._auto_fixer.fix_chapter(dst, src)
                if fix_res.changes:
                    self._translated_repo.save(fix_res.chapter)
                    dst = fix_res.chapter
                    fixes = fix_res.changes

            l1_report = self._quality_auditor.audit_chapter(dst, src)
            combined_issues = list(l1_report.issues)
            if use_morphology:
                l2_report = self._morphology_auditor.audit_chapter(dst)
                combined_issues.extend(l2_report.issues)

            report = ValidationReport(chapter_number=num, issues=tuple(combined_issues))
            chapter_reports.append(ChapterAuditReport(report=report, fixes_applied=fixes))
            if report.issues:
                suspect_inputs.append((dst, src, report))

        if suspects_output is not None:
            suspects_payload = build_suspects_payload(
                story_slug=self._active_story.slug,
                chapter_pairs=suspect_inputs,
            )
            suspects_output.parent.mkdir(parents=True, exist_ok=True)
            suspects_output.write_text(
                json.dumps(suspects_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        error_count = sum(len(rep.report.errors) for rep in chapter_reports)
        warning_count = sum(len(rep.report.warnings) for rep in chapter_reports)
        fixes_count = sum(len(rep.fixes_applied) for rep in chapter_reports)
        return AuditSummary(
            story_slug=self._active_story.slug,
            checked_chapters=len(chapter_reports),
            error_count=error_count,
            warning_count=warning_count,
            fixes_count=fixes_count,
            is_valid=(error_count == 0),
            chapters=tuple(chapter_reports),
        )

    def check_glossary(self, chapter_numbers: list[int] | None = None) -> ValidationSummary:
        """Run deterministic glossary compliance checks across translated chapters."""
        glossary = self.load_glossary()
        source_set = set(self._source_repo.list_chapter_numbers())
        translated_nums = self._translated_repo.list_chapter_numbers()
        translated_set = set(translated_nums)
        targets = sorted(chapter_numbers) if chapter_numbers is not None else translated_nums

        reports: list[ValidationReport] = []
        for num in targets:
            if num not in translated_set:
                reports.append(
                    ValidationReport(
                        chapter_number=num,
                        issues=(
                            ValidationIssue(
                                code="MISSING_TRANSLATION",
                                severity=Severity.ERROR,
                                message=f"Translated chapter {num}.txt does not exist.",
                            ),
                        ),
                    )
                )
                continue
            if num not in source_set:
                continue
            src = self._source_repo.load(num)
            dst = self._translated_repo.load(num)
            reports.append(self._glossary_checker.check(src, dst, glossary))

        error_count = sum(len(r.errors) for r in reports)
        warning_count = sum(len(r.warnings) for r in reports)
        return ValidationSummary(
            mode="glossary",
            checked_chapters=len(reports),
            error_count=error_count,
            warning_count=warning_count,
            is_valid=(error_count == 0),
            reports=tuple(reports),
        )

    def plan_translation(
        self,
        chapter_numbers: list[int] | None = None,
        *,
        next_count: int | None = None,
        force: bool = False,
        max_chars: int = 3500,
    ) -> dict[str, Any]:
        """Compute chunk counts and token budget without calling any LLM."""
        targets, skipped = self._select_translation_targets(
            chapter_numbers=chapter_numbers, next_count=next_count, force=force
        )
        glossary = self.load_glossary()
        chunker = ChapterChunker(max_chars=max_chars)

        plan_items: list[dict[str, Any]] = []
        total_chunks = 0
        total_input_tokens = 0
        total_output_tokens = 0

        for num in targets:
            ch = self._source_repo.load(num)
            packet = extract_packet(ch, glossary)
            chunks = chunker.split(packet)
            estimate = estimate_packet_tokens(packet)
            total_chunks += len(chunks)
            total_input_tokens += estimate["estimated_input_tokens"]
            total_output_tokens += estimate["estimated_output_tokens_ru"]
            plan_items.append(
                {
                    "chapter_number": num,
                    "chunks": len(chunks),
                    "translatable_items": len(packet.items),
                    "matched_glossary_terms": len(packet.matched_glossary),
                    **estimate,
                }
            )

        return {
            "target_chapters": targets,
            "skipped_already_valid": skipped,
            "total_chapters": len(targets),
            "total_chunks": total_chunks,
            "estimated_input_tokens": total_input_tokens,
            "estimated_output_tokens_ru": total_output_tokens,
            "estimated_total_tokens": total_input_tokens + total_output_tokens,
            "chapters": plan_items,
        }

    def translate_chapters(
        self,
        llm_client: LLMClient,
        chapter_numbers: list[int] | None = None,
        *,
        next_count: int | None = None,
        force: bool = False,
        max_chars: int = 3500,
        max_retries: int = 2,
        workers: int = 1,
        suspects_output: Path | None = None,
    ) -> dict[str, Any]:
        """Run resumable LLM translation across selected chapters, saving each valid result."""
        if workers <= 0:
            raise ValueError(f"--workers must be positive, got {workers}")

        targets, skipped = self._select_translation_targets(
            chapter_numbers=chapter_numbers, next_count=next_count, force=force
        )
        glossary = self.load_glossary()
        pipeline = ChapterTranslationPipeline(
            llm_client=llm_client,
            validator=self._validator,
            glossary_checker=self._glossary_checker,
            prompt_builder=PromptBuilder(self._active_story),
            chunker=ChapterChunker(max_chars=max_chars),
            auto_fixer=self._auto_fixer,
            max_retries=max_retries,
        )

        translated_results: list[dict[str, Any]] = []
        failed_results: list[dict[str, Any]] = []

        def _run_one(num: int) -> tuple[int, Any]:
            src = self._source_repo.load(num)
            res = pipeline.translate(src, glossary.entries, rules=glossary.rules)
            out_path = self._translated_repo.save(res.chapter)
            return num, (res, out_path)

        if workers == 1 or len(targets) <= 1:
            for num in targets:
                try:
                    _, (res, out_path) = _run_one(num)
                    translated_results.append(
                        {
                            "chapter_number": num,
                            "chunks_processed": res.chunks_processed,
                            "attempts": res.attempts,
                            "glossary_warnings": len(res.glossary_report.warnings),
                            "output_path": str(out_path),
                        }
                    )
                except Exception as exc:
                    failed_results.append({"chapter_number": num, "error": str(exc)})
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                future_map = {pool.submit(_run_one, num): num for num in targets}
                for fut in as_completed(future_map):
                    num = future_map[fut]
                    try:
                        _, (res, out_path) = fut.result()
                        translated_results.append(
                            {
                                "chapter_number": num,
                                "chunks_processed": res.chunks_processed,
                                "attempts": res.attempts,
                                "glossary_warnings": len(res.glossary_report.warnings),
                                "output_path": str(out_path),
                            }
                        )
                    except Exception as exc:
                        failed_results.append({"chapter_number": num, "error": str(exc)})

            translated_results.sort(key=lambda item: int(item["chapter_number"]))
            failed_results.sort(key=lambda item: int(item["chapter_number"]))

        qa_warnings = 0
        if suspects_output is not None and translated_results:
            done_nums = [int(item["chapter_number"]) for item in translated_results]
            audit_res = self.audit_chapters(
                chapter_numbers=done_nums,
                fix=False,
                use_morphology=True,
                suspects_output=suspects_output,
            )
            qa_warnings = audit_res.warning_count

        return {
            "skipped_already_valid": skipped,
            "translated": translated_results,
            "failed": failed_results,
            "translated_count": len(translated_results),
            "failed_count": len(failed_results),
            "qa_warnings": qa_warnings,
            "suspects_output": str(suspects_output) if suspects_output is not None else None,
        }

    def polish_suspects(
        self,
        llm_client: LLMClient,
        suspects_data: dict[str, Any],
        *,
        batch_size: int = 10,
        dry_run: bool = False,
    ) -> PolishResult:
        """Use a strong LLM client to polish only the flagged blocks in `suspects_data`."""
        polisher = SuspectsPolisher(
            llm_client=llm_client,
            validator=self._validator,
            glossary_checker=self._glossary_checker,
            batch_size=batch_size,
        )
        return polisher.polish_payload(
            suspects_data=suspects_data,
            source_repo=self._source_repo,
            translated_repo=self._translated_repo,
            glossary=self.load_glossary(),
            dry_run=dry_run,
        )

    def build_site(
        self,
        *,
        use_source: bool = False,
        limit: int | None = None,
    ) -> SiteBuildReport:
        """Build the static HTML reader across all configured stories."""
        entries: tuple[StoryConfigEntry, ...] = self._config.stories
        if len(entries) <= 1:
            chapters = self._load_chapters_for_build(use_source=use_source, limit=limit)
            return self._site_builder.build(
                story=self._active_story,
                chapters=chapters,
                output_dir=self._config.paths.site_output,
            )

        if limit is not None and limit <= 0:
            raise ValueError(f"--limit must be positive, got {limit}")

        collection: list[tuple[StoryMetadata, list[Chapter]]] = []
        source_counts: dict[str, int] = {}
        total_chapters = 0
        for entry in entries:
            scoped = self.for_story(entry.story.slug)
            src_nums = scoped._source_repo.list_chapter_numbers()
            source_counts[entry.story.slug] = len(src_nums)
            repo: ChapterReader = scoped._source_repo if use_source else scoped._translated_repo
            numbers = repo.list_chapter_numbers()
            if limit is not None:
                numbers = numbers[:limit]
            loaded = [repo.load(num) for num in numbers]
            total_chapters += len(loaded)
            collection.append((entry.story, loaded))

        if total_chapters == 0:
            label = "source" if use_source else "translated"
            raise FileNotFoundError(f"No {label} chapters available for build.")

        return self._site_builder.build_collection(
            collection,
            self._config.paths.site_output,
            primary_slug=self._active_story.slug,
            source_counts=source_counts,
        )

    def build_epub(
        self,
        *,
        use_source: bool = False,
        limit: int | None = None,
    ) -> EpubBuildReport:
        """Build the EPUB book for the active story from translated (or source) chapters."""
        chapters = self._load_chapters_for_build(use_source=use_source, limit=limit)
        epub_name = f"orv_{self._active_story.slug}_{self._active_story.language}.epub"
        output_file = self._config.paths.epub_output / epub_name
        return self._epub_builder.build(
            story=self._active_story,
            chapters=chapters,
            output_file=output_file,
        )

    def summary_status(self) -> dict[str, Any]:
        """Return chapter recap coverage and missing chapter numbers for the active story."""
        translated = self._translated_repo.list_chapter_numbers()
        summaries = SummaryLoader.load_for_story(
            self._config.paths.summaries, self._active_story.slug
        )
        missing = [n for n in translated if n not in summaries]
        return {
            "story_slug": self._active_story.slug,
            "translated_count": len(translated),
            "summaries_count": sum(1 for n in translated if n in summaries),
            "missing_count": len(missing),
            "next_missing": missing[:10],
        }

    def validate_summaries(
        self,
        chapter_numbers: list[int] | None = None,
        *,
        fix: bool = False,
        use_morphology: bool = True,
        require_complete: bool = False,
    ) -> AuditSummary:
        """Validate chapter recaps for markup/formatting, glossary compliance, and Russian QA."""
        root = self._config.paths.summaries
        if root is None:
            return AuditSummary(
                story_slug=self._active_story.slug,
                checked_chapters=0,
                error_count=0,
                warning_count=0,
                fixes_count=0,
                is_valid=True,
                chapters=(),
            )

        story_dir = root / self._active_story.slug if root.is_dir() else root
        raw_texts: dict[int, str] = {}
        invalid_files = SummaryAuditor.find_invalid_filenames(story_dir)
        if story_dir.is_dir():
            for path in sorted(story_dir.iterdir()):
                if (
                    path.is_file()
                    and not path.name.startswith(".")
                    and path.suffix.lower() == ".txt"
                    and path.stem.isdigit()
                    and int(path.stem) > 0
                ):
                    raw_texts[int(path.stem)] = path.read_text(encoding="utf-8")

        translated_nums = self._translated_repo.list_chapter_numbers()
        translated_set = set(translated_nums)
        source_set = set(self._source_repo.list_chapter_numbers())
        glossary = self.load_glossary()

        if chapter_numbers is not None:
            targets = sorted(chapter_numbers)
        elif require_complete or raw_texts:
            targets = sorted(translated_set | set(raw_texts.keys()))
        else:
            targets = []

        reports: list[ChapterAuditReport] = []
        if invalid_files and chapter_numbers is None:
            reports.append(
                ChapterAuditReport(
                    report=ValidationReport(
                        chapter_number=0,
                        issues=tuple(
                            ValidationIssue(
                                code="INVALID_SUMMARY_FILENAME",
                                severity=Severity.ERROR,
                                message=f"Некорректное имя файла пересказа: '{name}'.",
                            )
                            for name in invalid_files
                        ),
                    )
                )
            )

        for num in targets:
            if num not in raw_texts:
                reports.append(
                    ChapterAuditReport(
                        report=ValidationReport(
                            chapter_number=num,
                            issues=(
                                ValidationIssue(
                                    code="MISSING_SUMMARY",
                                    severity=Severity.ERROR if require_complete else Severity.WARNING,
                                    message=f"Отсутствует пересказ для главы {num}.",
                                ),
                            ),
                        )
                    )
                )
                continue

            text = raw_texts[num]
            fixes: tuple[AutoFixChange, ...] = ()
            if fix and text.strip():
                fixed_text, fixes = self._summary_auditor.fix_summary_text(text)
                if fixes:
                    SummaryLoader.save_summary(root, self._active_story.slug, num, fixed_text)
                    text = fixed_text

            src = self._source_repo.load(num) if num in source_set else None
            dst = self._translated_repo.load(num) if num in translated_set else None
            report = self._summary_auditor.audit_summary(
                num,
                text,
                source=src,
                translated=dst,
                glossary=glossary,
                use_morphology=use_morphology,
            )
            issues = list(report.issues)
            if num not in translated_set:
                issues.append(
                    ValidationIssue(
                        code="ORPHAN_SUMMARY",
                        severity=Severity.WARNING,
                        message=f"Пересказ главы {num} не имеет соответствующего перевода главы.",
                    )
                )
            reports.append(
                ChapterAuditReport(
                    report=ValidationReport(chapter_number=num, issues=tuple(issues)),
                    fixes_applied=fixes,
                )
            )

        error_count = sum(len(rep.report.errors) for rep in reports)
        warning_count = sum(len(rep.report.warnings) for rep in reports)
        fixes_count = sum(len(rep.fixes_applied) for rep in reports)
        return AuditSummary(
            story_slug=self._active_story.slug,
            checked_chapters=len(reports),
            error_count=error_count,
            warning_count=warning_count,
            fixes_count=fixes_count,
            is_valid=(error_count == 0),
            chapters=tuple(reports),
        )

    def set_summary(self, chapter_number: int, text: str) -> dict[str, Any]:
        """Validate target chapter existence and save a recap under `paths.summaries`."""
        if self._config.paths.summaries is None:
            raise ValueError("paths.summaries is not configured in config.toml")
        translated_set = set(self._translated_repo.list_chapter_numbers())
        source_set = set(self._source_repo.list_chapter_numbers())
        if chapter_number not in translated_set and chapter_number not in source_set:
            raise FileNotFoundError(
                f"Chapter {chapter_number} does not exist in source or translated directories for story '{self._active_story.slug}'."
            )
        src = self._source_repo.load(chapter_number) if chapter_number in source_set else None
        dst = self._translated_repo.load(chapter_number) if chapter_number in translated_set else None
        report = self._summary_auditor.audit_summary(
            chapter_number,
            text,
            source=src,
            translated=dst,
            glossary=self.load_glossary(),
            use_morphology=False,
        )
        if not report.is_valid:
            details = "; ".join(f"{iss.code}: {iss.message}" for iss in report.errors)
            raise ValueError(f"Summary validation failed for chapter {chapter_number}: {details}")

        out_path = SummaryLoader.save_summary(
            self._config.paths.summaries,
            self._active_story.slug,
            chapter_number,
            text,
        )
        return {
            "story_slug": self._active_story.slug,
            "chapter_number": chapter_number,
            "output_path": str(out_path),
            "chars": len(text.strip()),
            "warnings": [{"code": w.code, "message": w.message} for w in report.warnings],
        }

    def _select_translation_targets(
        self,
        *,
        chapter_numbers: list[int] | None,
        next_count: int | None,
        force: bool,
    ) -> tuple[list[int], list[int]]:
        source_nums = self._source_repo.list_chapter_numbers()
        source_set = set(source_nums)
        translated_set = set(self._translated_repo.list_chapter_numbers())

        if chapter_numbers is not None:
            missing_src = [n for n in chapter_numbers if n not in source_set]
            if missing_src:
                raise FileNotFoundError(f"Source chapters not found: {missing_src}")
            candidates = sorted(dict.fromkeys(chapter_numbers))
        else:
            candidates = source_nums

        targets: list[int] = []
        skipped: list[int] = []
        for num in candidates:
            if not force and num in translated_set:
                src = self._source_repo.load(num)
                dst = self._translated_repo.load(num)
                if self._validator.validate_translation(src, dst).is_valid:
                    skipped.append(num)
                    continue
            targets.append(num)

        if next_count is not None:
            if next_count <= 0:
                raise ValueError(f"--next must be positive, got {next_count}")
            targets = targets[:next_count]

        return targets, skipped

    def _load_chapters_for_build(
        self,
        *,
        use_source: bool,
        limit: int | None,
    ) -> list[Chapter]:
        repo: ChapterReader = self._source_repo if use_source else self._translated_repo
        numbers = repo.list_chapter_numbers()
        if limit is not None:
            if limit <= 0:
                raise ValueError(f"--limit must be positive, got {limit}")
            numbers = numbers[:limit]
        if not numbers:
            label = "source" if use_source else "translated"
            raise FileNotFoundError(f"No {label} chapters available for build.")
        return [repo.load(num) for num in numbers]
