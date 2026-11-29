"""Black-box #2: Persistent chapter storage adapters."""

from orv_ru.storage.fs_repository import FileSystemChapterRepository
from orv_ru.storage.illustrated_repository import IllustratedChapterRepository

__all__ = ["FileSystemChapterRepository", "IllustratedChapterRepository"]
