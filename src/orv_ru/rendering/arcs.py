"""Validated arc & official episode hierarchy loading for reader navigation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class EpisodeSpec:
    """Official episode (sub-arc) spanning `[start, end]` inclusive."""

    id: str
    title: str
    start: int
    end: int


@dataclass(frozen=True)
class ArcSpec:
    """Macro-arc / volume grouping contiguous official episodes."""

    id: str
    title: str
    subtitle: str
    start: int
    end: int
    episodes: tuple[EpisodeSpec, ...]


class ArcLoader:
    """Loads per-story `arcs/<slug>.json` definitions with range-integrity validation."""

    @classmethod
    def load_for_story(cls, root: Path | None, story_slug: str) -> tuple[ArcSpec, ...]:
        """Return ordered `ArcSpec` tuple for `story_slug`, or `()` if unconfigured."""
        if root is None:
            return ()
        path = root / f"{story_slug}.json" if root.is_dir() else root
        if not path.is_file():
            return ()

        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Arc manifest must be a JSON object: {path}")
        raw_arcs = raw.get("arcs")
        if not isinstance(raw_arcs, list):
            raise ValueError(f"Arc manifest must include list 'arcs': {path}")

        arcs: list[ArcSpec] = []
        seen_chapters: set[int] = set()
        for a_idx, raw_arc in enumerate(raw_arcs):
            arc = cls._parse_arc(raw_arc, idx=a_idx, path=path)
            for ep in arc.episodes:
                for ch_num in range(ep.start, ep.end + 1):
                    if ch_num in seen_chapters:
                        raise ValueError(
                            f"Overlapping chapter {ch_num} in arc manifest {path} (episode '{ep.id}')"
                        )
                    seen_chapters.add(ch_num)
            arcs.append(arc)
        return tuple(arcs)

    @classmethod
    def _parse_arc(cls, entry: Any, *, idx: int, path: Path) -> ArcSpec:
        if not isinstance(entry, dict):
            raise ValueError(f"Arc entry {idx} must be an object in {path}")
        arc_id = str(entry.get("id", "")).strip()
        title = str(entry.get("title", "")).strip()
        subtitle = str(entry.get("subtitle", "")).strip()
        start_raw = entry.get("start")
        end_raw = entry.get("end")
        raw_eps = entry.get("episodes")

        if not arc_id or not title:
            raise ValueError(f"Arc entry {idx} missing non-empty 'id'/'title' in {path}")
        start, end = _parse_range(start_raw, end_raw, label=f"Arc '{arc_id}' in {path}")
        if not isinstance(raw_eps, list) or not raw_eps:
            raise ValueError(f"Arc '{arc_id}' must define non-empty 'episodes' in {path}")

        episodes = tuple(cls._parse_episode(ep, idx=e_i, arc_id=arc_id, path=path) for e_i, ep in enumerate(raw_eps))
        for ep in episodes:
            if ep.start < start or ep.end > end:
                raise ValueError(
                    f"Episode '{ep.id}' ({ep.start}..{ep.end}) falls outside arc '{arc_id}' ({start}..{end})"
                )

        return ArcSpec(
            id=arc_id,
            title=title,
            subtitle=subtitle,
            start=start,
            end=end,
            episodes=episodes,
        )

    @staticmethod
    def _parse_episode(entry: Any, *, idx: int, arc_id: str, path: Path) -> EpisodeSpec:
        if not isinstance(entry, dict):
            raise ValueError(f"Episode {idx} in arc '{arc_id}' must be an object in {path}")
        ep_id = str(entry.get("id", "")).strip()
        title = str(entry.get("title", "")).strip()
        if not ep_id or not title:
            raise ValueError(f"Episode {idx} in arc '{arc_id}' missing 'id'/'title' in {path}")
        start, end = _parse_range(
            entry.get("start"),
            entry.get("end"),
            label=f"Episode '{ep_id}' in arc '{arc_id}'",
        )
        return EpisodeSpec(id=ep_id, title=title, start=start, end=end)


def _parse_range(start: Any, end: Any, *, label: str) -> tuple[int, int]:
    if (
        not isinstance(start, int)
        or isinstance(start, bool)
        or not isinstance(end, int)
        or isinstance(end, bool)
        or not (0 < start <= end)
    ):
        raise ValueError(f"{label} has invalid range {start!r}..{end!r}")
    return start, end


__all__ = ["ArcLoader", "ArcSpec", "EpisodeSpec"]
