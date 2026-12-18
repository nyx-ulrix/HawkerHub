// Entry point: app state, nav bar, footer and the URL-to-page routes.
// Flow on first load: Flask (or the Vite dev server) sends index.html, this file mounts React, Shell asks
// /api/me who is logged in, and React Router picks the page from the URL. Every page loads its own data
// through api.ts, so a refresh or a shared link lands on the right page without any server-side routing
// (Flask's spa() route answers index.html for any non-/api path).
import { StrictMode, useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import * as api from "./api";
import * as demo from "./demo";
import type { User } from "./types";
import { App, Flashes, NotFound, isStaff, useApp, useFlashes } from "./ui";
import Home from "./pages/Home";
import Centre from "./pages/Centre";
import Stall from "./pages/Stall";
import { MyPreorders, Preorder, Slots } from "./pages/Preorders";
import Insights from "./pages/Insights";
import Search from "./pages/Search";
import { Login, Register } from "./pages/Auth";
import { AdminCentres, AdminClosures, AdminConsistency, AdminDishes, AdminIndex } from "./pages/admin/AdminMisc";
import { AdminMenu, AdminSlots, AdminStallForm, AdminStalls } from "./pages/admin/AdminStalls";
import "./styles.css";

const on = ({ isActive }: { isActive: boolean }) => (isActive ? "on" : undefined); // marks the current page link

/** Top bar: page links, plus log in/out and the admin link for the current user. */
// The links shown here are only a convenience. Hiding "Admin" from customers is not security: every
// admin endpoint checks the role again on the server (role_required in app/__init__.py).
function Nav() {
  const { user, setUser, run } = useApp();
  const navigate = useNavigate();
  // Only clear the local user and leave the page once the server confirms the session is cleared.
  const logout = async () => {
    if (await run(api.logout, "Logged out.")) {
      setUser(null);
      navigate("/");
    }
  };
  return (
    <header>
      <nav>
        <Link className="brand" to="/">Hawkerhub</Link>
        <NavLink to="/" end className={on}>Stalls</NavLink>
        <NavLink to="/search" className={on}>Search</NavLink>
        <NavLink to="/insights" className={on}>Insights</NavLink>
        {user && <NavLink to="/me/preorders" className={on}>Pre-orders</NavLink>}
        {isStaff(user) && <NavLink to="/admin" className={on}>Admin</NavLink>}
        {/* undefined = still asking /api/me */}
        {user === undefined ? null : user ? (
          <span className="right">
            {user.display_name} · {user.role.replace("_", " ")} · <button type="button" className="linklike" onClick={logout}>log out</button>
          </span>
        ) : (
          <span className="right"><Link to="/login">log in</Link> · <Link to="/register">register</Link></span>
        )}
      </nav>
    </header>
  );
}

/** App frame: loads the session, shares it through <App>, shows the toasts and the routes. */
// user has three states: undefined (still asking /api/me), null (logged out) and a User. Pages use the
// undefined state to avoid flashing a "log in" prompt before the answer arrives.
function Shell() {
  const [user, setUserState] = useState<User | null | undefined>(undefined);
  // demo.ts learns about the user first, so a demo visitor's very next request already uses the overlay;
  // any other user (or signing out) drops the demo changes.
  const setUser = useCallback((u: User | null | undefined) => { demo.setUser(u); setUserState(u); }, []);
  const flashes = useFlashes();
  const { flash } = flashes;
  const { pathname } = useLocation();

  // A failed /api/me counts as logged out.
  useEffect(() => {
    api.getMe().then((r) => setUser(r.user), () => setUser(null));
  }, [setUser]);
  // Scroll to top on a new path (not on ?sort= or ?page= changes).
  useEffect(() => { window.scrollTo(0, 0); }, [pathname]);

  // Every write goes through run(): toast the result; a 401 means the session expired.
  // run() resolves to the result, or to undefined on failure, so callers write
  // `if (await run(...)) { ... }` instead of their own try/catch. A 401 here means the cookie expired
  // or the account was removed (the server drops such a session), so the nav switches to "log in".
  // Errors that are not ApiError are network failures (fetch rejected before any response).
  const run = useCallback(
    async <T,>(fn: () => Promise<T>, okMsg?: string | ((r: T) => string)) => {
      try {
        const r = await fn();
        if (okMsg) flash(typeof okMsg === "function" ? okMsg(r) : okMsg, "ok");
        return r;
      } catch (e) {
        flash(e instanceof api.ApiError ? e.message : "Could not reach HawkerHub. Try again.", "error");
        if (e instanceof api.ApiError && e.status === 401) setUser(null);
        return undefined;
      }
    },
    [flash, setUser],
  );

  // Route table: one entry per page. Paths with :id are read by the page through useParams().
  // Admin pages are routed for everyone; their API calls answer 401/403, which <Loaded> displays.
  // The catch-all "*" shows the in-app 404 page.
  return (
    <App.Provider value={{ user, setUser, flash, run }}>
      <Nav />
      <main>
        {user?.demo && (
          <p className="flash" role="status">Demo account: your changes are only kept in this tab and are cleared when you leave.</p>
        )}
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/centres/:id" element={<Centre />} />
          <Route path="/stalls/:id" element={<Stall />} />
          <Route path="/stalls/:id/slots" element={<Slots />} />
          <Route path="/preorder/:slotId" element={<Preorder />} />
          <Route path="/me/preorders" element={<MyPreorders />} />
          <Route path="/insights" element={<Insights />} />
          <Route path="/insights/:section" element={<Insights />} />
          <Route path="/search" element={<Search />} />
          <Route path="/login" element={<Login />} />
          <Route path="/register" element={<Register />} />
          <Route path="/admin" element={<AdminIndex />} />
          <Route path="/admin/stalls" element={<AdminStalls />} />
          <Route path="/admin/stalls/new" element={<AdminStallForm />} />
          <Route path="/admin/stalls/:id" element={<AdminStallForm />} />
          <Route path="/admin/stalls/:id/menu" element={<AdminMenu />} />
          <Route path="/admin/stalls/:id/slots" element={<AdminSlots />} />
          <Route path="/admin/dishes" element={<AdminDishes />} />
          <Route path="/admin/centres" element={<AdminCentres />} />
          <Route path="/admin/centres/:id/closures" element={<AdminClosures />} />
          <Route path="/admin/consistency" element={<AdminConsistency />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
      </main>
      <footer>
        <em>hawkerhub</em> — low light, long queues, sharp chilli. collecting what tastes right.
        <br />centre data and photos: NEA via data.gov.sg · Google Maps · INF2003 project
      </footer>
      <Flashes {...flashes} />
    </App.Provider>
  );
}

// StrictMode runs effects twice in development to surface missing cleanups; useLoad's `live` flag
// handles that. BrowserRouter uses real paths (no #), which is why Flask falls back to index.html.
// NEA has moved its hawker-centre photos (the URLs in its own dataset now return 404). Mark an image
// that fails to load so styles.css hides it, instead of showing a broken-image box.
document.addEventListener("error", (e) => {
  if (e.target instanceof HTMLImageElement) e.target.dataset.broken = "";
}, true);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Shell />
    </BrowserRouter>
  </StrictMode>,
);
