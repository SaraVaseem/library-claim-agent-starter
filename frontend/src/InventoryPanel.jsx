/* The claim inventory as it is built: books and items appear while the sweep is filmed
   (live, provisional), then gain titles, sizes and prices when the pipeline has run. */

const BOOK_STATUS = {
  unidentified: "Not identified yet",
  identified: "Identified",
  needs_appraisal: "Needs appraisal",
};
const ITEM_STATUS = {
  unpriced: "Not priced yet",
  priced: "Priced",
  range: "Price range",
  needs_appraisal: "Needs appraisal",
};

function money(p) {
  if (!p || p.amount == null) return "";
  const cur = p.currency || "";
  if (p.low != null && p.high != null && p.low !== p.high) {
    return `${p.low.toFixed(2)}–${p.high.toFixed(2)} ${cur}`;
  }
  return `${p.amount.toFixed(2)} ${cur}`;
}

function Chip({ kind, children }) {
  return <span className={`lc-chip ${kind || ""}`}>{children}</span>;
}

export default function InventoryPanel({ inventory, sweeping }) {
  const books = inventory?.books || [];
  const items = inventory?.items || [];
  const notes = inventory?.notes || [];
  const review = inventory?.review || [];
  const live = books.some((b) => b.live) || items.some((i) => i.live);
  const identified = books.filter((b) => b.status !== "unidentified").length;
  const newestFirst = (xs) => (sweeping ? [...xs].reverse() : xs);

  return (
    <section className="lc-card lc-inventory">
      <div className="lc-inv-head">
        <h2>Inventory</h2>
        {sweeping && <span className="lc-live"><i />Updating live</span>}
      </div>

      <div className="lc-stats">
        <div><b>{books.length}</b><span>books{identified ? `, ${identified} identified` : ""}</span></div>
        <div><b>{items.length}</b><span>other items</span></div>
        <div><b>{review.length}</b><span>to review</span></div>
      </div>

      {books.length + items.length === 0 && (
        <p className="lc-muted">
          Books and other items appear here as the camera sees them during the sweep.
        </p>
      )}

      {items.length > 0 && (
        <>
          <h3 className="lc-sub">Other items</h3>
          <ul className="lc-rows">
            {newestFirst(items).map((it) => (
              <li key={it.id}>
                <span className="lc-row-main">
                  <span className="lc-row-title">{it.description || it.label || it.category}</span>
                  <span className="lc-muted">{it.category}{it.brand_model ? ` · ${it.brand_model}` : ""}</span>
                </span>
                <span className="lc-row-side">
                  {money(it.replacement_cost) || <Chip kind={it.status === "needs_appraisal" ? "warn" : ""}>
                    {!it.live && it.status === "unpriced" ? "No price found" : ITEM_STATUS[it.status] || it.status}</Chip>}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}

      {books.length > 0 && (
        <>
          <h3 className="lc-sub">Books</h3>
          <ul className="lc-rows lc-scroll">
            {newestFirst(books).map((b) => (
              <li key={b.id}>
                <span className="lc-row-main">
                  <span className="lc-row-title">{b.title || <i>Book {b.id.replace(/^b0*/, "")}</i>}</span>
                  <span className="lc-muted">
                    {[b.author, b.shelf ? `shelf ${b.shelf}${b.position ? ` #${b.position}` : ""}` : ""].filter(Boolean).join(" · ")
                      || (b.live ? "seen on camera" : "")}
                  </span>
                </span>
                <span className="lc-row-side">
                  {money(b.replacement_cost) || <Chip kind={b.status === "needs_appraisal" ? "warn" : ""}>
                    {!b.live && b.status === "unidentified" ? "Unidentified" : BOOK_STATUS[b.status] || b.status}</Chip>}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}

      {notes.length > 0 && (
        <>
          <h3 className="lc-sub">What you told us</h3>
          <ul className="lc-list">
            {notes.map((n) => <li key={n.id}>{n.text}</li>)}
          </ul>
        </>
      )}

      {live && (
        <p className="lc-muted lc-foot">
          Counted live while you film, so the numbers may change. Titles, sizes and prices are added
          after the sweep.
        </p>
      )}
    </section>
  );
}