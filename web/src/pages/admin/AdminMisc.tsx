// Admin home, dishes, centre closures and the ratings/reviews check. The API checks roles.
import { type FormEvent, type ReactNode } from "react";
import { Link, useParams } from "react-router-dom";
import * as api from "../../api";
import type { Dish } from "../../types";
import { Loaded, fmtDay, useApp, useForm, useLoad, useTitle } from "../../ui";

/** "admin" breadcrumb above each page title, plus any extra links. */
export const Kicker = ({ children }: { children?: ReactNode }) => <p className="kicker"><Link to="/admin">admin</Link>{children}</p>;

/** Admin home: a menu for admins, a hint for stall owners, a note for everyone else. */
// This page needs no API call, so it reads the role from the app context. The role only picks which
// links to show; each linked page's API calls are where access is actually checked.
export function AdminIndex() {
  useTitle("admin");
  const { user } = useApp();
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
const NO_DISH = { name: "", romanised_name: "", description: "" };
// Blank optional fields are saved as null.
const toDish = (f: typeof NO_DISH) => ({ name: f.name.trim(), romanised_name: f.romanised_name.trim() || null, description: f.description.trim() || null });

/** The shared dish list that stall menus pick from; edit any dish inline. */
export function AdminDishes() {
  useTitle("admin — dishes");
  const { run } = useApp();
  const state = useLoad(api.adminDishes, []);
  const [f, setF, bind] = useForm(NO_DISH);
  const create = async (e: FormEvent) => {
    e.preventDefault();
    if (await run(() => api.adminCreateDish(toDish(f)), "Dish saved.")) { setF(NO_DISH); state.reload(); }
  };
  return (
    <>
      <Kicker />
      <h1>Dishes</h1>
      <h2>New dish</h2>
      <form onSubmit={create}>
        <label>Name <input {...bind("name")} required maxLength={120} /></label>
        <label>Romanised name <input {...bind("romanised_name")} maxLength={120} /></label>
        <label>Description <input {...bind("description")} maxLength={255} /></label>
        <button>create</button>
      </form>
      <Loaded state={state}>
        {({ dishes }) => (
          <table>
            <thead><tr><th>#</th><th>Name</th><th>Romanised</th><th>Description</th><th><span className="sr">save</span></th></tr></thead>
            {/* keyed on the whole dish so a saved row refills its inputs */}
            <tbody>{dishes.map((d) => <DishRow key={JSON.stringify(d)} d={d} onSaved={state.reload} />)}</tbody>
          </table>
        )}
      </Loaded>
    </>
  );
}

/** One editable row of the dish catalogue. */
// Each row owns its own form state, so editing one dish doesn't touch the others. The parent keys rows
// on the dish's JSON, so after a reload a changed dish remounts with the saved values.
function DishRow({ d, onSaved }: { d: Dish; onSaved: () => void }) {
  const { run } = useApp();
  const [f, , bind] = useForm({ name: d.name, romanised_name: d.romanised_name ?? "", description: d.description ?? "" });
  const save = async () => {
    if (!f.name.trim()) return; // a dish must keep a name
    if (await run(() => api.adminUpdateDish(d.dish_id, toDish(f)), "Dish saved.")) onSaved();
  };
  return (
    <tr>
      <td>{d.dish_id}</td>
      <td><input {...bind("name")} aria-label={`name of dish ${d.dish_id}`} required /></td>
      <td><input {...bind("romanised_name")} aria-label={`romanised name of dish ${d.dish_id}`} /></td>
      <td><input {...bind("description")} aria-label={`description of dish ${d.dish_id}`} size={40} /></td>
      <td><button type="button" onClick={save}>save</button></td>
    </tr>
  );
}

// ---- centres & closures ----
/** Every centre with today's status and a link to its closures. */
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

/** Schedule and list a centre's closures. After an add only the remarks box clears. */
// Dates come from <input type="date"> as YYYY-MM-DD. A closure is the half-open window [starts_on, ends_on),
// so ck_closure_bounded requires ends_on after starts_on, and sp_add_closure refuses a window that overlaps
// an existing one (a CHECK can't compare rows). The reason list matches ck_closure_reason.
export function AdminClosures() {
  const { id = "" } = useParams();
  const { run } = useApp();
  const state = useLoad(() => api.adminClosures(id), [id]);
  const [f, setF, bind] = useForm({ starts_on: "", ends_on: "", reason: "cleaning", remarks: "" });
  useTitle(state.data && `admin — closures of ${state.data.centre.name}`);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const r = await run(() => api.adminAddClosure(id, { ...f, remarks: f.remarks.trim() || undefined }), (x) => `Closure #${x.closure_id} added.`);
    if (r) { setF({ ...f, remarks: "" }); state.reload(); }
  };
  return (
    <>
      <Kicker> · <Link to="/admin/centres">centres</Link></Kicker>
      <Loaded state={state}>
        {({ centre, closures }) => (
          <>
            <h1>Closures — {centre.name}</h1>
            <form onSubmit={submit}>
              <label>Starts on <input type="date" {...bind("starts_on")} required /></label>
              <label>Reopens on <input type="date" {...bind("ends_on")} required /></label>
              <label>Reason{" "}
                <select {...bind("reason")}>
                  {["cleaning", "repairs", "works", "others"].map((r) => <option key={r}>{r}</option>)}
                </select>
              </label>
              <label>Remarks <input {...bind("remarks")} maxLength={255} /></label>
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
/** Lists ratings (MariaDB) and reviews (MongoDB) missing their other half; "repair" cleans them up. */
// A review is split across two stores: the score is a MariaDB rating row (review_doc_id points to the
// text) and the text is a MongoDB document (rating_ref points back). No transaction spans both, so a
// crash between the two writes can leave half a review. This page lists the two shapes of orphan:
// - a rating whose review_doc_id names a missing document (repair sets the pointer to NULL, keeping the score);
// - a document with no rating row, matched by rating_ref or by the (user, stall) pair (repair deletes it).
// Repair is safe to run twice: the second run finds nothing to do.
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
