/* The management interface is separate from the server-side permission checks for every read and write. */
(() => {
    "use strict";
    const byId = (id) => document.getElementById(id);
    const resourceTab = byId("resource-tab");
    const managementTab = byId("management-tab");
    const resourceView = byId("resource-view");
    const managementView = byId("management-view");
    const rowsElement = byId("management-rows");
    const feedback = byId("management-feedback");
    const editor = byId("book-editor");
    const editorForm = byId("book-editor-form");
    const fieldDefaults = {
        title: "", authors: "", isbn: "", isbn13: "", publisher: "",
        publication_date: "", language_code: "chi", num_pages: 0,
        average_rating: 0, ratings_count: 0, text_reviews_count: 0,
    };
    let enabled = false;
    let page = 1;
    let requestVersion = 0;
    let roleVersion = 0;
    let rowMap = new Map();
    let editingId = null;
    let editorBusy = false;
    let actionBusy = false;

    function switchView(management) {
        management = Boolean(management && enabled);
        window.LibraryNavigation.show(management ? "management" : "resource");
    }

    function setAdministrator(value) {
        enabled = Boolean(value);
        roleVersion++;
        requestVersion++;
        managementTab.hidden = !enabled;
        if (!enabled) {
            if (!managementView.hidden) switchView(false);
            rowMap.clear();
            rowsElement.replaceChildren();
            feedback.textContent = "";
            if (editor.open) editor.close();
            page = 1;
        }
    }

    async function request(path, method = "GET", body) {
        let response, result;
        try {
            response = await fetch(path, {
                method, credentials: "same-origin",
                ...(body === undefined ? {} : {
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(body),
                }),
            });
        } catch (_) {
            throw new Error("Could not connect to the server. Try again shortly.");
        }
        try { result = await response.json(); }
        catch (_) { throw new Error("The service is temporarily unavailable. Try again shortly."); }
        if (!response.ok) {
            const error = new Error(result.error || "The request failed. Try again shortly.");
            error.code = result.code;
            error.details = result;
            if (error.code === "ADMIN_REQUIRED") setAdministrator(false);
            throw error;
        }
        return result;
    }

    function setListBusy(busy) {
        byId("management-search").querySelector("button").disabled = busy;
        byId("management-prev").disabled = busy || page <= 1;
        byId("management-next").disabled = busy;
        rowsElement.setAttribute("aria-busy", String(busy));
    }

    async function loadManagement(nextPage = page) {
        if (!enabled) return;
        const version = ++requestVersion;
        const params = new URLSearchParams({
            field: byId("management-field").value,
            keyword: byId("management-keyword").value,
            page: String(nextPage),
        });
        setListBusy(true);
        feedback.textContent = "";
        byId("management-count").textContent = "Loading…";
        try {
            const result = await request(`/api/admin/books?${params}`);
            if (version !== requestVersion || !enabled) return;
            page = result.page;
            rowMap = new Map(result.items.map((book) => [book.bookID, book]));
            rowsElement.innerHTML = result.items.length ? result.items.map((book) => `
                <tr>
                    <td>${book.bookID}</td>
                    <td><span class="management-book-title">${escapeHtml(book.title)}</span>
                        ${book.has_borrow_records ? '<br><span class="borrow-tag">Has borrowing history</span>' : ""}</td>
                    <td>${escapeHtml(book.authors)}</td>
                    <td><span class="management-isbn">${escapeHtml(book.isbn || "—")}</span>
                        <span class="management-isbn">${escapeHtml(book.isbn13 || "—")}</span></td>
                    <td>${escapeHtml(book.publisher || "—")}</td>
                    <td><div class="row-actions">
                        <button class="row-action" type="button" data-action="edit" data-id="${book.bookID}">Edit</button>
                        <button class="row-action delete-action" type="button" data-action="delete" data-id="${book.bookID}">Delete</button>
                    </div></td>
                </tr>`).join("") : '<tr><td colspan="6" class="management-empty">No matching books. Try a different keyword.</td></tr>';
            byId("management-count").textContent = `${result.total.toLocaleString("en-US")} ${result.total === 1 ? "book" : "books"}`;
            byId("management-pagination").hidden = result.pages <= 1;
            byId("management-page").textContent = `Page ${page} of ${result.pages}`;
            byId("catalog-total-count").textContent = result.catalog_total.toLocaleString();
            byId("catalog-rated-count").textContent = result.catalog_rated.toLocaleString();
            setListBusy(false);
            byId("management-next").disabled = page >= result.pages;
        } catch (error) {
            if (version !== requestVersion || !enabled) {
                if (error.code === "ADMIN_REQUIRED") await showNotice(error.message);
                return;
            }
            rowMap.clear();
            rowsElement.innerHTML = '<tr><td colspan="6" class="management-empty">Could not load the catalog. Search again to retry.</td></tr>';
            byId("management-count").textContent = "Could not load results";
            byId("management-pagination").hidden = true;
            feedback.textContent = error.message;
            setListBusy(false);
        }
    }

    function setEditorBusy(busy) {
        editorBusy = busy;
        editor.querySelectorAll("input, button").forEach((element) => { element.disabled = busy; });
        byId("book-editor-save").textContent = busy ? "Saving…" : "Save book";
    }

    async function openEditor(id = null) {
        if (!enabled || actionBusy) return;
        actionBusy = true;
        const version = roleVersion;
        try {
            const book = id === null ? fieldDefaults : (await request(`/api/admin/books/${id}`)).book;
            if (!enabled || version !== roleVersion) return;
            editingId = id;
            editorForm.reset();
            for (const key of Object.keys(fieldDefaults)) editorForm.elements.namedItem(key).value = book[key];
            byId("book-more-fields").open = false;
            byId("book-editor-error").hidden = true;
            byId("book-editor-title").textContent = id === null ? "Add book" : `Edit book #${id}`;
            setEditorBusy(false);
            editor.showModal();
            byId("book-title").focus();
        } catch (error) { await showNotice(error.message); }
        finally { actionBusy = false; }
    }

    function closeEditor() { if (!editorBusy) editor.close(); }
    byId("book-editor-close").addEventListener("click", closeEditor);
    byId("book-editor-cancel").addEventListener("click", closeEditor);
    editor.addEventListener("cancel", (event) => { if (editorBusy) event.preventDefault(); });

    editorForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!enabled || editorBusy) return;
        const body = Object.fromEntries(Object.keys(fieldDefaults).map((key) => [key, editorForm.elements.namedItem(key).value]));
        const version = roleVersion;
        const path = editingId === null ? "/api/admin/books" : `/api/admin/books/${editingId}`;
        const method = editingId === null ? "POST" : "PUT";
        byId("book-editor-error").hidden = true;
        setEditorBusy(true);
        try {
            let result;
            try { result = await request(path, method, body); }
            catch (error) {
                if (error.code !== "DUPLICATE_ISBN") throw error;
                const matches = error.details.duplicates.map((book) => `“${book.title}” (ID ${book.bookID})`).join("\n");
                const confirmed = await showNotice(`These books have the same ISBN:\n${matches}\n\nThey may be different editions. Save this book anyway?`, false, {
                    title: "Duplicate ISBN", confirm: true, confirmText: "Save anyway",
                });
                if (!confirmed || !enabled || version !== roleVersion) return;
                result = await request(path, method, { ...body, confirm_duplicate_isbn: true });
            }
            if (!enabled || version !== roleVersion) return;
            editor.close();
            await loadManagement(page);
            loadBooks(1);
            await showNotice(result.message, true);
        } catch (error) {
            if (editor.open) {
                byId("book-editor-error").textContent = error.message;
                byId("book-editor-error").hidden = false;
            }
            await showNotice(error.message);
        } finally { setEditorBusy(false); }
    });

    async function deleteBook(book) {
        if (!enabled || actionBusy) return;
        actionBusy = true;
        const version = roleVersion;
        try {
            if (book.has_borrow_records) {
                await showNotice(`“${book.title}” has borrowing history and cannot be deleted.`);
                return;
            }
            const confirmed = await showNotice(`Delete “${book.title}” (ID ${book.bookID})?\nThis action cannot be undone here.`, false, {
                title: "Delete book", confirm: true, confirmText: "Delete book", danger: true,
            });
            if (!confirmed || !enabled || version !== roleVersion) return;
            const result = await request(`/api/admin/books/${book.bookID}`, "DELETE", { confirm_delete: true });
            if (!enabled || version !== roleVersion) return;
            await loadManagement(page);
            loadBooks(1);
            await showNotice(result.message, true);
        } catch (error) { await showNotice(error.message); }
        finally { actionBusy = false; }
    }

    resourceTab.addEventListener("click", () => { switchView(false); loadBooks(currentPage); });
    managementTab.addEventListener("click", () => { switchView(true); loadManagement(page); });
    byId("add-book").addEventListener("click", () => openEditor());
    byId("management-search").addEventListener("submit", (event) => { event.preventDefault(); loadManagement(1); });
    byId("management-prev").addEventListener("click", () => loadManagement(page - 1));
    byId("management-next").addEventListener("click", () => loadManagement(page + 1));
    rowsElement.addEventListener("click", (event) => {
        const button = event.target.closest("button[data-action]");
        if (!button || !enabled) return;
        const book = rowMap.get(Number(button.dataset.id));
        if (!book) return;
        if (button.dataset.action === "edit") openEditor(book.bookID);
        else deleteBook(book);
    });
    window.BookManagement = { setAdministrator };
    setAdministrator(administratorSignedIn);
})();
