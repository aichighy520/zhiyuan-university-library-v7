/* Administrator reports: real aggregates, abortable requests, private data cleared on role change. */
(() => {
    "use strict";
    const byId = (id) => document.getElementById(id);
    const view = byId("reports-view");
    const feedback = byId("reports-feedback");
    const number = (value) => Number(value).toLocaleString("en-US");
    // The shared text escaper does not escape quotes; these values also enter title attributes.
    const safe = (value) => escapeHtml(String(value ?? "")).replaceAll('"', "&quot;").replaceAll("'", "&#39;");
    let enabled = false, identity = 0, fullVersion = 0, pageVersion = 0;
    let fullController, pageController, result = null, pageData = null;
    let loading = false, pageLoading = false, bookExpanded = false, readerExpanded = false;

    function setBusy(busy) {
        loading = busy;
        view.dataset.loading = String(busy);
        view.setAttribute("aria-busy", String(busy));
        byId("reports-refresh").disabled = busy;
        byId("reports-apply").disabled = busy;
        pagingButtons();
    }
    function stopRequests() {
        fullVersion++; pageVersion++;
        fullController?.abort(); pageController?.abort();
        pageLoading = false;
        setBusy(false);
    }
    function setAdministrator(value) {
        enabled = Boolean(value); identity++;
        byId("reports-tab").hidden = !enabled;
        stopRequests();
        // Clear every administrator result, including chart SVG and hidden rows.
        result = pageData = null;
        view.dataset.hasData = "false";
        for (const id of ["reports-popular-books", "reports-active-readers", "reports-month-rows", "reports-chart", "reports-chart-legend", "reports-overdue-rows"]) byId(id).replaceChildren();
        for (const id of ["reports-current-loans", "reports-overdue-loans", "reports-book-count", "reports-reader-count"]) byId(id).textContent = "—";
        byId("reports-overdue-loans").classList.remove("reports-alert-number");
        byId("reports-updated").textContent = byId("reports-overdue-updated").textContent = "";
        byId("reports-finding").textContent = "Track circulation and overdue loans by copy.";
        byId("reports-period-totals").textContent = "Circulation totals appear here after loading.";
        byId("reports-overdue-count").textContent = "Loading…";
        byId("reports-month-window").textContent = "Last 12 months through today";
        byId("reports-overdue-page").textContent = "";
        byId("reports-overdue-pagination").hidden = true;
        byId("reports-books-more").hidden = byId("reports-readers-more").hidden = true;
        byId("reports-month-rows").closest("details").open = false;
        byId("reports-filters").reset();
        byId("reports-custom-dates").hidden = true;
        byId("reports-start").required = byId("reports-end").required = false;
        feedback.textContent = byId("reports-overdue-feedback").textContent = "";
        bookExpanded = readerExpanded = false;
    }
    function stamp(value) {
        return new Date(value).toLocaleTimeString("en-US", { timeZone: "Asia/Shanghai", hour12: false });
    }
    async function request(path, controller) {
        const response = await fetch(path, { credentials: "same-origin", cache: "no-store", signal: controller.signal });
        let data;
        try { data = await response.json(); }
        catch (_) { throw new Error("The server returned an unexpected response. Refresh to try again."); }
        if (!response.ok) {
            const error = new Error(data.error || "Reports are temporarily unavailable. Try again shortly.");
            error.status = response.status;
            throw error;
        }
        return data;
    }
    function query() {
        const params = new URLSearchParams({ period: byId("reports-period").value });
        if (params.get("period") === "custom") {
            params.set("start", byId("reports-start").value);
            params.set("end", byId("reports-end").value);
        }
        params.set("overdue_page", String(pageData?.page || 1));
        return params;
    }
    function renderRankings() {
        view.querySelector(".reports-grid").classList.toggle("reports-sparse", bookExpanded || readerExpanded || Math.min(result.popular_books.length, result.active_readers.length) < 5);
        for (const [kind, rows, expanded] of [["books", result.popular_books, bookExpanded], ["readers", result.active_readers, readerExpanded]]) {
            const list = byId(kind === "books" ? "reports-popular-books" : "reports-active-readers");
            list.innerHTML = rows.length ? rows.slice(0, expanded ? 10 : 5).map((row) => `<li>
                <span class="reports-rank">${row.rank}</span><span><span class="reports-ranked-label" title="${safe(kind === "books" ? row.title : row.nickname)}">${safe(kind === "books" ? row.title : row.nickname)}</span>
                <span class="reports-ranked-sub">${kind === "books" ? "Copy ID" : "Reader ID"} ${safe(kind === "books" ? row.book_id : row.user_id)}</span></span>
                <span class="reports-rank-count">${number(row.borrow_count)}<small>${row.borrow_count === 1 ? " loan" : " loans"}</small></span></li>`).join("")
                : `<li class="reports-empty">No loans in this period.</li>`;
            const more = byId(`reports-${kind}-more`);
            more.hidden = rows.length <= 5;
            more.setAttribute("aria-expanded", String(expanded));
            more.textContent = expanded ? "Show fewer" : `Show all ${rows.length}`;
        }
    }
    function drawChart() {
        if (!result || view.hidden) return;
        const rows = result.monthly.items;
        const maximum = Math.max(0, ...rows.flatMap((row) => [row.borrowed, row.returned]));
        const rawStep = Math.max(1, maximum / 3);
        const magnitude = 10 ** Math.floor(Math.log10(rawStep));
        const step = [1, 2, 5, 10].find((value) => value * magnitude >= rawStep) * magnitude;
        const top = Math.max(step, (Math.floor(maximum / step) + 1) * step);
        const ticks = Array.from({ length: top / step + 1 }, (_, index) => index * step);
        Charts.line(byId("reports-chart"), {
            observe: false,
            height: byId("reports-chart").clientHeight || 186,
            labels: rows.map((row) => row.month),
            series: [{ name: "Loans", values: rows.map((row) => row.borrowed), colour: "#235e4f" },
                     { name: "Returns", values: rows.map((row) => row.returned), colour: "#79847d" }],
            yTicks: ticks,
            format: (value) => `${number(value)} ${value === 1 ? "transaction" : "transactions"}`, tickFormat: Charts.fmt.int,
            legend: byId("reports-chart-legend"),
        });
    }
    function pagingButtons() {
        byId("reports-overdue-prev").disabled = loading || pageLoading || !pageData || pageData.page <= 1;
        byId("reports-overdue-next").disabled = loading || pageLoading || !pageData || pageData.page >= pageData.pages;
    }
    function renderOverdue(data, generatedAt) {
        pageData = data;
        byId("reports-overdue-count").textContent = `${number(data.total)} overdue ${data.total === 1 ? "loan" : "loans"}`;
        byId("reports-overdue-rows").innerHTML = data.items.length ? data.items.map((row) => `<tr>
            <td><strong>${safe(row.title)}</strong><span>Copy ID ${row.book_id} · Loan ID ${row.record_id}</span></td>
            <td data-label="Reader">${safe(row.nickname)}<span>Reader ID ${row.user_id}</span></td>
            <td data-label="Loan date">${safe(row.borrow_time)}</td><td data-label="Due date">${safe(row.due_date)}</td>
            <td data-label="Days overdue" class="reports-overdue-days">${number(row.overdue_days)} ${row.overdue_days === 1 ? "day" : "days"}</td></tr>`).join("")
            : `<tr><td colspan="5" class="reports-empty">There are no overdue loans.</td></tr>`;
        byId("reports-overdue-pagination").hidden = data.pages <= 1;
        byId("reports-overdue-page").textContent = `Page ${data.page} of ${Math.max(1, data.pages)}`;
        byId("reports-overdue-updated").textContent = `Updated at ${stamp(generatedAt)} (Beijing time)`;
        pagingButtons();
    }
    function render(data) {
        result = data;
        view.dataset.hasData = "true";
        const current = data.current;
        const metrics = [
            ["current-loans", current.current_loans, "copy", "copies"],
            ["overdue-loans", current.overdue_loans, "copy", "copies"],
            ["book-count", current.book_count, "copy", "copies"],
            ["reader-count", current.reader_count, "reader", "readers"],
        ];
        for (const [id, value, singular, plural] of metrics) {
            const count = byId(`reports-${id}`);
            count.textContent = number(value);
            count.nextElementSibling.textContent = value === 1 ? singular : plural;
        }
        byId("reports-overdue-loans").classList.toggle("reports-alert-number", current.overdue_loans > 0);
        byId("reports-finding").textContent = current.overdue_loans > 0
            ? `As of ${data.today}, ${number(current.overdue_loans)} ${current.overdue_loans === 1 ? "loan is" : "loans are"} overdue.`
            : `No overdue loans as of ${data.today}.`;
        byId("reports-updated").textContent = `Updated at ${stamp(data.generated_at)}`;
        const totals = data.period_totals;
        byId("reports-period-totals").innerHTML = `${safe(data.interval.start)} to ${safe(data.interval.end)}<br>Loans <strong>${number(totals.borrowed)}</strong> · Returns <strong>${number(totals.returned)}</strong> · Active readers <strong>${number(totals.active_readers)}</strong>`;
        byId("reports-month-window").textContent = `${data.monthly.start.slice(0,7)} to ${data.monthly.end.slice(0,7)}`;
        byId("reports-month-rows").innerHTML = data.monthly.items.map((row) => `<tr><td>${safe(row.month)}</td><td>${number(row.borrowed)}</td><td>${number(row.returned)}</td></tr>`).join("");
        byId("reports-start").max = byId("reports-end").max = data.today;
        if (!byId("reports-start").value) byId("reports-start").value = data.interval.start;
        if (!byId("reports-end").value) byId("reports-end").value = data.interval.end;
        renderRankings(); drawChart(); renderOverdue(data.overdue, data.generated_at);
    }
    async function handleError(error, target) {
        if (error.status === 401 || error.status === 403) {
            resetToLogin();
            await showNotice(error.message);
            return;
        }
        target.textContent = `${error instanceof TypeError ? "Could not connect to the server. Check your connection and try again." : error.message}${result ? " Showing the last successfully loaded data." : ""}`;
    }
    async function load() {
        if (!enabled || view.hidden) return;
        fullController?.abort(); pageController?.abort(); pageVersion++;
        const version = ++fullVersion, owner = identity;
        const controller = fullController = new AbortController();
        pageLoading = false;
        feedback.textContent = byId("reports-overdue-feedback").textContent = "";
        setBusy(true);
        try {
            const data = await request(`/api/admin/reports?${query()}`, controller);
            if (version !== fullVersion || owner !== identity || view.hidden) return;
            if (!data?.current || !data?.period_totals || !data?.interval || !Array.isArray(data?.monthly?.items)
                || !Array.isArray(data?.popular_books) || !Array.isArray(data?.active_readers) || !Array.isArray(data?.overdue?.items)) {
                throw new Error("Report data is incomplete. Refresh to try again.");
            }
            render(data);
        } catch (error) {
            if (error.name !== "AbortError" && version === fullVersion && owner === identity && !view.hidden) await handleError(error, feedback);
        } finally {
            if (version === fullVersion && owner === identity) setBusy(false);
        }
    }
    async function loadOverdue(page) {
        if (!enabled || view.hidden || loading || pageLoading) return;
        pageController?.abort();
        const version = ++pageVersion, owner = identity;
        const controller = pageController = new AbortController();
        pageLoading = true; pagingButtons();
        byId("reports-overdue-feedback").textContent = "";
        try {
            const data = await request(`/api/admin/reports/overdue?page=${page}&per_page=5`, controller);
            if (version !== pageVersion || owner !== identity || view.hidden) return;
            if (!Array.isArray(data?.items)) throw new Error("Overdue loan data is incomplete. Refresh to try again.");
            renderOverdue(data, data.generated_at);
        } catch (error) {
            if (error.name !== "AbortError" && version === pageVersion && owner === identity && !view.hidden) await handleError(error, byId("reports-overdue-feedback"));
        } finally {
            if (version === pageVersion && owner === identity) { pageLoading = false; pagingButtons(); }
        }
    }
    byId("reports-tab").addEventListener("click", () => {
        if (!enabled) return;
        window.LibraryNavigation.show("reports");
        byId("reports-title").focus({ preventScroll: true });
    });
    byId("reports-filters").addEventListener("submit", (event) => {
        event.preventDefault();
        if (byId("reports-period").value === "custom" && byId("reports-start").value > byId("reports-end").value) {
            feedback.textContent = "The start date must be on or before the end date.";
            return;
        }
        bookExpanded = readerExpanded = false;
        load();
    });
    byId("reports-period").addEventListener("change", () => {
        const custom = byId("reports-period").value === "custom";
        byId("reports-custom-dates").hidden = !custom;
        byId("reports-start").required = byId("reports-end").required = custom;
    });
    byId("reports-refresh").addEventListener("click", load);
    byId("reports-books-more").addEventListener("click", () => { bookExpanded = !bookExpanded; renderRankings(); });
    byId("reports-readers-more").addEventListener("click", () => { readerExpanded = !readerExpanded; renderRankings(); });
    byId("reports-overdue-prev").addEventListener("click", () => loadOverdue(pageData.page - 1));
    byId("reports-overdue-next").addEventListener("click", () => loadOverdue(pageData.page + 1));
    let resizeFrame;
    new ResizeObserver(() => { cancelAnimationFrame(resizeFrame); resizeFrame = requestAnimationFrame(drawChart); }).observe(byId("reports-chart"));
    window.Reports = { setAdministrator, onViewChange: (name) => name === "reports" && enabled ? load() : stopRequests() };
    setAdministrator(administratorSignedIn);
})();
