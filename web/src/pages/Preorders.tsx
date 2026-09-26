// Pre-order pages: order food ahead and collect it in a chosen time slot.
//
//   Slots        "/stalls/:id/slots"  GET /api/stalls/:id/slots  (pick a collection slot)
//   Preorder     "/preorder/:slotId"  GET /api/slots/:id, POST /api/slots/:id/preorders
//   MyPreorders  "/me/preorders"      GET /api/me/preorders, POST /api/me/preorders/:id/cancel
//
// Booking and cancelling run stored procedures (sp_book_preorder, sp_cancel_preorder) in a
// transaction, so the database, not this page, enforces slot capacity. If a slot fills up
// while the form is open, the server refuses and its message ("Slot is full") is shown.
import { useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import * as api from "../api";
import { Loaded, fmtDateTime, fmtTime, money, useApp, useLoad, useTitle } from "../ui";

/** Upcoming collection slots for a stall, with seats left. Full slots are greyed out. */
export function Slots() {
  const { id = "" } = useParams();
  const state = useLoad(() => api.getSlots(id), [id]);
  useTitle(state.data && `collection slots — ${state.data.stall.stall_name}`);
  return (
    <Loaded state={state}>
      {({ stall, slots }) => (
        <>
          <p className="kicker">{stall.centre_name} · pre-order</p>
          <h1>Collection slots — <Link to={`/stalls/${stall.stall_id}`}>{stall.stall_name}</Link></h1>
          <p className="lede">pick a slot, choose your dishes, skip the queue.</p>
          <table>
            <thead><tr><th>Opens</th><th>Closes</th><th>Capacity</th><th>Booked</th><th>Left</th><th><span className="sr">book</span></th></tr></thead>
            <tbody>
              {slots.map((sl) => (
                <tr key={sl.slot_id} className={sl.is_full ? "muted" : undefined}>
                  <td>{fmtDateTime(sl.opens_at)}</td><td>{fmtTime(sl.closes_at)}</td><td>{sl.capacity}</td><td>{sl.booked}</td><td>{sl.seats_left}</td>
                  <td>{sl.is_full ? "full" : <Link to={`/preorder/${sl.slot_id}`}>pre-order →</Link>}</td>
                </tr>
              ))}
              {!slots.length && <tr><td colSpan={6}>No upcoming slots for this stall.</td></tr>}
            </tbody>
          </table>
        </>
      )}
    </Loaded>
  );
}

/**
 * Order form for one slot: a quantity box per dish and a running total.
 * The total here is only a preview; the server works out the real amount from its own prices.
 */
export function Preorder() {
  const { slotId = "" } = useParams();
  const { user, run, flash } = useApp();
  const navigate = useNavigate();
  const state = useLoad(() => api.getSlot(slotId), [slotId]);
  const [qty, setQty] = useState<Record<number, number>>({}); // dish_id -> quantity
  const [busy, setBusy] = useState(false);
  useTitle(state.data && `pre-order — ${state.data.slot.stall_name}`);

  return (
    <Loaded state={state}>
      {({ slot, menu }) => {
        const total = menu.reduce((t, d) => t + (qty[d.dish_id] ?? 0) * Number(d.price), 0);
        const book = async (e: FormEvent) => {
          e.preventDefault();
          // Turn { 12: 2, 15: 0 } into [{ dish_id: 12, quantity: 2 }], dropping zeros.
          const items = Object.entries(qty).filter(([, q]) => q > 0).map(([dish_id, quantity]) => ({ dish_id: Number(dish_id), quantity }));
          if (!items.length) return flash("Choose at least one dish.", "error");
          setBusy(true);
          const r = await run(() => api.bookPreorder(slotId, items), (x) => `Pre-order #${x.preorder_id} booked.`);
          setBusy(false);
          if (r) navigate("/me/preorders");
        };
        return (
          <>
            <p className="kicker">pre-order</p>
            <h1>Pre-order at <Link to={`/stalls/${slot.stall_id}`}>{slot.stall_name}</Link></h1>
            <p>
              Collect {fmtDateTime(slot.opens_at)} – {fmtTime(slot.closes_at)} · {slot.seats_left} left
              {slot.is_full && <> · <strong className="closed">full</strong></>}
            </p>
            {!user && <p><Link to="/login" state={{ from: `/preorder/${slotId}` }}>Log in</Link> to book.</p>}
            <form onSubmit={book}>
              <table>
                <thead><tr><th>Dish</th><th>Price</th><th>Qty (0–20)</th></tr></thead>
                <tbody>
                  {menu.map((d) => (
                    <tr key={d.dish_id}>
                      <td>{d.name}</td>
                      <td>{money(d.price)}</td>
                      <td>
                        {/* Clamp typed values to a whole number from 0 to 20 (same limit as the server). */}
                        <input type="number" min={0} max={20} value={qty[d.dish_id] ?? 0} aria-label={`quantity of ${d.name}`}
                          onChange={(e) => setQty({ ...qty, [d.dish_id]: Math.max(0, Math.min(20, Math.floor(Number(e.target.value) || 0))) })} />
                      </td>
                    </tr>
                  ))}
                  {!menu.length && <tr><td colSpan={3}>Nothing available for pre-order right now.</td></tr>}
                </tbody>
                <tfoot><tr><td>Total</td><td colSpan={2}><strong>{money(total)}</strong></td></tr></tfoot>
              </table>
              <button disabled={busy || slot.is_full || !user}>book it</button>
            </form>
          </>
        );
      }}
    </Loaded>
  );
}

/**
 * The logged-in member's pre-orders, newest first. Pending and confirmed orders can be
 * cancelled; the list reloads afterwards so the new status comes from the database.
 * Visitors who are not logged in get a 401, which <Loaded> turns into a log-in link.
 */
export function MyPreorders() {
  useTitle("my pre-orders");
  const { run } = useApp();
  const state = useLoad(api.getMyPreorders, []);
  const cancel = async (id: number) => {
    if (confirm(`Cancel pre-order #${id}?`) && (await run(() => api.cancelPreorder(id), `Pre-order #${id} cancelled.`))) state.reload();
  };
  return (
    <>
      <p className="kicker">your orders</p>
      <h1>My pre-orders</h1>
      <Loaded state={state}>
        {({ preorders }) => (
          <table>
            <thead><tr><th>#</th><th>Stall</th><th>Collect</th><th>Items</th><th>Total</th><th>Status</th><th>Placed</th><th><span className="sr">actions</span></th></tr></thead>
            <tbody>
              {preorders.map((o) => (
                <tr key={o.preorder_id}>
                  <td>{o.preorder_id}</td>
                  <td><Link to={`/stalls/${o.stall_id}`}>{o.stall_name}</Link><br /><small>{o.centre_name}</small></td>
                  <td>{fmtDateTime(o.opens_at)} – {fmtTime(o.closes_at)}</td>
                  <td>{o.items.map((it, i) => <div key={i}>{it.quantity}× {it.name} <small>@ {money(it.unit_price)}</small></div>)}</td>
                  <td>{money(o.total_amount)}</td>
                  <td>{o.status}</td>
                  <td>{fmtDateTime(o.placed_at)}</td>
                  <td>{(o.status === "pending" || o.status === "confirmed") && <button type="button" onClick={() => cancel(o.preorder_id)}>cancel</button>}</td>
                </tr>
              ))}
              {!preorders.length && <tr><td colSpan={8}>No pre-orders yet. Find a stall and pick a collection slot.</td></tr>}
            </tbody>
          </table>
        )}
      </Loaded>
    </>
  );
}
