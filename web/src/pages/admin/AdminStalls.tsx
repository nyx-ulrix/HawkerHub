// Admin pages for stalls: list and filter, create and edit, record hygiene grades,
// manage a stall's menu, and add pre-order collection slots.
//
//   AdminStalls     "/admin/stalls"             GET /api/admin/stalls?q=, POST .../:id/deactivate
//   AdminStallForm  "/admin/stalls/new", "/:id" GET/POST/PATCH /api/admin/stalls[/:id], POST .../:id/grade
//   AdminMenu       "/admin/stalls/:id/menu"    GET .../:id/menu, PUT/DELETE .../:id/menu/:dish_id
//   AdminSlots      "/admin/stalls/:id/slots"   GET/POST .../:id/slots (admins and stall owners)
//
// Only admins (and stall owners, for slots) may use these; the API checks the role and
// answers 401/403 otherwise. Rules such as "no overlapping slots" or "demerits 0-24" are
// enforced by stored procedures and CHECK constraints; the form limits here are for convenience.
// After each save the page reloads its data from the server.
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import * as api from "../../api";
import type { AdminStall, Cuisine, Grade, MenuItem, StallInput } from "../../types";
import { Loaded, fmtDateTime, fmtDay, money, useApp, useLoad, useTitle } from "../../ui";

// Allowed trade types. Copied from TRADE_TYPES in app/admin.py because the API does not serve the list.
const TRADE_TYPES = ["cooked_food", "market_produce", "lock_up", "other"];
const GRADES: Grade[] = ["A", "B", "C", "D"];

/** All stalls (active and inactive) with a name filter kept in ?q=, and quick links to edit each one. */
export function AdminStalls() {
  useTitle("admin — stalls");
  const { run } = useApp();
  const [params, setParams] = useSearchParams();
  const q = params.get("q") ?? "";
  const [text, setText] = useState(q); // what is typed; `q` is the applied filter from the URL
  useEffect(() => { setText(q); }, [q]);
  const state = useLoad(() => api.adminStalls(q), [q]);
  // Deactivate is a soft delete: the stall stays in the database (reviews and history keep
  // their links) but is marked inactive. The list reloads to show the new status.
  const deactivate = async (id: number, name: string) => {
    if (confirm(`Deactivate ${name}?`) && (await run(() => api.adminDeactivate(id), "Stall deactivated."))) state.reload();
  };
  return (
    <>
      <p className="kicker"><Link to="/admin">admin</Link></p>
      <h1>Stalls</h1>
      <form className="search" role="search" onSubmit={(e) => { e.preventDefault(); setParams(text.trim() ? { q: text.trim() } : {}); }}>
        <label>Name contains <input value={text} onChange={(e) => setText(e.target.value)} placeholder="name contains…" /></label>{" "}
        <button>filter</button> <Link to="/admin/stalls/new">+ new stall</Link>
      </form>
      <Loaded state={state}>
        {({ stalls }) => (
          <table>
            <thead><tr><th>#</th><th>Name</th><th>Unit</th><th>Centre</th><th>Cuisine</th><th>Grade</th><th>Active</th><th><span className="sr">actions</span></th></tr></thead>
            <tbody>
              {stalls.map((s) => (
                <tr key={s.stall_id} className={s.is_active ? undefined : "muted"}>
                  <td>{s.stall_id}</td>
                  <td><Link to={`/stalls/${s.stall_id}`}>{s.name}</Link></td>
                  <td>{s.unit_number}</td><td>{s.centre_name}</td><td>{s.cuisine_name ?? ""}</td>
                  <td>{s.hygiene_grade ?? "–"}</td><td>{s.is_active ? "yes" : "no"}</td>
                  <td className="actions">
                    <Link to={`/admin/stalls/${s.stall_id}`}>edit</Link> · <Link to={`/admin/stalls/${s.stall_id}/menu`}>menu</Link> ·{" "}
                    <Link to={`/admin/stalls/${s.stall_id}/slots`}>slots</Link>
                    {s.is_active && <> · <button type="button" onClick={() => deactivate(s.stall_id, s.name)}>deactivate</button></>}
                  </td>
                </tr>
              ))}
              {!stalls.length && <tr><td colSpan={8}>No stalls match.</td></tr>}
            </tbody>
          </table>
        )}
      </Loaded>
    </>
  );
}

/** What the stall form needs: the stall (null when creating), plus the centre and cuisine dropdown options. */
type FormData = { stall: AdminStall | null; centres: { centre_id: number; name: string }[]; cuisines: Cuisine[]; grades?: { awarded_on: string; hygiene_grade: Grade; demerit_points: number; recorded_at?: string }[] };

/**
 * One page for both "new stall" (/admin/stalls/new, no :id) and "edit stall"
 * (/admin/stalls/:id, which also shows the grade section and a deactivate button).
 */
export function AdminStallForm() {
  const { id } = useParams();
  const state = useLoad<FormData>(async () => {
    if (id) return api.adminStall(id);
    // New stall: nothing to load, but the dropdowns still need centres and cuisines.
    // Fetch both at the same time with Promise.all.
    const [c, m] = await Promise.all([api.getCentres(), api.getMeta()]);
    return { stall: null, centres: c.centres, cuisines: m.cuisines };
  }, [id]);
  useTitle(`admin — ${state.data?.stall?.name ?? "new stall"}`);
  return (
    <>
      <p className="kicker"><Link to="/admin">admin</Link> · <Link to="/admin/stalls">stalls</Link></p>
      <Loaded state={state}>
        {(d) => (
          <>
            <h1>{d.stall?.name ?? "New stall"}</h1>
            {/* Keyed on the saved stall: after a save and reload, the form remounts with the fresh values. */}
            <StallFields key={d.stall ? JSON.stringify(d.stall) : "new"} d={d} onSaved={state.reload} />
            {d.stall && id && <GradeSection id={id} stall={d.stall} grades={d.grades} onSaved={state.reload} />}
          </>
        )}
      </Loaded>
    </>
  );
}

/**
 * The stall's editable fields. Creating POSTs and then opens the new stall's edit page;
 * editing PATCHes and reloads. Inputs hold strings; they are converted to numbers or null
 * (for "none" / blank) only when the form is submitted.
 */
function StallFields({ d, onSaved }: { d: FormData; onSaved: () => void }) {
  const { run } = useApp();
  const navigate = useNavigate();
  const s = d.stall;
  // Start from the saved stall, or sensible defaults for a new one (first centre, active).
  const [f, setF] = useState({
    name: s?.name ?? "", unit_number: s?.unit_number ?? "", centre_id: String(s?.centre_id ?? d.centres[0]?.centre_id ?? ""),
    cuisine_id: s?.cuisine_id ? String(s.cuisine_id) : "", trade_type: s?.trade_type ?? "",
    monthly_rental: s?.monthly_rental !== null && s?.monthly_rental !== undefined ? String(s.monthly_rental) : "", is_active: s ? s.is_active : true,
  });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body: StallInput = {
      name: f.name.trim(), unit_number: f.unit_number.trim(), centre_id: Number(f.centre_id),
      cuisine_id: f.cuisine_id ? Number(f.cuisine_id) : null, trade_type: f.trade_type || null,
      monthly_rental: f.monthly_rental ? Number(f.monthly_rental) : null, is_active: f.is_active,
    };
    if (s) {
      if (await run(() => api.adminUpdateStall(String(s.stall_id), body), "Stall updated.")) onSaved();
    } else {
      const r = await run(() => api.adminCreateStall(body), "Stall created.");
      if (r) navigate(`/admin/stalls/${r.stall_id}`);
    }
  };
  const deactivate = async () => {
    if (s && confirm(`Deactivate ${s.name}?`) && (await run(() => api.adminDeactivate(s.stall_id), "Stall deactivated."))) onSaved();
  };
  return (
    <form onSubmit={submit}>
      <label>Name <input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} required maxLength={150} /></label>
      <label>Unit number <input value={f.unit_number} onChange={(e) => setF({ ...f, unit_number: e.target.value })} required maxLength={20} /></label>
      <label>Centre{" "}
        <select value={f.centre_id} onChange={(e) => setF({ ...f, centre_id: e.target.value })}>
          {d.centres.map((c) => <option key={c.centre_id} value={c.centre_id}>{c.name}</option>)}
        </select>
      </label>
      <label>Cuisine{" "}
        <select value={f.cuisine_id} onChange={(e) => setF({ ...f, cuisine_id: e.target.value })}>
          <option value="">none</option>
          {d.cuisines.map((c) => <option key={c.cuisine_id} value={c.cuisine_id}>{c.breadcrumb || c.name}</option>)}
        </select>
      </label>
      <label>Trade type{" "}
        <select value={f.trade_type} onChange={(e) => setF({ ...f, trade_type: e.target.value })}>
          <option value="">none</option>
          {TRADE_TYPES.map((t) => <option key={t} value={t}>{t.replace("_", " ")}</option>)}
        </select>
      </label>
      <label>Monthly rental <input type="number" step="0.01" min="0" value={f.monthly_rental} onChange={(e) => setF({ ...f, monthly_rental: e.target.value })} /></label>
      <label><input type="checkbox" checked={f.is_active} onChange={(e) => setF({ ...f, is_active: e.target.checked })} /> active</label>
      <button>save</button>{" "}
      {s?.is_active && <button type="button" onClick={deactivate}>deactivate</button>}
    </form>
  );
}

/**
 * Record a new NEA hygiene grade (POST .../grade, stored procedure sp_record_grade). The
 * procedure updates the stall's current grade and appends a row to stall_grade_history in
 * one transaction. The history is listed below the form.
 */
function GradeSection({ id, stall, grades, onSaved }: { id: string; stall: AdminStall; grades: FormData["grades"]; onSaved: () => void }) {
  const { run } = useApp();
  const [g, setG] = useState({ hygiene_grade: "A" as Grade, demerit_points: "0", awarded_on: "" });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const ok = await run(() => api.adminRecordGrade(id, { hygiene_grade: g.hygiene_grade, demerit_points: Number(g.demerit_points), awarded_on: g.awarded_on }), "Grade recorded.");
    if (ok) onSaved();
  };
  return (
    <>
      <h2>Record hygiene grade</h2>
      <p>
        Current: {stall.hygiene_grade ?? "–"}{stall.demerit_points !== null && `, ${stall.demerit_points} demerits`}
        {stall.grade_awarded_on && `, awarded ${fmtDay(stall.grade_awarded_on)}`}
      </p>
      <form onSubmit={submit}>
        <label>Grade{" "}
          <select value={g.hygiene_grade} onChange={(e) => setG({ ...g, hygiene_grade: e.target.value as Grade })}>
            {GRADES.map((x) => <option key={x}>{x}</option>)}
          </select>
        </label>
        <label>Demerit points (0–24) <input type="number" min={0} max={24} value={g.demerit_points} onChange={(e) => setG({ ...g, demerit_points: e.target.value })} required /></label>
        <label>Awarded on <input type="date" value={g.awarded_on} onChange={(e) => setG({ ...g, awarded_on: e.target.value })} required /></label>
        <button>record</button>
      </form>
      {grades && grades.length > 0 && (
        <table>
          <thead><tr><th>Awarded</th><th>Grade</th><th>Demerits</th><th>Recorded</th></tr></thead>
          <tbody>
            {grades.map((x, i) => <tr key={i}><td>{fmtDay(x.awarded_on)}</td><td>{x.hygiene_grade}</td><td>{x.demerit_points}</td><td>{fmtDateTime(x.recorded_at)}</td></tr>)}
          </tbody>
        </table>
      )}
      <p>
        <Link to={`/admin/stalls/${id}/menu`}>Menu</Link> · <Link to={`/admin/stalls/${id}/slots`}>Slots</Link> · <Link to={`/stalls/${id}`}>Public page</Link>
      </p>
    </>
  );
}

// ---- menu ----
/**
 * A stall's menu: edit price / signature / available per row, remove rows, or add a dish
 * from the shared dish list. Adding a dish that is already on the menu just updates it (upsert).
 */
export function AdminMenu() {
  const { id = "" } = useParams();
  const { run } = useApp();
  const state = useLoad(() => api.adminMenu(id), [id]);
  const [add, setAdd] = useState({ dish_id: "", price: "", is_signature: false, is_available: true });
  useTitle(state.data && `admin — menu of ${state.data.stall.name}`);
  return (
    <>
      <p className="kicker"><Link to="/admin">admin</Link> · <Link to="/admin/stalls">stalls</Link></p>
      <Loaded state={state}>
        {({ stall, menu, dishes }) => {
          const addDish = async (e: FormEvent) => {
            e.preventDefault();
            const dishId = Number(add.dish_id || dishes[0]?.dish_id);
            const ok = await run(() => api.adminSaveMenuItem(id, dishId, { price: Number(add.price), is_signature: add.is_signature, is_available: add.is_available }), "Menu updated.");
            if (ok) { setAdd({ ...add, price: "" }); state.reload(); }
          };
          return (
            <>
              <h1>Menu — {stall.name}</h1>
              <table>
                <thead><tr><th>Dish</th><th>Price</th><th>Signature</th><th>Available</th><th><span className="sr">actions</span></th></tr></thead>
                <tbody>
                  {/* The key includes the saved values, so each row resets its inputs after a reload. */}
                  {menu.map((m) => <MenuRow key={`${m.dish_id}-${m.price}-${m.is_signature}-${m.is_available}`} id={id} m={m} onChange={state.reload} />)}
                  {!menu.length && <tr><td colSpan={5}>No dishes on this menu yet.</td></tr>}
                </tbody>
              </table>
              <h2>Add a dish to the menu</h2>
              <form onSubmit={addDish}>
                <label>Dish{" "}
                  <select value={add.dish_id || String(dishes[0]?.dish_id ?? "")} onChange={(e) => setAdd({ ...add, dish_id: e.target.value })}>
                    {dishes.map((x) => <option key={x.dish_id} value={x.dish_id}>{x.name}</option>)}
                  </select>
                </label>
                <label>Price <input type="number" step="0.01" min="0.01" max="999.99" value={add.price} onChange={(e) => setAdd({ ...add, price: e.target.value })} required /></label>
                <label><input type="checkbox" checked={add.is_signature} onChange={(e) => setAdd({ ...add, is_signature: e.target.checked })} /> signature</label>
                <label><input type="checkbox" checked={add.is_available} onChange={(e) => setAdd({ ...add, is_available: e.target.checked })} /> available</label>
                <button>add</button>
              </form>
              <p><Link to={`/admin/stalls/${id}`}>← stall</Link></p>
            </>
          );
        }}
      </Loaded>
    </>
  );
}

/** One editable menu row. Changes stay local until "save" is clicked. */
function MenuRow({ id, m, onChange }: { id: string; m: MenuItem; onChange: () => void }) {
  const { run } = useApp();
  const [price, setPrice] = useState(String(m.price));
  const [sig, setSig] = useState(m.is_signature);
  const [avail, setAvail] = useState(m.is_available);
  const save = async () => {
    if (await run(() => api.adminSaveMenuItem(id, m.dish_id, { price: Number(price), is_signature: sig, is_available: avail }), `${m.name} saved.`)) onChange();
  };
  const remove = async () => {
    if (confirm(`Remove ${m.name} from the menu?`) && (await run(() => api.adminRemoveMenuItem(id, m.dish_id), `${m.name} removed.`))) onChange();
  };
  return (
    <tr>
      <td>{m.name} <small>{money(m.price)}</small></td>
      <td><input type="number" step="0.01" min="0.01" max="999.99" value={price} onChange={(e) => setPrice(e.target.value)} aria-label={`price of ${m.name}`} /></td>
      <td><input type="checkbox" checked={sig} onChange={(e) => setSig(e.target.checked)} aria-label={`${m.name} is a signature dish`} /></td>
      <td><input type="checkbox" checked={avail} onChange={(e) => setAvail(e.target.checked)} aria-label={`${m.name} is available`} /></td>
      <td className="actions"><button type="button" onClick={save}>save</button> <button type="button" onClick={remove}>remove</button></td>
    </tr>
  );
}

// ---- slots (admin and stall owners) ----
/**
 * Add collection slots and list past and upcoming ones. The datetime-local inputs send
 * times with no time zone, which the API reads as Singapore time. Overlapping slots are
 * rejected by sp_add_slot, and its error message is shown as a toast.
 */
export function AdminSlots() {
  const { id = "" } = useParams();
  const { run } = useApp();
  const state = useLoad(() => api.adminSlots(id), [id]);
  const [f, setF] = useState({ opens_at: "", closes_at: "", capacity: "8" });
  useTitle("admin — collection slots");
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const r = await run(() => api.adminAddSlot(id, { opens_at: f.opens_at, closes_at: f.closes_at, capacity: Number(f.capacity) }), (x) => `Slot #${x.slot_id} added.`);
    if (r) state.reload();
  };
  return (
    <>
      <p className="kicker"><Link to="/admin">admin</Link> · <Link to={`/stalls/${id}`}>stall page</Link></p>
      <h1>Collection slots</h1>
      <form onSubmit={submit}>
        <label>Opens <input type="datetime-local" value={f.opens_at} onChange={(e) => setF({ ...f, opens_at: e.target.value })} required /></label>
        <label>Closes <input type="datetime-local" value={f.closes_at} onChange={(e) => setF({ ...f, closes_at: e.target.value })} required /></label>
        <label>Capacity <input type="number" min={1} value={f.capacity} onChange={(e) => setF({ ...f, capacity: e.target.value })} required /></label>
        <button>add slot</button>
      </form>
      <Loaded state={state}>
        {({ slots }) => (
          <table>
            <thead><tr><th>#</th><th>Opens</th><th>Closes</th><th>Capacity</th><th>Booked</th><th>Upcoming</th></tr></thead>
            <tbody>
              {slots.map((s) => (
                <tr key={s.slot_id} className={s.is_future ? undefined : "muted"}>
                  <td>{s.slot_id}</td><td>{fmtDateTime(s.opens_at)}</td><td>{fmtDateTime(s.closes_at)}</td><td>{s.capacity}</td><td>{s.booked}</td><td>{s.is_future ? "yes" : ""}</td>
                </tr>
              ))}
              {!slots.length && <tr><td colSpan={6}>No slots yet.</td></tr>}
            </tbody>
          </table>
        )}
      </Loaded>
    </>
  );
}
