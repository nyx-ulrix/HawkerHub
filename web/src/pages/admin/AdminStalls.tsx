// Admin stall pages: list, create/edit, hygiene grades, menu and collection slots.
// The API checks roles and enforces the real rules; form limits are for convenience.
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import * as api from "../../api";
import type { AdminStall, AdminStallDetail, Grade, MenuItem, StallInput } from "../../types";
import { Loaded, fmtDateTime, fmtDay, money, useApp, useForm, useLoad, useTitle } from "../../ui";
import { Kicker } from "./AdminMisc";

// Copy of TRADE_TYPES in the API, which does not serve the list.
const TRADE_TYPES = ["cooked_food", "market_produce", "lock_up", "other"];
const GRADES: Grade[] = ["A", "B", "C", "D"];

/** All stalls with a name filter kept in ?q=. */
export function AdminStalls() {
  useTitle("admin — stalls");
  const { run } = useApp();
  const [params, setParams] = useSearchParams();
  const q = params.get("q") ?? "";
  const [text, setText] = useState(q); // what is typed; `q` is the applied filter from the URL
  useEffect(() => { setText(q); }, [q]);
  const state = useLoad(() => api.adminStalls(q), [q]);
  // Why not a real DELETE: ratings, grade history and pre-orders reference the stall by foreign key, and
  // that history should survive the stall closing.
  // Soft delete: the stall is only marked inactive.
  const deactivate = async (id: number, name: string) => {
    if (confirm(`Deactivate ${name}?`) && (await run(() => api.adminDeactivate(id), "Stall deactivated."))) state.reload();
  };
  return (
    <>
      <Kicker />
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

/** The stall form's data; `stall` is null when creating. */
type FormData = Omit<AdminStallDetail, "stall"> & { stall: AdminStall | null };

/** "New stall" (no :id) and "edit stall" (with grades and deactivate). */
// One component for both routes: with :id it loads the stall (and its grade history) for editing,
// without it it loads only the lists the dropdowns need.
export function AdminStallForm() {
  const { id } = useParams();
  const state = useLoad<FormData>(async () => {
    if (id) return api.adminStall(id);
    // New stall: the dropdowns still need centres and cuisines.
    const [c, m] = await Promise.all([api.getCentres(), api.getMeta()]);
    return { stall: null, centres: c.centres, cuisines: m.cuisines };
  }, [id]);
  useTitle(`admin — ${state.data?.stall?.name ?? "new stall"}`);
  return (
    <>
      <Kicker> · <Link to="/admin/stalls">stalls</Link></Kicker>
      <Loaded state={state}>
        {(d) => (
          <>
            <h1>{d.stall?.name ?? "New stall"}</h1>
            {/* keyed on the saved stall so a reload refills the form */}
            <StallFields key={d.stall ? JSON.stringify(d.stall) : "new"} d={d} onSaved={state.reload} />
            {d.stall && id && <GradeSection id={id} stall={d.stall} grades={d.grades} onSaved={state.reload} />}
          </>
        )}
      </Loaded>
    </>
  );
}

/** Stall fields. Inputs hold strings; blanks become null on submit. Creating opens the new stall. */
function StallFields({ d, onSaved }: { d: FormData; onSaved: () => void }) {
  const { run } = useApp();
  const navigate = useNavigate();
  const s = d.stall;
  // New stall defaults: first centre, active.
  const [f, setF, bind] = useForm({
    name: s?.name ?? "", unit_number: s?.unit_number ?? "", centre_id: String(s?.centre_id ?? d.centres[0]?.centre_id ?? ""),
    cuisine_id: String(s?.cuisine_id || ""), trade_type: s?.trade_type ?? "",
    monthly_rental: String(s?.monthly_rental ?? ""), is_active: s?.is_active ?? true,
  });
  // Strings from the inputs are turned into the API's types here; empty optional fields become null so the
  // database column is cleared rather than set to "" or 0. The admin edits also rebuild the stall's
  // MongoDB profile on the server, so the public page shows the change straight away.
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
      <label>Name <input {...bind("name")} required maxLength={150} /></label>
      <label>Unit number <input {...bind("unit_number")} required maxLength={20} /></label>
      <label>Centre{" "}
        <select {...bind("centre_id")}>
          {d.centres.map((c) => <option key={c.centre_id} value={c.centre_id}>{c.name}</option>)}
        </select>
      </label>
      <label>Cuisine{" "}
        <select {...bind("cuisine_id")}>
          <option value="">none</option>
          {d.cuisines.map((c) => <option key={c.cuisine_id} value={c.cuisine_id}>{c.breadcrumb || c.name}</option>)}
        </select>
      </label>
      <label>Trade type{" "}
        <select {...bind("trade_type")}>
          <option value="">none</option>
          {TRADE_TYPES.map((t) => <option key={t} value={t}>{t.replace("_", " ")}</option>)}
        </select>
      </label>
      <label>Monthly rental <input type="number" step="0.01" min="0" {...bind("monthly_rental")} /></label>
      <label><input type="checkbox" checked={f.is_active} onChange={(e) => setF({ ...f, is_active: e.target.checked })} /> active</label>
      <button>save</button>{" "}
      {s?.is_active && <button type="button" onClick={deactivate}>deactivate</button>}
    </form>
  );
}

/** Record a new NEA hygiene grade and list the grade history. */
// sp_record_grade updates the stall row's cached current grade and appends to stall_grade_history in one
// transaction, so the two never disagree. It refuses a grade dated before the one already recorded,
// because the cached "current" grade must always be the newest.
function GradeSection({ id, stall, grades, onSaved }: { id: string; stall: AdminStall; grades: FormData["grades"]; onSaved: () => void }) {
  const { run } = useApp();
  const [g, , bind] = useForm({ hygiene_grade: "A" as Grade, demerit_points: "0", awarded_on: "" });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (await run(() => api.adminRecordGrade(id, { ...g, demerit_points: Number(g.demerit_points) }), "Grade recorded.")) onSaved();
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
          <select {...bind("hygiene_grade")}>
            {GRADES.map((x) => <option key={x}>{x}</option>)}
          </select>
        </label>
        <label>Demerit points (0–24) <input type="number" min={0} max={24} {...bind("demerit_points")} required /></label>
        <label>Awarded on <input type="date" {...bind("awarded_on")} required /></label>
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
/** A stall's menu: edit or remove rows, or add a dish (re-adding one updates it). */
// A menu row is stall_dish: the (stall, dish) pair with this stall's price. Saving is an upsert, so adding a
// dish that is already on the menu updates it. Removing one is refused (foreign key error 1451, shown as a
// toast) while a pre-order item still points at it through preorder_item's composite foreign key.
export function AdminMenu() {
  const { id = "" } = useParams();
  const { run } = useApp();
  const state = useLoad(() => api.adminMenu(id), [id]);
  const [add, setAdd, bind] = useForm({ dish_id: "", price: "", is_signature: false, is_available: true });
  useTitle(state.data && `admin — menu of ${state.data.stall.name}`);
  return (
    <>
      <Kicker> · <Link to="/admin/stalls">stalls</Link></Kicker>
      <Loaded state={state}>
        {({ stall, menu, dishes }) => {
          const addDish = async (e: FormEvent) => {
            e.preventDefault();
            const dishId = Number(add.dish_id || dishes[0]?.dish_id); // nothing picked = first option
            const ok = await run(() => api.adminSaveMenuItem(id, dishId, { price: Number(add.price), is_signature: add.is_signature, is_available: add.is_available }), "Menu updated.");
            if (ok) { setAdd({ ...add, price: "" }); state.reload(); }
          };
          return (
            <>
              <h1>Menu — {stall.name}</h1>
              <table>
                <thead><tr><th>Dish</th><th>Price</th><th>Signature</th><th>Available</th><th><span className="sr">actions</span></th></tr></thead>
                <tbody>
                  {/* key includes saved values so rows reset after a reload */}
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
                <label>Price <input type="number" step="0.01" min="0.01" max="999.99" {...bind("price")} required /></label>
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

/** One editable menu row; changes stay local until "save". */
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
/** Add and list collection slots. Times have no zone; the API reads them as Singapore time. */
// Open to admins and stall owners (role_required on the server). sp_add_slot locks the stall row and
// refuses a window that overlaps an existing slot, so two admins adding slots at once can't double up.
// datetime-local gives no time zone; the API reads the value as Singapore time.
export function AdminSlots() {
  const { id = "" } = useParams();
  const { run } = useApp();
  const state = useLoad(() => api.adminSlots(id), [id]);
  const [f, , bind] = useForm({ opens_at: "", closes_at: "", capacity: "8" });
  useTitle("admin — collection slots");
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (await run(() => api.adminAddSlot(id, { ...f, capacity: Number(f.capacity) }), (x) => `Slot #${x.slot_id} added.`)) state.reload();
  };
  return (
    <>
      <Kicker> · <Link to={`/stalls/${id}`}>stall page</Link></Kicker>
      <h1>Collection slots</h1>
      <form onSubmit={submit}>
        <label>Opens <input type="datetime-local" {...bind("opens_at")} required /></label>
        <label>Closes <input type="datetime-local" {...bind("closes_at")} required /></label>
        <label>Capacity <input type="number" min={1} {...bind("capacity")} required /></label>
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
