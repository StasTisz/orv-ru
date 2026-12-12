document.addEventListener('DOMContentLoaded', () => {
    const app = document.getElementById('story-app');
    if (!app) return;

    const slug = app.dataset.slug;
    const metaUrl = app.dataset.meta;
    const chaptersUrl = app.dataset.chapters;
    const arcsUrl = app.dataset.arcs || '';

    let chapters = [];
    let arcsData = null;
    let ascending = true;
    let groupByArcs = true;

    const state = window.OrvStorage.getReaderState();
    const lastRead = state.last_read && state.last_read[slug];

    function updateReadButton() {
        const readLink = document.getElementById('read-link');
        const readBtn = document.getElementById('read-btn');
        if (!readLink || !readBtn) return;

        if (!chapters.length) {
            readLink.href = '#';
            readLink.addEventListener('click', (e) => e.preventDefault());
            readBtn.disabled = true;
            readBtn.setAttribute('aria-disabled', 'true');
            readBtn.textContent = 'Скоро';
            return;
        }

        readBtn.disabled = false;
        readBtn.removeAttribute('aria-disabled');
        if (lastRead && chapters.some((ch) => Number(ch.number) === Number(lastRead))) {
            readLink.href = `./read/ch_${lastRead}.html`;
            readBtn.textContent = 'Продолжить';
            readBtn.title = `Продолжить с главы ${lastRead}`;
        } else {
            readLink.href = `./read/${chapters[0].href}`;
            readBtn.textContent = 'Читать';
        }
    }

    function escapeHtml(str) {
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
    }

    function renderFlatList(items) {
        const listEl = document.getElementById('chapter-list');
        if (!listEl) return;
        if (!chapters.length) {
            listEl.innerHTML =
                '<div class="chapter_item is-empty"><p>Перевод первых глав ещё готовится — загляните чуть позже.</p></div>';
            return;
        }
        if (!items.length) {
            listEl.innerHTML = '<div class="chapter_item"><p>Глава не найдена</p></div>';
            return;
        }
        listEl.innerHTML = items
            .map(
                (ch) =>
                    `<div class="chapter_item"><a href="./read/${ch.href}"><p>${escapeHtml(ch.title)}</p></a></div>`
            )
            .join('');
    }

    function renderArcHierarchy(query) {
        const listEl = document.getElementById('chapter-list');
        if (!listEl || !arcsData || !Array.isArray(arcsData.arcs)) return;

        const byNum = new Map();
        for (const ch of chapters) {
            byNum.set(Number(ch.number), ch);
        }
        const maxTranslated = chapters.length ? Number(chapters[chapters.length - 1].number) : 0;
        const activeTarget = lastRead ? Number(lastRead) : maxTranslated;

        let arcs = arcsData.arcs.slice();
        if (!ascending) {
            arcs.reverse();
        }

        const q = query.trim().toLowerCase();
        const arcChunks = [];

        for (const arc of arcs) {
            const arcTotal = arc.end - arc.start + 1;
            let arcReady = 0;
            for (let n = arc.start; n <= arc.end; n++) {
                if (byNum.has(n)) arcReady++;
            }
            const arcTextMatch =
                q &&
                (arc.title.toLowerCase().includes(q) || arc.subtitle.toLowerCase().includes(q));

            let episodes = (arc.episodes || []).slice();
            if (!ascending) {
                episodes.reverse();
            }

            const epChunks = [];
            for (const ep of episodes) {
                const epTotal = ep.end - ep.start + 1;
                const epChapters = [];
                for (let n = ep.start; n <= ep.end; n++) {
                    if (byNum.has(n)) epChapters.push(byNum.get(n));
                }
                if (!ascending) {
                    epChapters.reverse();
                }

                const epTitleMatch = q && ep.title.toLowerCase().includes(q);
                const matchingChapters = q && !epTitleMatch && !arcTextMatch
                    ? epChapters.filter((ch) => String(ch.title).toLowerCase().includes(q))
                    : epChapters;

                if (q && !arcTextMatch && !epTitleMatch && matchingChapters.length === 0) {
                    continue;
                }

                const epReady = epChapters.length;
                let badgeClass = 'is-planned';
                let badgeText = 'Скоро';
                if (epReady === epTotal && epTotal > 0) {
                    badgeClass = 'is-done';
                    badgeText = `${epTotal} гл.`;
                } else if (epReady > 0) {
                    badgeClass = 'is-partial';
                    badgeText = `${epReady}/${epTotal}`;
                }

                const rangeLabel = ep.start === ep.end ? `Гл. ${ep.start}` : `Гл. ${ep.start}–${ep.end}`;
                const epOpen = Boolean(q) || (epReady > 0 && activeTarget >= ep.start && activeTarget <= ep.end);

                let innerHtml = '';
                if (matchingChapters.length > 0) {
                    innerHtml = matchingChapters
                        .map(
                            (ch) =>
                                `<div class="chapter_item"><a href="./read/${ch.href}"><p>${escapeHtml(ch.title)}</p></a></div>`
                        )
                        .join('');
                    if (!q && epReady < epTotal) {
                        innerHtml += `<div class="episode-pending">Остальные главы эпизода (${ep.start + epReady}–${ep.end}) готовятся</div>`;
                    }
                } else {
                    innerHtml = `<div class="episode-pending">Перевод эпизода (${escapeHtml(rangeLabel)}) готовится</div>`;
                }

                epChunks.push(
                    `<details class="episode-group"${epOpen ? ' open' : ''}>` +
                        `<summary class="episode-summary">` +
                            `<span class="episode-summary__main">` +
                                `<span class="episode-summary__title">${escapeHtml(ep.title)}</span>` +
                                `<span class="episode-summary__range">${escapeHtml(rangeLabel)}</span>` +
                            `</span>` +
                            `<span class="arc-badge ${badgeClass}">${escapeHtml(badgeText)}</span>` +
                        `</summary>` +
                        `<div class="episode-chapters">${innerHtml}</div>` +
                    `</details>`
                );
            }

            if (q && epChunks.length === 0) {
                continue;
            }

            let arcBadgeClass = 'is-planned';
            let arcBadgeText = 'Скоро';
            if (arcReady === arcTotal && arcTotal > 0) {
                arcBadgeClass = 'is-done';
                arcBadgeText = `${arcTotal} гл.`;
            } else if (arcReady > 0) {
                arcBadgeClass = 'is-partial';
                arcBadgeText = `${arcReady}/${arcTotal} гл.`;
            }

            const arcOpen = Boolean(q) || (activeTarget >= arc.start && activeTarget <= arc.end);
            arcChunks.push(
                `<details class="arc-group"${arcOpen ? ' open' : ''}>` +
                    `<summary class="arc-summary">` +
                        `<div class="arc-summary__text">` +
                            `<span class="arc-summary__title">${escapeHtml(arc.title)}</span>` +
                            `<span class="arc-summary__sub">${escapeHtml(arc.subtitle)}</span>` +
                        `</div>` +
                        `<span class="arc-badge ${arcBadgeClass}">${escapeHtml(arcBadgeText)}</span>` +
                    `</summary>` +
                    `<div class="arc-episodes">${epChunks.join('')}</div>` +
                `</details>`
            );
        }

        if (!arcChunks.length) {
            listEl.innerHTML = '<div class="chapter_item"><p>Ничего не найдено</p></div>';
            return;
        }
        listEl.innerHTML = arcChunks.join('');
    }

    function applyFilterAndSort() {
        const searchEl = document.getElementById('chapter-search');
        const query = searchEl ? searchEl.value.trim().toLowerCase() : '';
        if (groupByArcs && arcsData && Array.isArray(arcsData.arcs) && arcsData.arcs.length > 0) {
            renderArcHierarchy(query);
            return;
        }
        let list = chapters.slice();
        if (!ascending) {
            list.reverse();
        }
        if (query) {
            list = list.filter((ch) => String(ch.title).toLowerCase().includes(query));
        }
        renderFlatList(list);
    }

    function updateViewToggleButton() {
        const viewBtn = document.getElementById('view-toggle');
        if (!viewBtn) return;
        const hasArcs = Boolean(arcsData && Array.isArray(arcsData.arcs) && arcsData.arcs.length > 0);
        viewBtn.hidden = !hasArcs;
        if (hasArcs) {
            viewBtn.textContent = groupByArcs ? 'Списком' : 'По аркам';
        }
    }

    fetch(metaUrl, { cache: 'no-cache' })
        .then((res) => (res.ok ? res.json() : Promise.reject(res.statusText)))
        .then((meta) => {
            const metaBox = document.getElementById('story-meta');
            if (metaBox) {
                const countText =
                    meta.source_chapters > 0 && meta.source_chapters !== meta.chapters
                        ? `${meta.chapters} (всего ${meta.source_chapters})`
                        : `${meta.chapters}`;
                metaBox.innerHTML = `
                    <p class="story-title">${escapeHtml(meta.title)}</p>
                    <p>Автор: ${escapeHtml(meta.author)}<br>
                    Глав: ${escapeHtml(countText)}<br>
                    Статус: ${escapeHtml(meta.status)}</p>
                `;
            }
        })
        .catch(() => {});

    const chaptersReq = fetch(chaptersUrl, { cache: 'no-cache' })
        .then((res) => (res.ok ? res.json() : Promise.reject(res.statusText)))
        .catch(() => []);
    const arcsReq = arcsUrl
        ? fetch(arcsUrl, { cache: 'no-cache' })
              .then((res) => (res.ok ? res.json() : null))
              .catch(() => null)
        : Promise.resolve(null);

    Promise.all([chaptersReq, arcsReq]).then(([chData, arcJson]) => {
        chapters = Array.isArray(chData) ? chData.slice().sort((a, b) => a.number - b.number) : [];
        arcsData = arcJson;
        updateReadButton();
        updateViewToggleButton();
        applyFilterAndSort();
    });

    const searchInput = document.getElementById('chapter-search');
    if (searchInput) {
        searchInput.addEventListener('input', applyFilterAndSort);
    }

    const sortBtn = document.getElementById('sort-toggle');
    if (sortBtn) {
        sortBtn.addEventListener('click', () => {
            ascending = !ascending;
            sortBtn.classList.toggle('is-reversed', !ascending);
            applyFilterAndSort();
        });
    }

    const viewBtn = document.getElementById('view-toggle');
    if (viewBtn) {
        viewBtn.addEventListener('click', () => {
            groupByArcs = !groupByArcs;
            updateViewToggleButton();
            applyFilterAndSort();
        });
    }
});
