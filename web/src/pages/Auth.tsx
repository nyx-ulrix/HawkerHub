// Log-in ("/login") and register ("/register") pages.
import { useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import * as api from "../api";
import type { User } from "../types";
import { useApp, useForm, useTitle } from "../ui";

/** Runs a log-in call, stores the user, then goes back to the page in router state `from`. */
// Shared by both forms because register also logs the new member in (the server sets the cookie).
// `from` is set by the "Log in" links in <Loaded> and the pre-order page. Only paths starting with "/"
// are followed, so a crafted router state can't send the user to another site after login.
function useSignIn() {
  const { setUser, run } = useApp();
  const loc = useLocation();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const from = (loc.state as { from?: string } | null)?.from;
  const signIn = async (call: () => Promise<{ user: User }>, okMsg: (r: { user: User }) => string) => {
    setBusy(true);
    const r = await run(call, okMsg);
    setBusy(false);
    if (r) {
      setUser(r.user);
      navigate(from && from.startsWith("/") ? from : "/", { replace: true }); // local paths only
    }
  };
  return [busy, signIn] as const;
}

/** Log-in form; on success the user is stored and the page moves on. */
export function Login() {
  useTitle("log in");
  const [busy, signIn] = useSignIn();
  const [f, , bind] = useForm({ email: "", password: "" });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    signIn(() => api.login(f.email.trim(), f.password), (x) => `Welcome back, ${x.user.display_name}.`);
  };
  return (
    <>
      <p className="kicker">members</p>
      <h1>Log in</h1>
      <form onSubmit={submit} className="narrow">
        <label>Email <input type="email" autoComplete="email" {...bind("email")} required /></label>
        <label>Password <input type="password" autoComplete="current-password" {...bind("password")} required /></label>
        <button disabled={busy}>log in</button>
      </form>
      <p>No account? <Link to="/register">Register</Link>.</p>
      <h2>Try the demo</h2>
      <p>Sign in without an account. Demo changes stay in this tab and aren't saved.</p>
      <div className="row">
        {(["member", "moderator", "admin"] as const).map((role) => (
          <button key={role} type="button" disabled={busy}
                  onClick={() => signIn(() => api.demoLogin(role), () => `Signed in to the ${role} demo.`)}>
            try the demo as {role}
          </button>
        ))}
      </div>
    </>
  );
}

/** New member form; registering also logs the user in. */
// The HTML attributes (minLength, pattern) only give quick feedback; the server validates the same
// rules again because a request can skip this form entirely.
export function Register() {
  useTitle("register");
  const [busy, signIn] = useSignIn();
  const [f, , bind] = useForm({ email: "", display_name: "", password: "", home_postal_code: "" });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    // Leave the optional postal code out when blank.
    const body = { email: f.email.trim(), display_name: f.display_name.trim(), password: f.password, ...(f.home_postal_code ? { home_postal_code: f.home_postal_code } : {}) };
    signIn(() => api.register(body), (x) => `Welcome to HawkerHub, ${x.user.display_name}.`);
  };
  return (
    <>
      <p className="kicker">members</p>
      <h1>Register</h1>
      <form onSubmit={submit} className="narrow">
        <label>Email <input type="email" autoComplete="email" {...bind("email")} required /></label>
        <label>Display name <input maxLength={60} autoComplete="nickname" {...bind("display_name")} required /></label>
        <label>Password <input type="password" autoComplete="new-password" minLength={6} {...bind("password")} required /></label>
        <label>Home postal code <input inputMode="numeric" pattern="[0-9]{6}" placeholder="optional" {...bind("home_postal_code")} /></label>
        <button disabled={busy}>create account</button>
      </form>
      <p>Already a member? <Link to="/login">Log in</Link>.</p>
    </>
  );
}
