# AGENTS.md — Базовые правила проекта `orv-ru`

> **Проект:** «Точка зрения всеведущего читателя: Побочная история» (`cont` + `side`)  
> **Рабочий режим:** `1 крупная задача = 1 чат`. Не загружай лишний контекст — под каждую типовую задачу используй профильный проектный скил из `.agents/skills/`.

## Текущее состояние и окружение
- **Рабочий репозиторий:** `orv-ru/` (эталонный корпус: `../reference-orv-reader/`, строго read-only).
- **Прогресс перевода:** `cont` переведён, пересказан и проиллюстрирован по **гл. 946** (следующие главы: `947–1068`); `side` переведён **1–5**.
- **Запуск тестов и CLI:**
  - `uv run pytest -q`
  - `PYTHONPATH=src uv run python -m orv_ru.app.cli <command>`

## Жёсткие инварианты
1. **Не редактируй вручную `output/` и не изменяй `../reference-orv-reader/`.**
2. **Не меняй структуру тегов глав вручную:** для перевода текста используй Protected Payload (`export-packet` → `import-translation`), а обложки `<cover>` и встроенные `<img>` в `data/chapters/cont/*.txt` не удаляй и не переименовывай.
3. **Архитектура движка:** модуль `src/orv_ru/domain/` остаётся чистым (без импортов из `parsing/`, `storage/`, `rendering/`, `translation/` и `config.py`). После правок кода запускай `uv run pytest -q`.
4. **Git и чистота репозитория:**
   - Не делай `git commit` / `git push` / деплой без запроса пользователя.
   - Главы (`data/chapters/`), пересказы (`data/summaries/`), манифесты иллюстраций (`data/illustrations/`), ассеты (`data/assets/`) и глоссарий (`glossary/`) **версионируются в Git** (из них CI собирает сайт).
   - Черновики и кэш (`data/work/`, `data/image_warehouse/`, `output/`, `.venv/`, `*.epub`) **в Git не коммитить**.

## Проектные скилы (выбирай по задаче)
- **Перевод новых глав и пересказы (`947+`)** → `.agents/skills/orv-translate/SKILL.md`
- **Поиск, чистка и подписи иллюстраций** → `.agents/skills/orv-illustrations/SKILL.md`
- **Валидация, сборка EPUB/сайта и деплой** → `.agents/skills/orv-build-deploy/SKILL.md`
