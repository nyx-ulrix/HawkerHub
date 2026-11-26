// Entry point: app state, nav bar, footer and the URL-to-page routes.
import { StrictMode, useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import * as api from "./api";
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
function Nav() {
  const { user, setUser, run } = useApp();
  const navigate = useNavigate();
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
function Shell() {
  const [user, setUser] = useState<User | null | undefined>(undefined);
  const flashes = useFlashes();
  const { flash } = flashes;
  const { pathname } = useLocation();

  // A failed /api/me counts as logged out.
  useEffect(() => {
    api.getMe().then((r) => setUser(r.user), () => setUser(null));
  }, []);
  // Scroll to top on a new path (not on ?sort= or ?page= changes).
  useEffect(() => { window.scrollTo(0, 0); }, [pathname]);

  // Every write goes through run(): toast the result; a 401 means the session expired.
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
    [flash],
  );

  return (
    <App.Provider value={{ user, setUser, flash, run }}>
      <Nav />
      <main>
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

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Shell />
    </BrowserRouter>
  </StrictMode>,
);
