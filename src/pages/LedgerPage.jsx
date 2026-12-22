import React, { useEffect, useMemo, useRef, useState } from "react";
import { useOutletContext, useSearchParams } from "react-router-dom";
import { Filter, Plus, ScanLine, Search, Trash2 } from "lucide-react";
import { PageHeading, EntryRow } from "../components/Shared";
import EntryModal from "../components/EntryModal";
import EntryDetailModal from "../components/EntryDetailModal";
import Modal from "../components/Modal";
import { api } from "../lib/api";
import { prepareReceipt } from "../lib/receipt";
import { scanUpiScreenshot } from "../lib/upiScan";
import { takePendingShare, takeSharedFile } from "../lib/shareTarget";

const PAGE_SIZE = 50;

const uniqueById = (rows) => [
  ...new Map(rows.map((row) => [row.id, row])).values(),
];

export default function LedgerPage({
  embedded = false,
  siteId,
  token,
  flash,
  features,
  isBuilder,
  site,
  refreshUpdates,
}) {
  // The rows on screen: searched and filtered by the server, `pages` long.
  const [entries, setEntries] = useState([]);
  const [total, setTotal] = useState(0);
  const [pages, setPages] = useState(1);
  // What the list is waiting for: "list", "more" or nothing.
  const [busy, setBusy] = useState("list");
  // Latest entries regardless of search, for the entry form's suggestions.
  const [recent, setRecent] = useState(null);
  const [categories, setCategories] = useState([]);
  const [categoriesLoading, setCategoriesLoading] = useState(true);
  const loading = categoriesLoading || recent === null;
  const [query, setQuery] = useState("");
  // `query` once typing pauses.
  const [search, setSearch] = useState("");
  const [type, setType] = useState("all");
  const [show, setShow] = useState(false);
  const [saving, setSaving] = useState(false);
  // Bumped after "Save and add another" so the form starts fresh.
  const [formKey, setFormKey] = useState(0);
  const [editing, setEditing] = useState(null);
  const [viewing, setViewing] = useState(null);
  const [scanning, setScanning] = useState(false);
  const [scanProgress, setScanProgress] = useState(0);
  const [scanStatus, setScanStatus] = useState("");
  const [prefill, setPrefill] = useState(null);
  const [prefillReceipt, setPrefillReceipt] = useState(null);
  const [confirmDelete, setConfirmDelete] = useState(null);
  const [searchParams, setSearchParams] = useSearchParams();
  // Inside a site page: lets the header's budget figures follow our changes.
  const outlet = useOutletContext();
  const scanInputRef = useRef(null);
  const scanEnabled = features?.scan !== false;
  // How often each category is used, so the entry form can list them first.
  const usage = useMemo(() => {
    const counts = {};
    (recent || []).forEach((entry) => {
      counts[entry.category_id] = (counts[entry.category_id] || 0) + 1;
    });
    return counts;
  }, [recent]);
  // Recent names for the "Paid to" / "Received from" suggestions, newest first.
  const payees = useMemo(() => {
    const seen = { expense: [], income: [] };
    (recent || []).forEach((entry) => {
      const name = entry.paid_to?.trim();
      const list = seen[entry.entry_type];
      if (name && list && !list.includes(name)) list.push(name);
    });
    return seen;
  }, [recent]);
  // "Add" buttons link here with ?add=1; Updates links to one entry with
  // ?view=<id> (e.g. to add a missing receipt).
  useEffect(() => {
    if (loading) return;
    const viewId = searchParams.get("view");
    if (searchParams.get("add") !== "1" && !viewId) return;
    setSearchParams({}, { replace: true });
    if (viewId) {
      setViewing({ id: viewId });
      return;
    }
    setEditing(null);
    setPrefill(null);
    setPrefillReceipt(null);
    setShow(true);
  }, [loading, searchParams]);
  useEffect(() => {
    if (!siteId) return;
    let cancelled = false;
    setCategoriesLoading(true);
    api
      .categories(siteId, token)
      .then((cats) => {
        if (!cancelled) setCategories(cats);
      })
      .catch((error) => {
        if (!cancelled) flash(error.message);
      })
      .finally(() => {
        if (!cancelled) setCategoriesLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [siteId]);
  // Another site starts from a clean list.
  useEffect(() => {
    setRecent(null);
    setEntries([]);
    setQuery("");
    setSearch("");
    setType("all");
  }, [siteId]);
  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(query.trim()), 300);
    return () => window.clearTimeout(timer);
  }, [query]);
  // What the list should show now. Refreshes read it from here because some
  // start late (Undo), after the search or filter has changed.
  const view = useRef();
  view.current = { siteId, token, search, type, pages, total };
  const fetchPage = (page) => {
    const { siteId, token, search, type } = view.current;
    return api.ledger(
      siteId,
      {
        page,
        page_size: PAGE_SIZE,
        ...(search ? { search } : {}),
        ...(type === "all" ? {} : { entry_type: type }),
      },
      token,
    );
  };
  // Only the newest list request may update the screen.
  const listRequest = useRef(0);
  // Set while the rows on screen may be out of date.
  const stale = useRef(false);
  const loadPages = async (count, reason = "list") => {
    const request = ++listRequest.current;
    const asked = view.current;
    const unfiltered = !asked.search && asked.type === "all";
    setBusy(reason);
    try {
      const results = await Promise.all(
        Array.from({ length: count }, (_, index) => fetchPage(index + 1)),
      );
      const newest = request === listRequest.current;
      // Good for suggestions even if a search has since replaced this request.
      if (unfiltered && asked.siteId === view.current.siteId)
        setRecent((current) =>
          newest ? results[0].items : (current ?? results[0].items),
        );
      if (!newest) return;
      const { total } = results[0];
      stale.current = false;
      setEntries(uniqueById(results.flatMap((result) => result.items)));
      setTotal(total);
      // Deleting entries can leave fewer pages than we asked for.
      setPages(Math.min(count, Math.max(1, Math.ceil(total / PAGE_SIZE))));
    } catch (error) {
      if (asked.siteId === view.current.siteId)
        setRecent((current) => current ?? []);
      if (request === listRequest.current) throw error;
    } finally {
      if (request === listRequest.current) setBusy("");
    }
  };
  useEffect(() => {
    if (!siteId) return;
    loadPages(1).catch((error) => flash(error.message));
    return () => {
      listRequest.current += 1;
    };
  }, [siteId, search, type]);
  async function loadMore() {
    const next = pages + 1;
    try {
      if (!stale.current) {
        const request = ++listRequest.current;
        setBusy("more");
        try {
          const result = await fetchPage(next);
          if (request !== listRequest.current) return;
          if (result.total === view.current.total) {
            setEntries((current) => uniqueById([...current, ...result.items]));
            setPages(next);
            return;
          }
        } finally {
          if (request === listRequest.current) setBusy("");
        }
      }
      // Entries were added or removed meanwhile, which shifts the pages: load
      // them all again so none is skipped.
      await loadPages(next, "more");
    } catch (error) {
      flash(error.message);
    }
  }
  // If a screenshot was shared to the app, scan it once the site data is ready.
  const shareHandled = useRef(false);
  useEffect(() => {
    if (shareHandled.current || loading) return;
    let active = true;
    (async () => {
      const file = takePendingShare() || (await takeSharedFile());
      if (!active || !file) return;
      shareHandled.current = true;
      await processScanFile(file);
    })();
    return () => {
      active = false;
    };
  }, [loading]);
  const filtering = Boolean(search) || type !== "all";
  // Called once a change is saved. A failure here must not look like the save
  // failed, so it is never thrown to the caller.
  const refresh = async ({ quiet = false } = {}) => {
    stale.current = true;
    outlet?.refreshSummary?.();
    refreshUpdates?.();
    try {
      await loadPages(view.current.pages);
    } catch {
      if (!quiet)
        flash(
          "Saved, but the list couldn’t update. Reload the page to see it.",
        );
    }
  };
  async function create(event, receiptFile, { again = false } = {}) {
    event.preventDefault();
    setSaving(true);
    let payload;
    let receiptError = null;
    try {
      const form = new FormData(event.currentTarget);
      payload = {
        entry_type: form.get("entry_type"),
        category_id: form.get("category_id"),
        amount: Number(form.get("amount")),
        entry_date: form.get("entry_date"),
        paid_to: form.get("paid_to")?.trim() || null,
        description: form.get("description")?.trim() || "",
        payment_method: form.get("payment_method") || null,
        reference: form.get("reference")?.trim() || null,
        note: form.get("note")?.trim() || null,
      };
      // Reject an unusable receipt before anything is saved.
      const receipt = receiptFile?.size
        ? await prepareReceipt(receiptFile)
        : null;
      const entry = await api.createLedger(siteId, payload, token);
      if (receipt)
        await api
          .uploadAttachment(siteId, receipt, token, entry.id)
          .catch((error) => {
            receiptError = error;
          });
    } catch (error) {
      flash(error.message);
      setSaving(false);
      return;
    }
    // The entry exists now, so the form always closes or resets: leaving it
    // open after a later failure would invite saving the payment twice.
    setPrefill(null);
    setPrefillReceipt(null);
    if (again) setFormKey((key) => key + 1);
    else setShow(false);
    setSaving(false);
    const saved =
      payload.entry_type === "income"
        ? "Money received saved"
        : "Payment saved";
    flash(
      receiptError
        ? `${saved}, but the receipt didn’t upload. Open the entry to add it.`
        : saved,
    );
    refresh();
  }
  function closeEntry() {
    setShow(false);
    setEditing(null);
    setPrefill(null);
    setPrefillReceipt(null);
  }
  function openScan() {
    scanInputRef.current?.click();
  }
  async function handleScanFile(event) {
    const file = event.target.files?.[0];
    event.target.value = "";
    await processScanFile(file);
  }
  async function processScanFile(file) {
    if (!file) return;
    setScanning(true);
    setScanProgress(0);
    setScanStatus("Preparing screenshot…");
    try {
      const result = await scanUpiScreenshot(file, categories, (message) => {
        if (message?.status === "recognizing text") {
          setScanStatus("Reading text…");
          setScanProgress(message.progress || 0);
        } else if (message?.status) {
          setScanStatus(
            message.status.charAt(0).toUpperCase() +
              message.status.slice(1) +
              "…",
          );
        }
      });
      if (!result.amount && !result.counterparty) {
        flash("Couldn’t read that screenshot. Please add the entry by hand.");
      }
      setPrefill(result);
      setPrefillReceipt(file);
      setEditing(null);
      setShow(true);
    } catch (error) {
      flash(error.message || "Could not read that screenshot");
    } finally {
      setScanning(false);
    }
  }
  function startEdit(entry) {
    setEditing(entry);
    setShow(true);
  }
  async function saveEdit(event) {
    event.preventDefault();
    setSaving(true);
    try {
      const form = new FormData(event.currentTarget);
      const payload = {
        category_id: form.get("category_id"),
        amount: Number(form.get("amount")),
        entry_date: form.get("entry_date"),
        paid_to: form.get("paid_to")?.trim() || "",
        description: form.get("description")?.trim() || "",
        payment_method: form.get("payment_method") || null,
      };
      await api.updateLedger(siteId, editing.id, payload, token);
      setShow(false);
      setEditing(null);
      flash("Entry updated");
      refresh();
    } catch (error) {
      flash(error.message);
    } finally {
      setSaving(false);
    }
  }
  function remove(entry) {
    setConfirmDelete(entry);
  }
  async function confirmRemove() {
    const entry = confirmDelete;
    setSaving(true);
    try {
      await api.deleteLedger(siteId, entry.id, token);
      setConfirmDelete(null);
      setEntries((current) => current.filter((row) => row.id !== entry.id));
      setTotal((current) => Math.max(0, current - 1));
      flash("Entry deleted", {
        label: "Undo",
        onClick: async () => {
          try {
            await api.restoreLedger(siteId, entry.id, token);
            flash("Entry restored");
            refresh();
          } catch (error) {
            flash(error.message);
          }
        },
      });
      // Quiet: the row is already gone, and a message would replace Undo.
      refresh({ quiet: true });
    } catch (error) {
      flash(error.message);
    } finally {
      setSaving(false);
    }
  }
  const handleSubmit = editing ? saveEdit : create;
  return (
    <>
      <PageHeading
        embedded={embedded}
        title="Ledger"
        subtitle="Track every rupee moving through this site."
      >
        {scanEnabled && (
          <button type="button" className="secondary-button" onClick={openScan}>
            <ScanLine size={16} /> Scan UPI
          </button>
        )}
        <button
          type="button"
          className="primary-button"
          onClick={() => {
            setEditing(null);
            setPrefill(null);
            setPrefillReceipt(null);
            setShow(true);
          }}
        >
          <Plus size={17} /> Add entry
        </button>
        <input
          id="upi-scan-input"
          ref={scanInputRef}
          type="file"
          accept="image/*"
          className="hidden-file-input"
          onChange={handleScanFile}
        />
      </PageHeading>
      <div className="ledger-card">
        <div className="ledger-controls">
          <div className="search-box">
            <Search size={16} aria-hidden="true" />
            <input
              type="search"
              aria-label="Search entries"
              placeholder="Search entries"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          <div className="filter-wrap">
            <Filter size={15} aria-hidden="true" />
            <select
              aria-label="Show"
              value={type}
              onChange={(event) => setType(event.target.value)}
            >
              <option value="all">All entries</option>
              <option value="expense">Paid out</option>
              <option value="income">Received</option>
            </select>
          </div>
        </div>
        <div className="table-header" aria-hidden="true">
          <span>Date</span>
          <span>Entry</span>
          <span>Added by</span>
          <span>Amount</span>
          <span />
        </div>
        <div className="ledger-rows">
          {entries.map((entry) => (
            <EntryRow
              key={entry.id}
              entry={entry}
              onView={setViewing}
              onEdit={isBuilder ? startEdit : null}
              onDelete={isBuilder ? remove : null}
            />
          ))}
          {busy && !entries.length ? (
            <div className="empty-state">Loading entries…</div>
          ) : !entries.length ? (
            <div className="empty-state">
              {filtering
                ? "No entries match your search."
                : "No entries yet. Tap Add entry to record your first payment."}
            </div>
          ) : null}
        </div>
        {entries.length > 0 && entries.length < total && (
          <div className="ledger-more">
            <span>
              Showing {entries.length} of {total}
            </span>
            <button
              type="button"
              className="secondary-button"
              onClick={loadMore}
              disabled={Boolean(busy)}
            >
              {busy === "more" ? "Loading…" : "Load more"}
            </button>
          </div>
        )}
      </div>
      {show && (
        <EntryModal
          key={formKey}
          categories={categories}
          usage={usage}
          payees={payees}
          siteName={site?.name}
          onClose={closeEntry}
          onSubmit={handleSubmit}
          saving={saving}
          editing={editing}
          prefill={editing ? null : prefill}
          receiptFile={editing ? null : prefillReceipt}
          notesEnabled={features?.notes !== false}
        />
      )}
      {confirmDelete && (
        <Modal
          title="Delete this entry?"
          subtitle={`${confirmDelete.categories?.name || "Entry"} · ₹${Number(
            confirmDelete.amount || 0,
          ).toLocaleString("en-IN")}`}
          onClose={() => setConfirmDelete(null)}
        >
          <p className="field-hint">
            It will be removed from the ledger and reports. You can undo this
            right after deleting.
          </p>
          <div className="modal-actions">
            <button
              type="button"
              className="secondary-button"
              onClick={() => setConfirmDelete(null)}
            >
              Cancel
            </button>
            <button
              type="button"
              className="danger-button"
              disabled={saving}
              onClick={confirmRemove}
            >
              <Trash2 size={16} /> {saving ? "Deleting…" : "Delete entry"}
            </button>
          </div>
        </Modal>
      )}
      {viewing && (
        <EntryDetailModal
          entryId={viewing.id}
          siteId={siteId}
          token={token}
          canAddReceipt={site?.status !== "archived"}
          onReceiptAdded={() => {
            flash("Receipt added");
            refreshUpdates?.();
          }}
          onClose={() => setViewing(null)}
        />
      )}
      {scanning && (
        <Modal
          title="Reading screenshot"
          subtitle="This runs on your device. The image is never uploaded."
          onClose={() => {}}
        >
          <div className="scan-progress">
            <div className="scan-progress-track">
              <i style={{ transform: `scaleX(${scanProgress || 0})` }} />
            </div>
            <p className="scan-status">{scanStatus || "Working…"}</p>
            <p className="field-hint">
              The first scan downloads a small OCR model and can take a few
              seconds.
            </p>
          </div>
        </Modal>
      )}
    </>
  );
}
