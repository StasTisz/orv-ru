#!/usr/bin/env python3
"""Проверка диапазонных манифестов кандидатов иллюстраций перед слиянием в общий манифест.

Использование:
    python3 scripts/check_illustration_candidates.py --range 887-946
    python3 scripts/check_illustration_candidates.py --range 887-946 --urls --json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

ALLOWED_STATUS = {"use", "spoiler", "blocked"}
STATUS_DIR = {"use": "usable", "spoiler": "spoilers", "blocked": "blocked"}
ALLOWED_CLASSIFICATION = {"canonical", "adjacent_canon", "fan"}
REQUIRED_FIELDS = (
    "chapter",
    "after_block_index",
    "status",
    "classification",
    "description",
    "artist",
    "source_url",
    "direct_url",
    "warehouse_path",
)
MAX_DIM = 1600
MAX_BYTES = 300_000
MAX_IMAGES_PER_CHAPTER = 2

try:
    from PIL import Image as PIL_IMAGE
except ImportError:  # pragma: no cover - без Pillow проверки изображений мягко деградируют
    PIL_IMAGE = None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def image_stats(path: Path) -> dict[str, object]:
    stats: dict[str, object] = {"bytes": path.stat().st_size}
    if PIL_IMAGE is None:
        stats["pillow"] = False
        return stats
    with PIL_IMAGE.open(path) as image:
        image.load()
        stats["size"] = list(image.size)
        stats["format"] = image.format
        stats["mode"] = image.mode
        stats["pillow"] = True
    return stats


def dhash(path: Path, size: int = 8) -> str | None:
    if PIL_IMAGE is None:
        return None
    try:
        with PIL_IMAGE.open(path) as image:
            gray = image.convert("L").resize((size + 1, size))
        pixels = gray.tobytes()
        width = size + 1
        bits = []
        for row in range(size):
            offset = row * width
            bits.extend(
                "1" if pixels[offset + col] < pixels[offset + col + 1] else "0"
                for col in range(size)
            )
        return "".join(bits)
    except (OSError, ValueError):
        return None


def hamming(a: str, b: str) -> int:
    return sum(x != y for x, y in zip(a, b, strict=True))


def block_count(chapter: int) -> int | None:
    for candidate in (
        REPO_ROOT / "data" / "work" / f"translated_{chapter}.json",
        REPO_ROOT / "data" / "work" / f"packet_{chapter}.json",
    ):
        if not candidate.exists():
            continue
        payload = json.loads(candidate.read_text(encoding="utf-8"))
        items = payload.get("items") or payload.get("blocks") or []
        if items:
            return len(items)
    return None


def http_ok(url: str) -> str | None:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 orv-ru-validator"})
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            ctype = response.headers.get("Content-Type", "")
            if response.status != 200:
                return f"HTTP {response.status}"
            if "text/html" in ctype and not url.endswith((".jpg", ".jpeg", ".png", ".webp")):
                return None
            if (
                any(url.lower().endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp"))
                and "image" not in ctype
            ):
                return f"Content-Type {ctype}"
            return None
    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code}"
    except Exception as exc:
        return f"unreachable: {type(exc).__name__}"


def load_original_hashes() -> dict[str, list[dict[str, object]]]:
    index = REPO_ROOT / "data" / "work" / "original_images_sha256.json"
    if not index.exists():
        return {}
    return json.loads(index.read_text(encoding="utf-8")).get("by_hash", {})


def collect_manifests(story: str, lo: int, hi: int) -> list[Path]:
    pattern = re.compile(r"^illustration_candidates_(?:gap_|)(\d+)(?:-(\d+))?\.json$")
    found = []
    for path in sorted((REPO_ROOT / "data" / "work").glob("illustration_candidates_*.json")):
        match = pattern.match(path.name)
        if not match:
            continue
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else start
        if start >= lo and end <= hi:
            found.append(path)
    return found


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--range", dest="range_", required=True, help="например 887-946")
    parser.add_argument("--story", default="cont")
    parser.add_argument(
        "--urls", action="store_true", help="проверить доступность source_url/direct_url"
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    lo, hi = (int(x) for x in args.range_.split("-"))
    manifests = collect_manifests(args.story, lo, hi)
    originals = load_original_hashes()

    asset_hashes = {
        sha256_file(path): f"assets:{path.name}"
        for path in (REPO_ROOT / "data" / "assets" / "images").glob("*")
        if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
    }
    warehouse_hashes: dict[str, str] = defaultdict(str)
    for path in (REPO_ROOT / "data" / "image_warehouse" / args.story).rglob("*"):
        if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            warehouse_hashes.setdefault(sha256_file(path), str(path.relative_to(REPO_ROOT)))

    results: list[dict[str, object]] = []
    hash_owners: dict[str, list[str]] = defaultdict(list)
    perceptive: list[tuple[str, str, str, str, int]] = []
    per_chapter: dict[int, list[str]] = defaultdict(list)
    fingerprints: list[tuple[str, Path]] = []

    for manifest_path in manifests:
        errors: list[str] = []
        warnings: list[str] = []
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        if payload.get("schema_version") != 1 or payload.get("story") != args.story:
            errors.append("schema_version/story не соответствуют шаблону")
        rng = payload.get("range") or []
        images = payload.get("images") or []
        if len(rng) != 2 or not (rng[0] >= lo and rng[1] <= hi):
            errors.append(f"range {rng} вне запрошенного {lo}-{hi}")

        for image in images:
            missing = [field for field in REQUIRED_FIELDS if field not in image]
            if missing:
                errors.append(f"#{image.get('chapter')}: нет полей {missing}")
                continue
            chapter = image["chapter"]
            tag = (
                f"ch{chapter}/blk{image['after_block_index']}/{Path(image['warehouse_path']).name}"
            )
            if not rng[0] <= chapter <= rng[1]:
                errors.append(f"{tag}: глава вне своего диапазона")
            if image["status"] not in ALLOWED_STATUS:
                errors.append(f"{tag}: status={image['status']}")
            if image["classification"] not in ALLOWED_CLASSIFICATION:
                errors.append(f"{tag}: classification={image['classification']}")
            if image["classification"] == "fan" and not str(image.get("artist", "")).strip():
                errors.append(f"{tag}: у пользовательского арта нет автора")
            if len(str(image.get("description", "")).strip()) < 20:
                warnings.append(f"{tag}: описание слишком короткое")
            for url_field in ("source_url", "direct_url"):
                if not str(image.get(url_field, "")).startswith(("http://", "https://")):
                    errors.append(f"{tag}: {url_field} не http(s)")

            warehouse = REPO_ROOT / image["warehouse_path"]
            if not warehouse.exists():
                errors.append(f"{tag}: файла нет на складе")
                continue
            expected_dir = STATUS_DIR.get(image["status"])
            if expected_dir and expected_dir not in warehouse.parts:
                errors.append(f"{tag}: файл лежит не в {expected_dir}/")
            stats = image_stats(warehouse)
            if stats.get("pillow") is False:
                warnings.append(f"{tag}: Pillow недоступен, целостность не проверена")
            elif PIL_IMAGE is not None:
                try:
                    with PIL_IMAGE.open(warehouse) as picture:
                        picture.verify()
                except Exception as exc:
                    errors.append(f"{tag}: Pillow verify() упал: {exc}")
            if stats.get("bytes", 0) > MAX_BYTES:
                warnings.append(f"{tag}: {stats['bytes']} байт > {MAX_BYTES}")
            if isinstance(stats.get("size"), list) and max(stats["size"]) > MAX_DIM:
                warnings.append(f"{tag}: {stats['size']} длинная сторона > {MAX_DIM}")

            digest = sha256_file(warehouse)
            if image["status"] == "use":
                per_chapter[chapter].append((tag, manifest_path.name))
                hash_owners[digest].append(f"{manifest_path.name}:{tag}")
                fingerprints.append((tag, warehouse, manifest_path.name))
                if digest in originals:
                    if not str(image.get("reuse_reason", "")).strip():
                        errors.append(
                            f"{tag}: хеш совпадает с оригиналом без reuse_reason ({originals[digest]})"
                        )
                    else:
                        warnings.append(
                            f"{tag}: официальное переиспользование, проверь reuse_reason"
                        )
                if digest in asset_hashes:
                    errors.append(f"{tag}: хеш уже в активных ассетах ({asset_hashes[digest]})")
                other = warehouse_hashes.get(digest)
                if other and (REPO_ROOT / other).resolve() != warehouse.resolve():
                    warnings.append(f"{tag}: такой же файл уже на складе: {other}")

                blocks = block_count(chapter)
                if blocks is None:
                    warnings.append(f"{tag}: нет translate/packet для проверки якоря")
                elif not 0 <= image["after_block_index"] < blocks:
                    errors.append(f"{tag}: якорь {image['after_block_index']} вне 0..{blocks - 1}")

            if args.urls:
                for url_field in ("source_url", "direct_url"):
                    problem = http_ok(str(image[url_field]))
                    if problem:
                        warnings.append(f"{tag}: {url_field} -> {problem}")

        results.append(
            {
                "manifest": manifest_path.name,
                "images": len(images),
                "use": sum(1 for image in images if image.get("status") == "use"),
                "errors": errors,
                "warnings": warnings,
            }
        )

    by_manifest = {result["manifest"]: result for result in results}
    for chapter, entries in per_chapter.items():
        if len(entries) <= MAX_IMAGES_PER_CHAPTER:
            continue
        for manifest_name in {name for _, name in entries}:
            by_manifest[manifest_name]["warnings"].append(
                f"глава {chapter} перегружена артами ({len(entries)})"
            )

    for owners in hash_owners.values():
        if len(owners) > 1:
            for result in results:
                if any(owner.startswith(f"{result['manifest']}:") for owner in owners):
                    result["errors"].append(f"exact-duplicate между манифестами: {owners}")

    if len(fingerprints) > 1:
        hashes = [(tag, owner, dhash(path)) for tag, path, owner in fingerprints]
        hashes = [(tag, owner, value) for tag, owner, value in hashes if value]
        for i in range(len(hashes)):
            for j in range(i + 1, len(hashes)):
                distance = hamming(hashes[i][2], hashes[j][2])
                if distance <= 5:
                    perceptive.append((hashes[i][0], hashes[j][0], "dhash", "", distance))
                    for result in results:
                        if result["manifest"] in (hashes[i][1], hashes[j][1]):
                            result["warnings"].append(
                                f"перцептивный дубль {hashes[i][0]} ~ {hashes[j][0]} (расстояние {distance})"
                            )

    covered = sorted(per_chapter)
    missing_chapters = [n for n in range(lo, hi + 1) if n not in covered]
    report = {
        "story": args.story,
        "range": [lo, hi],
        "manifests": [result["manifest"] for result in results],
        "missing_manifests": [
            f"{start}-{start + 2}"
            for start in range(lo, hi, 3)
            if not any(str(start) in result["manifest"] for result in results)
        ],
        "total_use_images": sum(len(tags) for tags in per_chapter.values()),
        "chapters_without_image": missing_chapters,
        "exact_duplicates": {k: v for k, v in hash_owners.items() if len(v) > 1},
        "perceptual_duplicates": perceptive,
        "results": results,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for result in results:
            print(
                f"{result['manifest']}: images={result['images']} use={result['use']} "
                f"errors={len(result['errors'])} warnings={len(result['warnings'])}"
            )
            for line in result["errors"]:
                print(f"   ERROR  {line}")
            for line in result["warnings"]:
                print(f"   WARN   {line}")
        print(
            f"ИТОГО use={report['total_use_images']} глав без арта={len(missing_chapters)} "
            f"манифестов={len(results)}"
        )
        if missing_chapters:
            print("без арта:", missing_chapters)
        if report["missing_manifests"]:
            print("нет манифестов:", report["missing_manifests"])

    return 1 if any(result["errors"] for result in results) else 0


if __name__ == "__main__":
    sys.exit(main())
