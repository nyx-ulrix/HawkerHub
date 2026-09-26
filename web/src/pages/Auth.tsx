// Log-in ("/login") and register ("/register") pages.
//
// Endpoints: POST /api/auth/login, POST /api/auth/register. On success Flask sets an
// HttpOnly session cookie (JavaScript cannot read it; the browser sends it automatically).
// The page then stores the returned user in app state so the nav bar updates at once,
// and goes back to the page that asked the user to log in.
import { useState, type ChangeEvent, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import * as api from "../api";
import { useApp, useTitle } from "../ui";

/**
 * Where to go after logging in: the page that sent us here, else home.
 * Other pages pass it as router state, e.g. <Link to="/login" state={{ from: "/stalls/5" }}>.
 * Only paths starting with "/" are accepted, so it can never redirect to another site.
 * `replace` swaps out the log-in page in history, so Back does not return to the form.
 */
function useBack() {
  const loc = useLocation();
  const navigate = useNavigate();
  const from = (loc.state as { from?: string } | null)?.from;
  return () => navigate(from && from.startsWith("/") ? from : "/", { replace: true });
}

/** Email and password form. Error messages (e.g. "Wrong email or password.") come from the server. */
export function Login() {
  useTitle("log in");
  const { setUser, run } = useApp();
  const back = useBack();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const r = await run(() => api.login(email.trim(), password), (x) => `Welcome back, ${x.user.display_name}.`);
    setBusy(false);
    if (r) {
      setUser(r.user);
      back();
    }
  };
  return (
    <>
      <p className="kicker">members</p>
      <h1>Log in</h1>
      <form onSubmit={submit} className="narrow">
        <label>Email <input type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
        <label>Password <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
        <button disabled={busy}>log in</button>
      </form>
      <p>No account? <Link to="/register">Register</Link>.</p>
    </>
  );
}

/**
 * New member form. Registering also logs the user in. The browser checks the basics
 * (required, email format, 6-digit postal code); the server checks for duplicate email or name.
 */
export function Register() {
  useTitle("register");
  const { setUser, run } = useApp();
  const back = useBack();
  const [f, setF] = useState({ email: "", display_name: "", password: "", home_postal_code: "" });
  const [busy, setBusy] = useState(false);
  // set("email") returns an onChange handler that updates just that field.
  const set = (k: keyof typeof f) => (e: ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    // The postal code is optional, so leave it out of the body entirely when blank.
    const body = { email: f.email.trim(), display_name: f.display_name.trim(), password: f.password, ...(f.home_postal_code ? { home_postal_code: f.home_postal_code } : {}) };
    const r = await run(() => api.register(body), (x) => `Welcome to HawkerHub, ${x.user.display_name}.`);
    setBusy(false);
    if (r) {
      setUser(r.user);
      back();
    }
  };
  return (
    <>
      <p className="kicker">members</p>
      <h1>Register</h1>
      <form onSubmit={submit} className="narrow">
        <label>Email <input type="email" autoComplete="email" value={f.email} onChange={set("email")} required /></label>
        <label>Display name <input maxLength={60} autoComplete="nickname" value={f.display_name} onChange={set("display_name")} required /></label>
        <label>Password <input type="password" autoComplete="new-password" minLength={6} value={f.password} onChange={set("password")} required /></label>
        <label>Home postal code <input inputMode="numeric" pattern="[0-9]{6}" placeholder="optional" value={f.home_postal_code} onChange={set("home_postal_code")} /></label>
        <button disabled={busy}>create account</button>
      </form>
      <p>Already a member? <Link to="/login">Log in</Link>.</p>
    </>
  );
}
