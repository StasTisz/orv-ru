import json
from pathlib import Path

from orv_ru.domain.blocks import ParagraphBlock
from orv_ru.domain.chapter import Chapter
from orv_ru.domain.story import StoryMetadata
from orv_ru.rendering import ArcLoader, AssetResolver, HtmlBlockRenderer, StaticSiteBuilder


def test_project_cont_arc_manifest_covers_all_516_chapters_553_to_1068() -> None:
    project_root = Path(__file__).resolve().parents[2]
    arcs = ArcLoader.load_for_story(project_root / "data" / "arcs", "cont")
    assert len(arcs) == 5

    covered: list[int] = []
    for arc in arcs:
        for ep in arc.episodes:
            covered.extend(range(ep.start, ep.end + 1))

    assert covered == list(range(553, 1069))


def test_site_builder_writes_arcs_metadata_and_story_index_attr(tmp_path: Path) -> None:
    arcs_dir = tmp_path / "arcs"
    arcs_dir.mkdir()
    (arcs_dir / "cont.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "arcs": [
                    {
                        "id": "arc_1",
                        "title": "Том I",
                        "subtitle": "Гл. 553–555",
                        "start": 553,
                        "end": 555,
                        "episodes": [
                            {"id": "ep_0", "title": "Пролог", "start": 553, "end": 553},
                            {"id": "ep_1", "title": "Эпизод 1", "start": 554, "end": 555},
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    story = StoryMetadata(
        slug="cont",
        title="Побочная история",
        original_title="ORV Sequel",
        author="Sing Shong",
        language="ru",
        status="Онгоинг",
    )
    chapters = [Chapter(number=553, title="553 Пролог", blocks=(ParagraphBlock("Текст."),))]

    out_dir = tmp_path / "out"
    builder = StaticSiteBuilder(
        web_dir=Path(__file__).resolve().parents[2] / "web",
        block_renderer=HtmlBlockRenderer(),
        asset_resolver=AssetResolver(img_dir),
        arcs_dir=arcs_dir,
    )
    builder.build(story, chapters, out_dir)

    arcs_json = out_dir / "meta" / "cont_arcs.json"
    assert arcs_json.is_file()
    parsed = json.loads(arcs_json.read_text(encoding="utf-8"))
    assert parsed["arcs"][0]["episodes"][1]["end"] == 555

    index_html = (out_dir / "stories" / "cont" / "index.html").read_text(encoding="utf-8")
    assert 'data-arcs="../../meta/cont_arcs.json"' in index_html
