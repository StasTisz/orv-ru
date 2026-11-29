"""Asset resolver handling image path lookup and cached extension fallbacks."""

from __future__ import annotations

from pathlib import Path

_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg"})
_MEDIA_TYPES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}


class AssetResolver:
    """Resolves image filenames across ordered local and reference asset directories."""

    def __init__(self, images_dir: Path | tuple[Path, ...] | None) -> None:
        if images_dir is None:
            self._images_dirs: tuple[Path, ...] = ()
        elif isinstance(images_dir, Path):
            self._images_dirs = (images_dir,)
        else:
            self._images_dirs = tuple(images_dir)
        self._stem_index: dict[str, Path] | None = None

    @property
    def images_dir(self) -> Path | None:
        return self._images_dirs[0] if self._images_dirs else None

    def _get_stem_index(self) -> dict[str, Path]:
        if self._stem_index is None:
            index: dict[str, Path] = {}
            for directory in self._images_dirs:
                if not directory.is_dir():
                    continue
                for candidate in sorted(directory.iterdir()):
                    if candidate.is_file() and candidate.suffix.lower() in _IMAGE_EXTENSIONS:
                        index.setdefault(candidate.stem.lower(), candidate)
            self._stem_index = index
        return self._stem_index

    def resolve(self, filename: str) -> Path | None:
        """Resolve `filename` cleanly, preferring local assets over reference fallbacks."""
        if not filename or not self._images_dirs:
            return None

        # Strip directory components to prevent path traversal outside configured roots.
        safe_name = Path(filename).name
        for directory in self._images_dirs:
            direct = directory / safe_name
            if direct.is_file():
                return direct

        return self._get_stem_index().get(Path(safe_name).stem.lower())

    @staticmethod
    def guess_media_type(path: Path) -> str:
        """Return standard MIME media-type for an image file."""
        return _MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
