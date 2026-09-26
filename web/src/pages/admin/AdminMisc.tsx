// Other admin pages: the admin home, the shared dish list, centre closures, and the
// cross-database consistency check.
//
//   AdminIndex        "/admin"                       no API call (uses the logged-in user)
//   AdminDishes       "/admin/dishes"                GET/POST /api/admin/dishes, PATCH /api/admin/dishes/:id
//   AdminCentres      "/admin/centres"               GET /api/admin/centres
//   AdminClosures     "/admin/centres/:id/closures"  GET/POST /api/admin/centres/:id/closures
//   AdminConsistency  "/admin/consistency"           GET/POST /api/admin/consistency
//
// The API checks the admin role on every call; this page only hides links from other roles.
// After each write the page reloads its data from the server.
import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import * as api from "../../api";
import type { Dish } from "../../types";
import { Loaded, fmtDay, useApp, useLoad, useTitle } from "../../ui";

/** Small "admin" breadcrumb shown above each page title. */
const Kicker = () => <p className="kicker"><Link to="/admin">admin</Link></p>;

/** Admin home: a menu for admins, a hint for stall owners, a note for everyone else. */
export function AdminIndex() {
  useTitle("admin");
  const { user } = useApp();
  // Wait for /api/me before deciding what to show (undefined = still loading).
  if (user === undefined) return <p className="muted">loading…</p>;
  if (!user) return <p><Link to="/login" state={{ from: "/admin" }}>Log in</Link> to see this page.</p>;
  return (
    <>
      <p className="kicker">back office</p>
      <h1>Admin</h1>
      {user.role === "admin" ? (
        <ul className="plain">
          <li><Link to="/admin/stalls">Stalls</Link> — create, edit, deactivate, record grades, menus, slots</li>
          <li><Link to="/admin/dishes">Dishes</Link></li>
          <li><Link to="/admin/centres">Centres</Link> — closures</li>
          <li><Link to="/admin/consistency">Ratings &amp; reviews check</Link></li>
          <li><Link to="/insights/top">Insights</Link> — refresh the leaderboard</li>
        </ul>
      ) : user.role === "stall_owner" ? (
        <p>Stall owners: open your stall's collection slots at <code>/admin/stalls/&lt;stall number&gt;/slots</code> to add pickup times.</p>
      ) : (
        <p>This area is for HawkerHub staff.</p>
      )}
    </>
  );
}

// ---- dishes ----
/**
 * The shared dish list that every stall's menu picks from (prices live on each menu,
 * not here). Create a dish at the top; edit any dish inline in the table.
 */
export function AdminDishes() {
  useTitle("admin — dishes");
  const { run } = useApp();
  const state = useLoad(api.adminDishes, []);
  const [f, setF] = useState({ name: "", romanised_name: "", description: "" });
  const create = async (e: FormEvent) => {
    e.preventDefault();
    const r = await run(() => api.adminCreateDish({ name: f.name.trim(), romanised_name: f.romanised_name.trim() || null, description: f.description.trim() || null }), "Dish saved.");
    if (r) { setF({ name: "", romanised_name: "", description: "" }); state.reload(); }
  };
  return (
    <>
      <Kicker />
      <h1>Dishes</h1>
      <h2>New dish</h2>
      <form onSubmit={create}>
        <label>Name <input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} required maxLength={120} /></label>
        <label>Romanised name <input value={f.romanised_name} onChange={(e) => setF({ ...f, romanised_name: e.target.value })} maxLength={120} /></label>
        <label>Description <input value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} maxLength={255} /></label>
        <button>create</button>
      </form>
      <Loaded state={state}>
        {({ dishes }) => (
          <table>
            <thead><tr><th>#</th><th>Name</th><th>Romanised</th><th>Description</th><th><span className="sr">save</span></th></tr></thead>
            {/* Keying on the whole dish makes a row remount (and refill its inputs) when its saved values change. */}
            <tbody>{dishes.map((d) => <DishRow key={JSON.stringify(d)} d={d} onSaved={state.reload} />)}</tbody>
          </table>
        )}
      </Loaded>
    </>
  );
}

/** One editable dish. Blank optional fields are saved as null (no value), not as "". */
function DishRow({ d, onSaved }: { d: Dish; onSaved: () => void }) {
  const { run } = useApp();
  const [f, setF] = useState({ name: d.name, romanised_name: d.romanised_name ?? "", description: d.description ?? "" });
  const save = async () => {
    if (!f.name.trim()) return; // a dish must keep a name
    const ok = await run(() => api.adminUpdateDish(d.dish_id, { name: f.name.trim(), romanised_name: f.romanised_name.trim() || null, description: f.description.trim() || null }), "Dish saved.");
    if (ok) onSaved();
  };
  return (
    <tr>
      <td>{d.dish_id}</td>
      <td><input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} aria-label={`name of dish ${d.dish_id}`} required /></td>
      <td><input value={f.romanised_name} onChange={(e) => setF({ ...f, romanised_name: e.target.value })} aria-label={`romanised name of dish ${d.dish_id}`} /></td>
      <td><input value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} aria-label={`description of dish ${d.dish_id}`} size={40} /></td>
      <td><button type="button" onClick={save}>save</button></td>
    </tr>
  );
}

// ---- centres & closures ----
/** Every centre with today's status and a link to manage its closures. */
export function AdminCentres() {
  useTitle("admin — centres");
  const state = useLoad(api.adminCentres, []);
  return (
    <>
      <Kicker />
      <h1>Centres</h1>
      <Loaded state={state}>
        {({ centres }) => (
          <table>
            <thead><tr><th>Centre</th><th>Status today</th><th>Next closure</th><th><span className="sr">closures</span></th></tr></thead>
            <tbody>
              {centres.map((c) => (
                <tr key={c.centre_id}>
                  <td><Link to={`/centres/${c.centre_id}`}>{c.name}</Link></td>
                  <td className={c.status}>{c.status}</td>
                  <td>{c.next_closure_on ? fmtDay(c.next_closure_on) : "–"}</td>
                  <td><Link to={`/admin/centres/${c.centre_id}/closures`}>closures</Link></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Loaded>
    </>
  );
}

/**
 * Schedule a closure (e.g. cleaning) for one centre and list existing ones. Overlapping
 * closures are refused by sp_add_closure and its message is shown as a toast. After a
 * successful add, the remarks box clears but the dates stay, handy for similar entries.
 */
export function AdminClosures() {
  const { id = "" } = useParams();
  const { run } = useApp();
  const state = useLoad(() => api.adminClosures(id), [id]);
  const [f, setF] = useState({ starts_on: "", ends_on: "", reason: "cleaning", remarks: "" });
  useTitle(state.data && `admin — closures of ${state.data.centre.name}`);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const r = await run(() => api.adminAddClosure(id, { ...f, remarks: f.remarks.trim() || undefined }), (x) => `Closure #${x.closure_id} added.`);
    if (r) { setF({ ...f, remarks: "" }); state.reload(); }
  };
  return (
    <>
      <p className="kicker"><Link to="/admin">admin</Link> · <Link to="/admin/centres">centres</Link></p>
      <Loaded state={state}>
        {({ centre, closures }) => (
          <>
            <h1>Closures — {centre.name}</h1>
            <form onSubmit={submit}>
              <label>Starts on <input type="date" value={f.starts_on} onChange={(e) => setF({ ...f, starts_on: e.target.value })} required /></label>
              <label>Reopens on <input type="date" value={f.ends_on} onChange={(e) => setF({ ...f, ends_on: e.target.value })} required /></label>
              <label>Reason{" "}
                <select value={f.reason} onChange={(e) => setF({ ...f, reason: e.target.value })}>
                  {["cleaning", "repairs", "works", "others"].map((r) => <option key={r}>{r}</option>)}
                </select>
              </label>
              <label>Remarks <input value={f.remarks} onChange={(e) => setF({ ...f, remarks: e.target.value })} maxLength={255} /></label>
              <button>add closure</button>
            </form>
            <table>
              <thead><tr><th>#</th><th>From</th><th>Reopens</th><th>Reason</th><th>Remarks</th></tr></thead>
              <tbody>
                {closures.map((c, i) => (
                  <tr key={c.closure_id ?? i}><td>{c.closure_id}</td><td>{fmtDay(c.starts_on)}</td><td>{fmtDay(c.ends_on)}</td><td>{c.reason}</td><td>{c.remarks ?? ""}</td></tr>
                ))}
                {!closures.length && <tr><td colSpan={5}>No closures on record.</td></tr>}
              </tbody>
            </table>
          </>
        )}
      </Loaded>
    </>
  );
}

// ---- ratings & reviews check ----
/**
 * Cross-database consistency check. A review is split across two stores: the score is a
 * MariaDB row and the text is a MongoDB document, linked by id. If a write fails halfway
 * one side can be left without the other (an "orphan"). This page lists both kinds, and
 * "repair" unlinks orphan ratings and deletes orphan reviews, then reloads the report.
 */
export function AdminConsistency() {
  useTitle("admin — ratings & reviews check");
  const { run } = useApp();
  const state = useLoad(api.adminConsistency, []);
  const repair = async () => {
    if (!confirm("Remove orphaned reviews and unlink ratings whose review text is missing?")) return;
    const r = await run(api.adminRepair, (x) => `Repaired: ${x.mongo_deleted} orphaned reviews removed, ${x.sql_cleared} ratings unlinked.`);
    if (r) state.reload();
  };
  return (
    <>
      <Kicker />
      <h1>Ratings &amp; reviews check</h1>
      <Loaded state={state}>
        {(d) => (
          <>
            <p>Checked {d.checked_sql} ratings and {d.checked_mongo} reviews.</p>
            <p><button type="button" onClick={repair} disabled={!d.sql_orphans.length && !d.mongo_orphans.length}>repair</button></p>
            <h2>Ratings whose review text is missing — {d.sql_orphans.length}</h2>
            <table>
              <thead><tr><th>Rating #</th><th>User #</th><th>Stall</th><th>Review ref</th></tr></thead>
              <tbody>
                {d.sql_orphans.map((r) => (
                  <tr key={r.rating_id}><td>{r.rating_id}</td><td>{r.user_id}</td><td><Link to={`/stalls/${r.stall_id}`}>{r.stall_id}</Link></td><td><code>{r.review_doc_id}</code></td></tr>
                ))}
                {!d.sql_orphans.length && <tr><td colSpan={4}>none</td></tr>}
              </tbody>
            </table>
            <h2>Reviews with no matching rating — {d.mongo_orphans.length}</h2>
            <table>
              <thead><tr><th>Review ref</th><th>User #</th><th>Stall</th><th>Rating #</th></tr></thead>
              <tbody>
                {d.mongo_orphans.map((r) => (
                  <tr key={r._id}><td><code>{r._id}</code></td><td>{r.user_id}</td><td><Link to={`/stalls/${r.stall_id}`}>{r.stall_id}</Link></td><td>{r.rating_ref ?? "–"}</td></tr>
                ))}
                {!d.mongo_orphans.length && <tr><td colSpan={4}>none</td></tr>}
              </tbody>
            </table>
          </>
        )}
      </Loaded>
    </>
  );
}
