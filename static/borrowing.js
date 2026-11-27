/* My Loans shows only the signed-in reader's records. The server checks identity and record ownership. */
(() => {
    "use strict";
    const byId = (id) => document.getElementById(id);
    const list = byId("borrowing-list");
    const view = byId("borrowing-view");
    const filters = byId("borrowing-filters");
    const count = byId("borrowing-count");
    const feedback = byId("borrowing-feedback");
    const refresh = byId("borrowing-refresh");
    const pagination = byId("borrowing-pagination");
    const statusLabels = { current: "Current loans", returned: "Returned loans", all: "All loans" };
    let enabled = false;
    let identityVersion = 0;
    let requestVersion = 0;
    let operationVersion = 0;
    let listController = null;
    let actionBusy = false;
    let status = "current";
    let page = 1;
    let pages = 1;
    let records = new Map();

    function syncActionButtons() {
        document.querySelectorAll(".borrow-book-button, .return-book-button").forEach((button) => {
            button.disabled = actionBusy || !enabled;
        });
    }

    function setActionBusy(busy) {
        actionBusy = busy;
        syncActionButtons();
    }

    function setFilter(nextStatus) {
        status = nextStatus;
        for (const button of filters.querySelectorAll("[data-status]")) {
            const selected = button.dataset.status === status;
            button.classList.toggle("active", selected);
            button.setAttribute("aria-pressed", String(selected));
        }
        byId("borrowing-list-title").textContent = statusLabels[status];
    }

    function setReader(value) {
        enabled = Boolean(value);
        identityVersion++;
        requestVersion++;
        operationVersion++;
        listController?.abort();
        listController = null;
        actionBusy = false;
        records.clear();
        list.replaceChildren();
        list.setAttribute("aria-busy", "false");
        count.textContent = "";
        feedback.textContent = "";
        pagination.hidden = true;
        refresh.disabled = false;
        page = pages = 1;
        setFilter("current");
        byId("borrowing-tab").hidden = !enabled;
        if (!enabled && !view.hidden) window.LibraryNavigation.show("resource");
        // Remove the old borrow buttons when the user signs out or switches to an administrator account.
        renderBooks(Array.from(catalogBooks.values()));
        syncActionButtons();
    }

    async function request(path, { method = "GET", body, signal } = {}) {
        let response;
        try {
            response = await fetch(path, {
                method, signal, cache: "no-store", credentials: "same-origin",
                ...(body === undefined ? {} : {
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(body),
                }),
            });
        } catch (error) {
            if (error.name === "AbortError") throw error;
            throw new Error("Could not connect to the server. Try again shortly.");
        }
        let result;
        try { result = await response.json(); }
        catch (_) { throw new Error("The service is temporarily unavailable. Try again shortly."); }
        if (!response.ok) {
            const error = new Error(result.error || "The request failed. Try again shortly.");
            error.status = response.status;
            throw error;
        }
        return result;
    }

    function dateText(value) {
        return value ? escapeHtml(String(value).slice(0, 10)) : "—";
    }

    function renderRecords(items) {
        records = new Map(items.map((record) => [record.record_id, record]));
        if (!items.length) {
            const emptyMessages = {
                current: ["You have no books on loan", "Find a book in the catalog and select Borrow."],
                returned: ["No returned books yet", "Returned loans will appear here."],
                all: ["You have no borrowing history", "Browse the catalog to borrow your first book."],
            };
            const [title, description] = emptyMessages[status];
            list.innerHTML = `<div class="borrowing-empty"><strong>${title}</strong><span>${description}</span></div>`;
            return;
        }
        list.innerHTML = items.map((record) => {
            const returned = Boolean(record.is_returned);
            const overdue = !returned && Boolean(record.is_overdue);
            const state = returned ? "Returned" : (overdue ? "Overdue" : "On loan");
            return `<article class="borrowing-record${overdue ? " borrowing-record--overdue" : ""}">
                <div>
                    <h4>${escapeHtml(record.title)}</h4>
                    <p class="borrowing-record-meta">
                        <span>Author: ${escapeHtml(record.author || "—")}</span>
                        <span>Book ID #${record.book_id}</span>
                        <span>ISBN: ${escapeHtml(record.isbn || "—")}</span>
                    </p>
                    <dl class="borrowing-dates">
                        <div><dt>Loan date</dt><dd>${dateText(record.borrow_time)}</dd></div>
                        <div><dt>Due date</dt><dd>${dateText(record.due_date)}</dd></div>
                        <div><dt>Return date</dt><dd>${returned ? dateText(record.return_time) : "Pending"}</dd></div>
                    </dl>
                    ${overdue ? '<p class="borrowing-overdue-tip">This book is past its due date. Please return it as soon as possible.</p>' : ""}
                </div>
                <div class="borrowing-record-actions">
                    <span class="borrowing-state${returned ? " borrowing-state--returned" : (overdue ? " borrowing-state--overdue" : "")}">${state}</span>
                    ${returned ? "" : `<button class="return-book-button" type="button" data-record-id="${record.record_id}" ${actionBusy ? "disabled" : ""}>Return book</button>`}
                </div>
            </article>`;
        }).join("");
    }

    async function handleExpiredSession(error) {
        resetToLogin();
        await showNotice(error.message || "Your session has expired. Sign in again.");
    }

    async function load(nextPage = page) {
        if (!enabled) return;
        const version = ++requestVersion;
        const identity = identityVersion;
        listController?.abort();
        listController = new AbortController();
        const params = new URLSearchParams({ status, page: String(nextPage), per_page: "20" });
        records.clear();
        list.innerHTML = '<div class="borrowing-empty"><strong>Loading loans…</strong></div>';
        list.setAttribute("aria-busy", "true");
        count.textContent = "Loading…";
        feedback.textContent = "";
        pagination.hidden = true;
        refresh.disabled = true;
        try {
            const result = await request(`/api/borrowings?${params}`, { signal: listController.signal });
            if (!enabled || identity !== identityVersion || version !== requestVersion) return;
            page = result.page;
            pages = result.pages;
            renderRecords(result.items);
            count.textContent = status === "all"
                ? `${result.total.toLocaleString("en-US")} ${result.total === 1 ? "loan" : "loans"}`
                : `${result.total.toLocaleString("en-US")} ${status === "current" ? "current" : "returned"} ${result.total === 1 ? "loan" : "loans"}`;
            pagination.hidden = pages <= 1;
            byId("borrowing-page").textContent = `Page ${page} of ${pages}`;
            byId("borrowing-prev").disabled = page <= 1;
            byId("borrowing-next").disabled = page >= pages;
        } catch (error) {
            if (error.name === "AbortError" || !enabled || identity !== identityVersion || version !== requestVersion) return;
            if (error.status === 401 || error.status === 403) {
                await handleExpiredSession(error);
                return;
            }
            list.innerHTML = '<div class="borrowing-empty"><strong>Loans are temporarily unavailable</strong><span>Select Refresh loans to try again.</span></div>';
            count.textContent = "Could not load loans";
            feedback.textContent = error.message;
        } finally {
            if (version === requestVersion && identity === identityVersion) {
                list.setAttribute("aria-busy", "false");
                refresh.disabled = false;
            }
        }
    }

    async function performAction(kind, entry) {
        if (!enabled || actionBusy) return;
        const identity = identityVersion;
        const operation = ++operationVersion;
        const borrowing = kind === "borrow";
        setActionBusy(true);
        try {
            const bookId = borrowing ? entry.id : entry.book_id;
            const confirmed = await showNotice(borrowing
                ? `Borrow “${entry.title}” (book #${bookId})?\nThe loan lasts one calendar year. See your loan record for the due date.`
                : `Return “${entry.title}” (book #${bookId})?\nThis loan will remain in your borrowing history.`, false, {
                title: borrowing ? "Confirm borrowing" : "Confirm return",
                confirm: true, confirmText: borrowing ? "Confirm borrowing" : "Confirm return",
            });
            if (!confirmed || !enabled || identity !== identityVersion) return;
            const result = await request(borrowing ? "/api/borrowings" : `/api/borrowings/${entry.record_id}/return`, {
                method: "POST", body: borrowing ? { book_id: entry.id } : {},
            });
            if (!enabled || identity !== identityVersion) return;
            await Promise.all([loadBooks(currentPage), load(page), window.Rankings?.refreshIfVisible()]);
            if (!enabled || identity !== identityVersion) return;
            const message = borrowing
                ? `${result.message || "Book borrowed."}\n“${entry.title}” is due on ${String(result.record.due_date).slice(0, 10)}.\nGo to My Loans to view or return it.`
                : (result.message || "Book returned.");
            await showNotice(message, true);
        } catch (error) {
            if (!enabled || identity !== identityVersion) return;
            if (error.status === 401 || error.status === 403) {
                await handleExpiredSession(error);
                return;
            }
            if (error.status === 409 || error.status === 404) {
                await Promise.all([loadBooks(currentPage), load(page), window.Rankings?.refreshIfVisible()]);
            }
            if (enabled && identity === identityVersion) await showNotice(error.message);
        } finally {
            if (operation === operationVersion) setActionBusy(false);
        }
    }

    byId("borrowing-tab").addEventListener("click", () => {
        if (!enabled) return;
        window.LibraryNavigation.show("borrowing");
        load(page);
    });
    filters.addEventListener("click", (event) => {
        const button = event.target.closest("button[data-status]");
        if (!button || !enabled || button.dataset.status === status) return;
        setFilter(button.dataset.status);
        load(1);
    });
    refresh.addEventListener("click", () => load(page));
    byId("borrowing-prev").addEventListener("click", () => { if (page > 1) load(page - 1); });
    byId("borrowing-next").addEventListener("click", () => { if (page < pages) load(page + 1); });
    list.addEventListener("click", (event) => {
        const button = event.target.closest("button[data-record-id]");
        if (!button || !enabled) return;
        const record = records.get(Number(button.dataset.recordId));
        if (record && !record.is_returned) performAction("return", record);
    });
    window.Borrowing = { setReader, borrow: (book) => performAction("borrow", book), isBusy: () => actionBusy };
    setReader(readerSignedIn);
})();
