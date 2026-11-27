// Stall page ("/stalls/:id"): details, menu, hours, hygiene record and threaded reviews.
// Members can also favourite, tag, review and reply; every write reloads from the server.
import { useState, type FormEvent } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import * as api from "../api";
import type { Day, MenuItem, Reply, Review, StallDetail, Tag } from "../types";
import { Loaded, Photos, Stars, fmtDay, money, scoreStars, useApp, useLoad, useTitle } from "../ui";

const DAYS: Day[] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

/** One stall: photos, menu, grades, hours, tags, favourite button and paged reviews. */
// Where the data comes from: the stall row, grades, menu and rating summary are MariaDB; photos, opening
// hours and top dishes come from the MongoDB stall_profiles read model; review text and replies come
// from the MongoDB reviews collection. The page loads the stall and the review page separately so
// paging through reviews doesn't refetch the whole stall.
export default function Stall() {
  const { id = "" } = useParams();
  const [params] = useSearchParams();
  const page = Math.max(1, Number(params.get("page")) || 1); // bad or missing ?page= means 1
  const { user } = useApp();

  // Some fields depend on who is asking, so logging in or out refetches.
  const stall = useLoad(() => api.getStall(id), [id, user?.user_id]);
  const reviews = useLoad(() => api.getReviews(id, page), [id, page, user?.user_id]);
  // Tag choices are only for members.
  const meta = useLoad(() => (user ? api.getMeta() : Promise.resolve(null)), [!!user]);
  // A review changes both the rating summary (stall) and the list (reviews), so both reload. The server
  // rebuilds the stall profile straight after a review write, so the reload sees the new numbers.
  const refresh = () => { stall.reload(); reviews.reload(); };
  useTitle(stall.data?.stall.stall_name);

  return (
    <Loaded state={stall}>
      {(d) => {
        const s = d.stall;
        return (
          <>
            <Photos photos={d.photos} alt={s.stall_name} />
            <p className="kicker">
              <Link to={`/centres/${s.centre_id}`}>{s.centre_name}</Link> · {s.cuisine_name ?? "hawker fare"} · #{s.unit_number}
            </p>
            <h1>{s.stall_name}</h1>
            <div className="signals">
              <div className="signal ink"><b>{s.hygiene_grade ?? "–"}</b><span>nea grade</span></div>
              <div className="signal"><b>{s.raw_mean !== null ? s.raw_mean.toFixed(1) : "–"}</b><span>rating · {s.review_count} reviews</span></div>
              <div className="signal"><b>{s.favourite_count}</b><span>favourites</span></div>
              {s.cheapest_dish !== null && <div className="signal"><b>{money(s.cheapest_dish)}</b><span>from</span></div>}
              <div className="signal">
                {/* open only if the hours say so and the centre is open today */}
                <b>{d.open_now === null ? "–" : d.open_now && s.centre_open_today ? "open" : "closed"}</b><span>right now</span>
              </div>
            </div>
            <p>
              <Stars mean={s.raw_mean} count={s.review_count} />
              {s.grade_awarded_on && <> · grade awarded {fmtDay(s.grade_awarded_on)}{!!s.demerit_points && `, ${s.demerit_points} demerit points`}</>}
              {s.is_suspended && <> · <span className="closed">suspended</span></>}
              {!s.is_active && <> · <span className="closed">no longer operating</span></>}
              {!s.centre_open_today && <> · <span className="closed">centre closed today</span></>}
            </p>
            <p>{s.tags.length ? s.tags.map((t) => <span key={t} className="tag">{t}</span>) : <small>no tags yet</small>}</p>
            <p><Link to={`/stalls/${s.stall_id}/slots`}>pre-order for collection →</Link></p>

            {user && <MemberActions d={d} tags={meta.data?.tags ?? []} onChange={stall.reload} />}

            <div className="cols">
              <section>
                <h2>Menu</h2>
                <MenuTable menu={d.menu} />
                {d.top_dishes.some((t) => t.mentions) && (
                  <>
                    <h3>most talked about</h3>
                    <p>{d.top_dishes.filter((t) => t.mentions).map((t) => <span key={t.name} className="tag">{t.name} · {t.mentions}</span>)}</p>
                  </>
                )}
              </section>
              <section>
                <h2>Opening hours</h2>
                {d.hours ? (
                  <>
                    <p>{d.open_now ? <span className="badge ink">open now</span> : d.open_now === false && <span className="badge">closed now</span>}</p>
                    <table className="hours">
                      <tbody>
                        {DAYS.map((day) => (
                          <tr key={day} className={day === d.today ? "today" : undefined}>
                            <td>{day}</td>
                            <td>{d.hours![day]?.map((w) => `${w[0]}–${w[1]}`).join(", ") || "closed"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </>
                ) : <p><small>Hours not listed yet.</small></p>}

                <h2>Hygiene record</h2>
                <table>
                  <thead><tr><th>Awarded</th><th>Grade</th><th>Demerit points</th></tr></thead>
                  <tbody>
                    {d.grades.map((g, i) => <tr key={i}><td>{fmtDay(g.awarded_on)}</td><td>{g.hygiene_grade}</td><td>{g.demerit_points}</td></tr>)}
                    {!d.grades.length && <tr><td colSpan={3}>No grades on record.</td></tr>}
                  </tbody>
                </table>
              </section>
            </div>

            <h2>{d.my_review ? "Edit your review" : "Rate & review"}</h2>
            {/* the key remounts the form with the latest saved review */}
            {user ? (
              <ReviewForm key={`${d.my_review?.review_id}-${d.my_review?.updated_at}`} stallId={s.stall_id} menu={d.menu} mine={d.my_review} onSaved={refresh} />
            ) : (
              <p><Link to="/login" state={{ from: `/stalls/${s.stall_id}` }}>Log in</Link> to review.</p>
            )}

            <Loaded state={reviews}>
              {(r) => (
                <>
                  <h2>Reviews ({r.total})</h2>
                  {r.reviews.map((rv) => <ReviewCard key={rv.review_id} r={rv} onChange={refresh} />)}
                  {!r.reviews.length && <p>No reviews yet — be the first.</p>}
                  {r.pages > 1 && (
                    <p className="pager">
                      {r.page > 1 && <Link to={`?page=${r.page - 1}`} preventScrollReset>← newer</Link>}
                      page {r.page} / {r.pages}
                      {r.page < r.pages && <Link to={`?page=${r.page + 1}`} preventScrollReset>older →</Link>}
                    </p>
                  )}
                </>
              )}
            </Loaded>
          </>
        );
      }}
    </Loaded>
  );
}

/** Menu with prices; sold-out dishes are greyed out. */
function MenuTable({ menu }: { menu: MenuItem[] }) {
  if (!menu.length) return <p><small>Menu not listed yet.</small></p>;
  return (
    <table>
      <thead><tr><th>Dish</th><th>Price</th><th><span className="sr">notes</span></th></tr></thead>
      <tbody>
        {menu.map((m) => (
          <tr key={m.dish_id} className={m.is_available ? undefined : "muted"}>
            <td>{m.name}{m.romanised_name && <> <small>({m.romanised_name})</small></>}</td>
            <td>{money(m.price)}</td>
            <td>{m.is_signature && <span className="badge">signature</span>}{!m.is_available && <small> sold out</small>}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Member tools: toggle favourite and add a tag. */
function MemberActions({ d, tags, onChange }: { d: StallDetail; tags: Tag[]; onChange: () => void }) {
  const { run } = useApp();
  const [tagId, setTagId] = useState("");
  const id = d.stall.stall_id;
  const fav = async () => {
    if (await run(() => api.setFavourite(id, !d.is_favourite), d.is_favourite ? "Removed from favourites." : "Added to favourites.")) onChange();
  };
  const tag = async (e: FormEvent) => {
    e.preventDefault();
    const t = Number(tagId || tags[0]?.tag_id); // nothing picked = first option
    if (t && (await run(() => api.addTag(id, t), "Tagged."))) onChange();
  };
  return (
    <div className="row">
      <button type="button" onClick={fav} aria-pressed={d.is_favourite}>{d.is_favourite ? "★ unfavourite" : "☆ favourite"}</button>
      {tags.length > 0 && (
        <form className="inline" onSubmit={tag}>
          <label className="inline">
            <span className="sr">tag</span>
            <select value={tagId || String(tags[0].tag_id)} onChange={(e) => setTagId(e.target.value)}>
              {tags.map((t) => <option key={t.tag_id} value={t.tag_id}>{t.category}: {t.label}</option>)}
            </select>
          </label>
          <button>tag this stall</button>
        </form>
      )}
    </div>
  );
}

/** Write a review or edit your own (`mine`); ticked dishes become dish_tags. */
// One review per member per stall (a unique index in MongoDB and a primary key on the rating row), so
// posting again edits the existing review; the server keeps the old body in edit_history.
function ReviewForm({ stallId, menu, mine, onSaved }: { stallId: number; menu: MenuItem[]; mine: Review | null; onSaved: () => void }) {
  const { run } = useApp();
  const [score, setScore] = useState(mine?.score ?? 5);
  const [title, setTitle] = useState(mine?.title ?? "");
  const [body, setBody] = useState(mine?.body ?? "");
  const [dishes, setDishes] = useState<string[]>(mine?.dish_tags ?? []);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const r = await run(() => api.postReview(stallId, { score, title: title.trim() || undefined, body: body.trim(), dish_tags: dishes }),
      mine ? "Review updated." : "Thanks — review posted.");
    setBusy(false);
    if (r) onSaved();
  };
  const toggle = (n: string) => setDishes((xs) => (xs.includes(n) ? xs.filter((x) => x !== n) : [...xs, n]));
  return (
    <form onSubmit={submit}>
      <label>Score{" "}
        <select value={score} onChange={(e) => setScore(Number(e.target.value))}>
          {[5, 4, 3, 2, 1].map((i) => <option key={i} value={i} aria-label={`${i} out of 5`}>{scoreStars(i)}</option>)}
        </select>
      </label>
      <label>Title <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={120} /></label>
      <label>Review <textarea value={body} onChange={(e) => setBody(e.target.value)} required /></label>
      {menu.length > 0 && (
        <fieldset>
          <legend>What did you eat?</legend>
          {menu.map((m) => (
            <label key={m.dish_id} className="inline">
              <input type="checkbox" checked={dishes.includes(m.name)} onChange={() => toggle(m.name)} /> {m.name}
            </label>
          ))}
        </fieldset>
      )}
      <button disabled={busy}>{mine ? "save changes" : "post review"}</button>
    </form>
  );
}

/** Reply box; with parentId it replies to that reply. */
function ReplyForm({ reviewId, parentId, onDone }: { reviewId: string; parentId?: string; onDone: () => void }) {
  const { run } = useApp();
  const [body, setBody] = useState("");
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (body.trim() && (await run(() => api.postReply(reviewId, body.trim(), parentId), "Reply posted."))) {
      setBody("");
      onDone();
    }
  };
  return (
    <form className="inline replyform" onSubmit={submit}>
      <input value={body} onChange={(e) => setBody(e.target.value)} placeholder="reply…" aria-label="reply" required /> <button>reply</button>
    </form>
  );
}

/** A reply thread; renders one level, then itself for each reply's replies. */
// Replies are nested inside the review document in MongoDB, so a thread of any depth arrives in one
// read and is drawn by this component calling itself.
function Replies({ items, reviewId, onChange }: { items: Reply[]; reviewId: string; onChange: () => void }) {
  const { user } = useApp();
  return (
    <>
      {items.map((r) => (
        <div key={r.reply_id} className="reply">
          <p><strong>{r.author}</strong> <small>{fmtDay(r.created_at)}</small><br />{r.body}</p>
          {user && <ReplyForm reviewId={reviewId} parentId={r.reply_id} onDone={onChange} />}
          <Replies items={r.replies ?? []} reviewId={reviewId} onChange={onChange} />
        </div>
      ))}
    </>
  );
}

/** One review with its photos, edit history, delete button and replies. */
// can_delete is worked out by the server (author, moderator or admin). Showing the button is only a hint;
// the DELETE endpoint checks the same rule.
function ReviewCard({ r, onChange }: { r: Review; onChange: () => void }) {
  const { user, run } = useApp();
  const remove = async () => {
    if (confirm("Delete this review?") && (await run(() => api.deleteReview(r.review_id), "Review deleted."))) onChange();
  };
  return (
    <article className="review" id={`r${r.review_id}`}>
      <p>
        <strong>{r.author}</strong> <span className="stars" aria-label={`${r.score} out of 5`}>{scoreStars(r.score)}</span>
        {r.title && <> — <em>{r.title}</em></>}{" "}
        <small>{fmtDay(r.created_at)}{r.updated_at && " (edited)"} · {r.helpful_votes} found this helpful</small>
      </p>
      <p className="body">{r.body}</p>
      {r.dish_tags.length > 0 && <p>{r.dish_tags.map((t) => <span key={t} className="tag">{t}</span>)}</p>}
      {r.photos.length > 0 && (
        <p><small>Photos: {r.photos.map((p, i) => (
          <span key={i}>{i > 0 && " · "}<a href={p.url} target="_blank" rel="noreferrer">{p.caption || `photo ${i + 1}`}</a></span>
        ))}</small></p>
      )}
      {r.edit_history.length > 0 && (
        <details>
          <summary>{r.edit_history.length} edit{r.edit_history.length === 1 ? "" : "s"}</summary>
          {r.edit_history.map((e, i) => <p key={i}><small>{fmtDay(e.edited_at)}: “{e.previous_body}”</small></p>)}
        </details>
      )}
      {r.can_delete && <button type="button" onClick={remove}>delete</button>}{" "}
      {user && <ReplyForm reviewId={r.review_id} onDone={onChange} />}
      <Replies items={r.replies ?? []} reviewId={r.review_id} onChange={onChange} />
    </article>
  );
}
