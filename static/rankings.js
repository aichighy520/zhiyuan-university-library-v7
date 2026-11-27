/* Rankings use public aggregates. Borrowing uses the standard sign-in and confirmation flow. */
(() => {
    "use strict";
    const byId = (id) => document.getElementById(id);
    const view = byId("rankings-view");
    const content = byId("rankings-content");
    const refresh = byId("rankings-refresh");
    const kinds = ["top-rated", "most-borrowed", "most-rated"];
    const definitions = {
        "top-rated": { title: "Top Rated", subtitle: "Highest average ratings", label: "Average rating", symbol: "★", empty: "Books need at least 100 ratings to qualify." },
        "most-borrowed": { title: "Most Borrowed", subtitle: "Loans at this library", label: "Loans", symbol: "↗", empty: "Books with recorded loans appear here." },
        "most-rated": { title: "Most Rated", subtitle: "Most ratings received", label: "Rating count", symbol: "♧", empty: "Books with a rating count appear here." },
    };
    let route = { kind: null, period: "all", page: 1 };
    let controller = null;
    let version = 0;
    let result = null;
    let books = new Map();

    const safe = (value) => escapeHtml(value == null ? "" : String(value));
    const integer = (value) => Number.isSafeInteger(Number(value)) && Number(value) >= 0 ? Number(value) : 0;
    const numberText = (value) => integer(value).toLocaleString("en-US");
    const compactNumber = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
    const compactCount = (value) => integer(value) < 10000 ? numberText(value) : compactNumber.format(integer(value));
    const ratingText = (value) => typeof value === "number" && Number.isFinite(value) ? value.toFixed(2) : "Unrated";

    function readRoute() {
        const path = location.pathname.replace(/\/+$/, "");
        if (path === "/rankings") return { kind: null, period: "all", page: 1 };
        const kind = path.startsWith("/rankings/") ? path.slice("/rankings/".length) : "";
        if (!kinds.includes(kind)) return null;
        const params = new URLSearchParams(location.search);
        const parsedPage = Number(params.get("page") || 1);
        return {
            kind,
            period: kind === "most-borrowed" && ["7d", "30d"].includes(params.get("period")) ? params.get("period") : "all",
            page: Number.isSafeInteger(parsedPage) && parsedPage > 0 ? parsedPage : 1,
        };
    }

    function routeUrl(next) {
        if (!next.kind) return "/rankings";
        const params = new URLSearchParams();
        if (next.kind === "most-borrowed" && next.period !== "all") params.set("period", next.period);
        if (next.page > 1) params.set("page", String(next.page));
        return `/rankings/${next.kind}${params.size ? `?${params}` : ""}`;
    }

    function stopRequest() {
        version++;
        controller?.abort();
        controller = null;
        content.setAttribute("aria-busy", "false");
        refresh.disabled = false;
    }

    function statusMarkup(book, statusAvailable) {
        const known = statusAvailable !== false && typeof book.is_borrowed === "boolean";
        const status = known ? (book.is_borrowed ? "borrowed" : "available") : "unknown";
        const label = known ? (book.is_borrowed ? "On loan" : "Available") : "Status unavailable";
        const id = integer(book.id);
        return `<span class="borrow-status borrow-status--${status}">${label}</span>${readerSignedIn && known && !book.is_borrowed && id
            ? `<button class="borrow-book-button ranking-borrow" type="button" data-ranking-book-id="${id}" ${window.Borrowing?.isBusy() ? "disabled" : ""}>Borrow</button>` : ""}`;
    }

    function itemMarkup(book, kind, detail, statusAvailable) {
        const id = integer(book.id);
        if (id) books.set(id, book);
        const rank = integer(book.rank);
        const metric = kind === "most-borrowed" ? numberText(book.borrow_count)
            : kind === "most-rated" ? compactCount(book.ratings_count) : ratingText(book.average_rating);
        const unit = kind === "most-borrowed" ? "loans" : kind === "most-rated" ? "ratings" : "/ 5";
        const metricAttributes = kind === "most-rated" ? ` title="${numberText(book.ratings_count)} ratings" aria-label="${numberText(book.ratings_count)} ratings"` : "";
        return `<li class="ranking-entry${rank <= 3 ? ` ranking-entry--top ranking-entry--${rank}` : ""}">
            <span class="ranking-position" aria-label="Rank ${rank}">${String(rank).padStart(2, "0")}</span>
            <div class="ranking-book">
                <h4>${safe(book.title || "Untitled book")}</h4>
                <p class="ranking-author">${safe(book.author || "Unknown author")}</p>
                ${detail ? `<p class="ranking-book-meta">ID #${id} · ${safe(book.publisher || "Unknown publisher")}<span>ISBN ${safe(book.isbn13 || book.isbn || "unknown")}</span></p>` : ""}
                <p class="ranking-rating">${kind === "top-rated" ? `${numberText(book.ratings_count)} ratings` : `Rating ${ratingText(book.average_rating)}${kind === "most-borrowed" ? ` · ${numberText(book.ratings_count)} ratings` : ""}`}${detail && kind === "most-rated" ? ` · ${numberText(book.ratings_count)} ratings in total` : ""}</p>
                <div class="ranking-actions">${statusMarkup(book, statusAvailable)}</div>
            </div>
            <div class="ranking-metric"><strong${metricAttributes}>${safe(metric)}</strong><span>${unit}</span></div>
        </li>`;
    }

    function emptyMarkup(kind, unavailable = false, error = "") {
        return `<div class="ranking-empty"><strong>${unavailable ? "Ranking temporarily unavailable" : "No ranked books"}</strong><p>${safe(unavailable ? (error || "Select Refresh rankings to try again.") : definitions[kind].empty)}</p>${unavailable ? '<button type="button" class="ranking-retry" data-ranking-retry>Reload</button>' : ""}</div>`;
    }

    function overviewMarkup(data) {
        const boards = new Map(data.boards.map((board) => [board.kind, board]));
        return `<div class="ranking-overview-note"><span class="ranking-note-mark" aria-hidden="true">i</span><p>Each ranking previews the top five books. Select <strong>More</strong> to see the full list.</p><span class="ranking-note-caption">TOP 50 PER LIST</span></div>
            <div class="ranking-grid">${kinds.map((kind) => {
                const board = boards.get(kind) || { items: [], available: false };
                const definition = definitions[kind];
                const items = Array.isArray(board.items) ? board.items.slice(0, 5) : [];
                return `<section class="ranking-card ranking-card--${kind}" aria-labelledby="ranking-card-${kind}">
                    <div class="ranking-card-header"><div><p class="ranking-card-eyebrow">${definition.subtitle}</p><h3 id="ranking-card-${kind}">${definition.title}</h3></div><a class="ranking-more" href="/rankings/${kind}" aria-label="View more books in ${definition.title}">More <span aria-hidden="true">↗</span></a></div>
                    <div class="ranking-card-label"><span>${kind === "most-borrowed" ? "All time" : "Imported ratings"}</span><span>${definition.label}</span></div>
                    ${board.available === false || !items.length ? emptyMarkup(kind, board.available === false, board.error) : `<ol class="ranking-list">${items.map((book) => itemMarkup(book, kind, false, board.borrow_status_available)).join("")}</ol>`}
                    <details class="ranking-rule"><summary>Ranking rules</summary><p>${safe(board.rule || "Ranking rules are temporarily unavailable. Refresh to try again.")}</p></details>
                </section>`;
            }).join("")}</div>
            <p class="ranking-footnote">Each physical copy is ranked separately by book ID. Ratings come from imported catalog data, and the Most Borrowed list uses loans recorded at this library.</p>`;
    }

    function detailMarkup(data) {
        const kind = route.kind;
        const definition = definitions[kind];
        const pages = integer(data.pages);
        const page = integer(data.page) || 1;
        const periodLabels = { all: "All time", "7d": "Last 7 days", "30d": "Last 30 days" };
        return `<a class="ranking-back" href="/rankings"><span aria-hidden="true">←</span> Back to rankings</a>
            <section class="ranking-detail-panel" aria-label="Full ${definition.title} ranking">
                <div class="ranking-detail-intro"><span class="ranking-detail-symbol" aria-hidden="true">${definition.symbol}</span><div><p class="ranking-card-eyebrow">${definition.subtitle}</p><h3>${definition.title}</h3><p>${safe(data.description || "")}</p></div><span class="ranking-detail-limit">TOP <strong>50</strong></span></div>
                <div class="ranking-detail-toolbar">${kind === "most-borrowed" ? `<div class="ranking-periods" role="group" aria-label="Loan ranking period">${["all", "7d", "30d"].map((period) => `<button type="button" data-ranking-period="${period}" aria-pressed="${route.period === period}" class="${route.period === period ? "active" : ""}">${periodLabels[period]}</button>`).join("")}</div>` : '<span class="ranking-source">Source: imported book ratings</span>'}<span class="ranking-total">${numberText(data.total)} ${data.total === 1 ? "book" : "books"} · 10 per page</span></div>
                <p class="ranking-detail-rule">${safe(data.rule || "")}</p>
                ${data.borrow_status_available === false ? '<p class="ranking-status-note" role="status">Loan status is temporarily unavailable. Refresh to check again.</p>' : ""}
                ${data.items.length ? `<ol class="ranking-list ranking-list--detail" start="${(page - 1) * 10 + 1}">${data.items.map((book) => itemMarkup(book, kind, true, data.borrow_status_available)).join("")}</ol>` : emptyMarkup(kind)}
                ${pages > 1 ? `<nav class="pagination ranking-pagination" aria-label="${definition.title} pages"><button type="button" data-ranking-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>Previous</button><span>Page ${page} of ${pages}</span><button type="button" data-ranking-page="${page + 1}" ${page >= pages ? "disabled" : ""}>Next</button></nav>` : ""}
            </section>`;
    }

    function render() {
        books.clear();
        content.innerHTML = route.kind ? detailMarkup(result) : overviewMarkup(result);
        byId("rankings-updated").textContent = result.generated_on ? `Updated on ${result.generated_on}. Refresh to check for new catalog and loan data.` : "";
    }

    async function load() {
        if (view.hidden) return;
        stopRequest();
        const requestVersion = ++version;
        controller = new AbortController();
        result = null;
        books.clear();
        refresh.disabled = true;
        content.setAttribute("aria-busy", "true");
        content.innerHTML = '<div class="ranking-loading" role="status"><span class="ranking-loading-mark" aria-hidden="true"></span><strong>Loading rankings…</strong></div>';
        byId("rankings-updated").textContent = "";
        const params = new URLSearchParams({ page: String(route.page), per_page: "10" });
        if (route.kind === "most-borrowed") params.set("period", route.period);
        const path = route.kind ? `/api/rankings/${route.kind}?${params}` : "/api/rankings";
        try {
            const response = await fetch(path, { signal: controller.signal, cache: "no-store", credentials: "same-origin" });
            let data;
            try { data = await response.json(); }
            catch (_) { throw new Error("The service is temporarily unavailable. Refresh the rankings to try again."); }
            if (!response.ok) throw new Error(data.error || "The ranking is temporarily unavailable. Try again shortly.");
            if (!data || (route.kind ? !Array.isArray(data.items) : !Array.isArray(data.boards))) throw new Error("Ranking data is temporarily unavailable. Refresh to try again.");
            if (requestVersion !== version || view.hidden) return;
            result = data;
            if (route.kind && integer(data.page)) {
                route.page = integer(data.page);
                history.replaceState({ libraryView: "rankings" }, "", routeUrl(route));
            }
            render();
        } catch (error) {
            if (error.name === "AbortError" || requestVersion !== version || view.hidden) return;
            const message = error instanceof TypeError ? "Could not connect to the server. Check your connection and try again." : error.message;
            content.innerHTML = `<div class="ranking-error" role="status"><span class="ranking-error-symbol" aria-hidden="true">!</span><strong>Could not load rankings</strong><p>${safe(message)}</p><button type="button" class="editor-secondary" data-ranking-retry>Reload</button></div>`;
        } finally {
            if (requestVersion === version) {
                content.setAttribute("aria-busy", "false");
                refresh.disabled = false;
            }
        }
    }

    function navigate(next, { push = true, focus = true } = {}) {
        route = next;
        const url = routeUrl(next);
        if (push && `${location.pathname}${location.search}` !== url) history.pushState({ libraryView: "rankings" }, "", url);
        window.LibraryNavigation.show("rankings", { updateUrl: false });
        const title = next.kind ? definitions[next.kind].title : "Book Rankings";
        byId("rankings-title").textContent = title;
        byId("rankings-description").textContent = next.kind ? "Browse the full ranking." : "Explore books ranked by rating, loans, or rating count.";
        document.title = `Zhiyuan Library · ${title}`;
        if (focus && !authDialog.open) {
            byId("rankings-title").focus({ preventScroll: true });
            window.scrollTo({ top: 0, behavior: "instant" });
        }
        return load();
    }

    function restoreFromLocation({ focus = false } = {}) {
        const next = readRoute();
        if (next) return navigate(next, { push: false, focus });
        const previous = history.state?.libraryView;
        window.LibraryNavigation.show(["resource", "management", "borrowing", "reports"].includes(previous) ? previous : "resource", { updateUrl: false });
    }

    byId("rankings-tab").addEventListener("click", () => navigate({ kind: null, period: "all", page: 1 }));
    refresh.addEventListener("click", load);
    content.addEventListener("click", (event) => {
        const link = event.target.closest("a[href]");
        if (link && event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
            const target = new URL(link.href);
            const kind = target.pathname.slice("/rankings/".length);
            if (target.origin === location.origin && (target.pathname === "/rankings" || kinds.includes(kind))) {
                event.preventDefault();
                navigate({ kind: kinds.includes(kind) ? kind : null, period: "all", page: 1 });
            }
            return;
        }
        const button = event.target.closest("button");
        if (!button || button.disabled) return;
        if (button.hasAttribute("data-ranking-retry")) load();
        else if (button.dataset.rankingPeriod && route.kind === "most-borrowed") {
            if (button.dataset.rankingPeriod !== route.period) navigate({ ...route, period: button.dataset.rankingPeriod, page: 1 });
        } else if (button.dataset.rankingPage) navigate({ ...route, page: integer(button.dataset.rankingPage) || 1 });
        else if (button.dataset.rankingBookId && readerSignedIn) {
            const book = books.get(integer(button.dataset.rankingBookId));
            if (book?.is_borrowed === false) window.Borrowing?.borrow(book);
        }
    });
    window.addEventListener("popstate", () => restoreFromLocation({ focus: true }));

    window.Rankings = {
        refreshIfVisible: () => view.hidden ? Promise.resolve() : load(),
        onViewChange: (name) => { if (name !== "rankings") stopRequest(); },
        onLogin: () => {
            const next = readRoute();
            if (next) return navigate(next, { push: false, focus: false });
            history.replaceState({ libraryView: "resource" }, "", "/");
        },
        onLogout: () => {
            stopRequest();
            books.clear();
            result = null;
            content.replaceChildren();
            byId("rankings-updated").textContent = "";
        },
    };
    restoreFromLocation();
})();
