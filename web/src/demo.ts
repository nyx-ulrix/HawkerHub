// In-tab overlay for the public demo accounts ("Try the demo").
// The server refuses every write from a demo session (DEMO_READ_ONLY, app/__init__.py), so the shared
// demo data never changes. To keep the app usable, api.ts sends a demo visitor's writes here instead:
// write() records the change in memory and answers like the server would, and read() layers the recorded
// changes over what the server returns. It is plain module state, so a reload or closing the tab clears
// it, and stop() clears it on sign-out.
import { ApiError } from "./api";
import type {
  AdminMenu, AdminSlot, AdminStall, AdminStallRow, Closure, ConsistencyReport, Dish, Meta, Preorder, Reply, Review,
  ReviewPage, Slot, SlotDetail, StallDetail, StallInput, User,
} from "./types";

type Load = (path: string) => Promise<any>; // a GET through api.ts, with this overlay applied
type Booked = Preorder & { slot_id: number };

let me: User | null = null;
let s = fresh();
function fresh() {
  return {
    seq: 0,
    created: new Set<number>(),                      // ids made up in this tab
    fav: new Map<number, boolean>(),                 // stall -> favourite on/off
    tags: new Map<number, string[]>(),               // stall -> tag labels added
    reviews: new Map<number, Review>(),              // stall -> the visitor's review
    deleted: new Set<string>(),                      // review ids deleted
    replies: new Map<string, { parent?: string; reply: Reply }[]>(), // review id -> replies added
    preorders: [] as Booked[],
    cancelled: new Set<number>(),
    seats: new Map<number, number>(),                // slot -> seats taken in this tab
    stalls: new Map<number, Partial<AdminStall>>(),  // stall -> admin edits (and new stalls, negative ids)
    grades: new Map<number, { awarded_on: string; hygiene_grade: AdminStall["hygiene_grade"] & string; demerit_points: number }[]>(),
    menu: new Map<number, Map<number, AdminMenu["menu"][number] | null>>(), // stall -> dish -> item (null = removed)
    slots: new Map<number, AdminSlot[]>(),           // stall -> slots added
    dishes: new Map<number, Dish>(),                 // new and edited dishes
    closures: new Map<number, Closure[]>(),          // centre -> closures added
    refreshedAt: null as string | null,
    repaired: false,
  };
}

export const active = () => !!me?.demo;
/** Called whenever the signed-in user changes; leaving demo mode drops every recorded change. */
export function setUser(u: User | null | undefined) {
  if (!u?.demo) s = fresh();
  me = u ?? null;
}

// Made-up ids start far above the real ones (which are small counters), so they never clash.
const id = () => { const n = 900_000_000 + ++s.seq; s.created.add(n); return n; };
const now = () => new Date().toISOString();
const fail = (msg: string, status = 400): never => { throw new ApiError(msg, status); };
const num = (m: RegExpMatchArray | null, i = 1) => Number(m![i]);

/** A demo visitor's write: record it and answer like the server. */
export async function write(method: string, path: string, body: any, load: Load): Promise<unknown> {
  let m: RegExpMatchArray | null;
  if ((m = path.match(/^\/stalls\/(\d+)\/favourite$/))) {
    s.fav.set(num(m), method === "PUT");
    return { is_favourite: method === "PUT" };
  }
  if ((m = path.match(/^\/stalls\/(\d+)\/tags$/))) {
    const [meta, d] = await Promise.all([load("/meta") as Promise<Meta>, load(`/stalls/${m[1]}`) as Promise<StallDetail>]);
    const label = meta.tags.find((t) => t.tag_id === Number(body.tag_id))?.label ?? fail("Tag not found.", 404);
    if (d.stall.tags.includes(label)) fail("This stall is already tagged with that.");
    s.tags.set(num(m), [...(s.tags.get(num(m)) ?? []), label]);
    return { tags: [...d.stall.tags, label] };
  }
  if ((m = path.match(/^\/stalls\/(\d+)\/review$/))) {
    if (!body.score || !String(body.body ?? "").trim()) fail("A score and a review body are required.");
    const d = (await load(`/stalls/${m[1]}`)) as StallDetail;
    const old = d.my_review;
    const review: Review = {
      review_id: old?.review_id ?? `demo${id()}`, user_id: me!.user_id, author: me!.display_name,
      score: Number(body.score), title: body.title || null, body: String(body.body), dish_tags: body.dish_tags ?? [],
      photos: old?.photos ?? [], helpful_votes: old?.helpful_votes ?? 0, created_at: old?.created_at ?? now(),
      updated_at: old ? now() : null,
      edit_history: old ? [...old.edit_history, { edited_at: now(), previous_body: old.body }] : [],
      replies: old?.replies ?? [], can_delete: true,
    };
    s.reviews.set(num(m), review);
    s.deleted.delete(review.review_id);
    return { review };
  }
  if ((m = path.match(/^\/reviews\/([^/]+)\/replies$/))) {
    if (!String(body.body ?? "").trim()) fail("A reply needs some text.");
    const reply: Reply = { reply_id: `demo${id()}`, author: me!.display_name, body: String(body.body), created_at: now(), replies: [] };
    s.replies.set(m[1], [...(s.replies.get(m[1]) ?? []), { parent: body.parent_reply_id, reply }]);
    return { ok: true };
  }
  if ((m = path.match(/^\/reviews\/([^/]+)$/)) && method === "DELETE") {
    s.deleted.add(m[1]);
    for (const [stall, r] of s.reviews) if (r.review_id === m[1]) s.reviews.delete(stall);
    return { ok: true };
  }
  if ((m = path.match(/^\/slots\/(\d+)\/preorders$/))) {
    const items = (body.items ?? []).filter((i: any) => i.quantity > 0);
    if (!items.length) fail("A pre-order must contain at least one item");
    const { slot, menu } = (await load(`/slots/${m[1]}`)) as SlotDetail;
    if (slot.is_full) fail("Slot is full");
    const stall = (await load(`/stalls/${slot.stall_id}`)) as StallDetail;
    const lines = items.map((i: any) => {
      const dish = menu.find((d) => d.dish_id === Number(i.dish_id)) ?? fail("That dish is not on this stall's menu.");
      return { name: dish.name, quantity: Number(i.quantity), unit_price: dish.price };
    });
    const p: Booked = {
      preorder_id: id(), slot_id: slot.slot_id, stall_id: slot.stall_id, stall_name: slot.stall_name,
      centre_name: stall.stall.centre_name, opens_at: slot.opens_at, closes_at: slot.closes_at, status: "confirmed",
      total_amount: lines.reduce((t: number, l: any) => t + l.quantity * l.unit_price, 0), placed_at: now(), items: lines,
    };
    s.preorders.unshift(p);
    s.seats.set(slot.slot_id, (s.seats.get(slot.slot_id) ?? 0) + 1);
    return { preorder_id: p.preorder_id };
  }
  if ((m = path.match(/^\/me\/preorders\/(\d+)\/cancel$/))) {
    const pid = num(m);
    if (s.cancelled.has(pid)) fail("This pre-order is already cancelled.");
    s.cancelled.add(pid);
    const mine = s.preorders.find((p) => p.preorder_id === pid);
    if (mine) s.seats.set(mine.slot_id, (s.seats.get(mine.slot_id) ?? 1) - 1);
    return { ok: true };
  }
  if (path === "/insights/refresh") return { refreshed_at: (s.refreshedAt = now()) };
  // ---- admin ----
  if (path === "/admin/stalls") {
    const b = body as StallInput;
    if (!b.name?.trim() || !b.unit_number?.trim()) fail("A required field is missing.");
    const sid = id();
    s.stalls.set(sid, { stall_id: sid, centre_id: b.centre_id, cuisine_id: b.cuisine_id ?? null, unit_number: b.unit_number, name: b.name,
      trade_type: b.trade_type ?? null, monthly_rental: b.monthly_rental ?? null, is_active: b.is_active ?? true,
      hygiene_grade: null, demerit_points: null, grade_awarded_on: null });
    return { stall_id: sid };
  }
  if ((m = path.match(/^\/admin\/stalls\/(\d+)$/))) {
    s.stalls.set(num(m), { ...s.stalls.get(num(m)), ...body });
    return { ok: true };
  }
  if ((m = path.match(/^\/admin\/stalls\/(\d+)\/deactivate$/))) {
    s.stalls.set(num(m), { ...s.stalls.get(num(m)), is_active: false });
    return { ok: true };
  }
  if ((m = path.match(/^\/admin\/stalls\/(\d+)\/grade$/))) {
    const g = { awarded_on: body.awarded_on, hygiene_grade: body.hygiene_grade, demerit_points: Number(body.demerit_points) };
    const list = s.grades.get(num(m)) ?? [];
    if (list.some((x) => x.awarded_on === g.awarded_on)) fail("This stall already has a grade recorded on that date.");
    s.grades.set(num(m), [g, ...list]);
    s.stalls.set(num(m), { ...s.stalls.get(num(m)), hygiene_grade: g.hygiene_grade, demerit_points: g.demerit_points, grade_awarded_on: g.awarded_on });
    return { ok: true };
  }
  if ((m = path.match(/^\/admin\/stalls\/(\d+)\/menu\/(\d+)$/))) {
    const menu = s.menu.get(num(m)) ?? new Map();
    s.menu.set(num(m), menu);
    if (method === "DELETE") menu.set(num(m, 2), null);
    else {
      if (!(Number(body.price) > 0 && Number(body.price) < 1000)) fail("The price must be more than $0 and less than $1,000.");
      const dish = ((await load(`/admin/stalls/${m[1]}/menu`)) as AdminMenu).dishes.find((d) => d.dish_id === num(m, 2));
      menu.set(num(m, 2), { dish_id: num(m, 2), name: dish?.name ?? "dish", romanised_name: dish?.romanised_name ?? null,
        price: Number(body.price), is_signature: !!body.is_signature, is_available: !!body.is_available });
    }
    return { ok: true };
  }
  if ((m = path.match(/^\/admin\/stalls\/(\d+)\/slots$/))) {
    if (!(body.closes_at > body.opens_at)) fail("The collection slot must close after it opens.");
    const slot: AdminSlot = { slot_id: id(), opens_at: body.opens_at, closes_at: body.closes_at, capacity: Number(body.capacity), booked: 0, is_future: true };
    s.slots.set(num(m), [...(s.slots.get(num(m)) ?? []), slot]);
    return { slot_id: slot.slot_id };
  }
  if (path === "/admin/dishes") {
    if (!body.name?.trim()) fail("A required field is missing.");
    const d: Dish = { dish_id: id(), name: body.name, romanised_name: body.romanised_name || null, description: body.description || null };
    s.dishes.set(d.dish_id, d);
    return { dish_id: d.dish_id };
  }
  if ((m = path.match(/^\/admin\/dishes\/(\d+)$/))) {
    const all = ((await load("/admin/dishes")) as { dishes: Dish[] }).dishes;
    const d = all.find((x) => x.dish_id === num(m)) ?? fail("Dish not found.", 404);
    s.dishes.set(d.dish_id, { ...d, ...body });
    return { ok: true };
  }
  if ((m = path.match(/^\/admin\/centres\/(\d+)\/closures$/))) {
    if (!(body.ends_on >= body.starts_on)) fail("The closure must end after it starts.");
    const c: Closure = { closure_id: id(), starts_on: body.starts_on, ends_on: body.ends_on, reason: body.reason, remarks: body.remarks || null };
    s.closures.set(num(m), [...(s.closures.get(num(m)) ?? []), c]);
    return { closure_id: c.closure_id };
  }
  if (path === "/admin/consistency") {
    const r = (await load("/admin/consistency")) as ConsistencyReport;
    s.repaired = true;
    return { sql_cleared: r.sql_orphans.length, mongo_deleted: r.mongo_orphans.length };
  }
  return fail("That can't be tried in the demo.");
}

/** Answer from memory for things only this tab knows about (stalls made in the demo). */
export async function local(path: string, load: Load): Promise<unknown> {
  const m = path.match(/^\/admin\/stalls\/(\d+)(\/menu|\/slots)?$/);
  if (!m || !s.created.has(Number(m[1]))) return undefined;
  const stall = s.stalls.get(Number(m[1])) as AdminStall | undefined;
  if (!stall) fail("That page or item doesn't exist.", 404);
  if (m[2] === "/slots") return { slots: [] };
  if (m[2] === "/menu") return { stall, menu: [], dishes: ((await load("/admin/dishes")) as { dishes: Dish[] }).dishes };
  const any = ((await load("/admin/stalls")) as { stalls: AdminStallRow[] }).stalls.find((r) => !s.created.has(r.stall_id));
  const form = any ? await load(`/admin/stalls/${any.stall_id}`) : { centres: [], cuisines: [] };
  return { stall, centres: form.centres, cuisines: form.cuisines, grades: [] };
}

// Replies are added under the reply they answer, at any depth.
function withReplies(review: Review): Review {
  const added = s.replies.get(review.review_id);
  if (!added) return review;
  const graft = (list: Reply[]): Reply[] => list.map((r) => ({ ...r, replies: graft([...r.replies, ...added.filter((a) => a.parent === r.reply_id).map((a) => a.reply)]) }));
  return { ...review, replies: graft([...review.replies, ...added.filter((a) => !a.parent).map((a) => a.reply)]) };
}

const seat = (slot: Slot): Slot => {
  const booked = slot.booked + (s.seats.get(slot.slot_id) ?? 0);
  return { ...slot, booked, seats_left: slot.capacity - booked, is_full: booked >= slot.capacity };
};
const edited = <T extends { stall_id: number }>(row: T, nameKey: "name" | "stall_name") => {
  const e = s.stalls.get(row.stall_id);
  return e ? { ...row, ...(e.name ? { [nameKey]: e.name } : {}), ...(e.unit_number ? { unit_number: e.unit_number } : {}),
    ...(e.hygiene_grade ? { hygiene_grade: e.hygiene_grade } : {}), ...(e.is_active === false ? { is_active: false } : {}) } : row;
};
const menuOf = (stall: number, menu: AdminMenu["menu"]) => {
  const changes = s.menu.get(stall);
  if (!changes) return menu;
  const kept = menu.filter((x) => !changes.has(x.dish_id)).concat(...[...changes.values()].filter((x): x is AdminMenu["menu"][number] => !!x));
  return kept;
};

/** Layer this tab's changes over a server answer. */
export function read(path: string, data: any): any {
  let m: RegExpMatchArray | null;
  if ((m = path.match(/^\/stalls\/(\d+)$/))) {
    const d = data as StallDetail, sid = num(m);
    const fav = s.fav.get(sid) ?? d.is_favourite;
    const mine = s.reviews.get(sid) ?? (d.my_review && s.deleted.has(d.my_review.review_id) ? null : d.my_review);
    return { ...d, is_favourite: fav, my_review: mine && withReplies(mine), menu: menuOf(sid, d.menu),
      grades: [...(s.grades.get(sid) ?? []), ...d.grades],
      stall: { ...edited(d.stall, "stall_name"), favourite_count: d.stall.favourite_count - Number(d.is_favourite) + Number(fav),
        tags: [...d.stall.tags, ...(s.tags.get(sid) ?? [])] } };
  }
  if ((m = path.match(/^\/stalls\/(\d+)\/reviews$/))) {
    const d = data as ReviewPage, mine = s.reviews.get(num(m));
    let reviews = d.reviews.filter((r) => !s.deleted.has(r.review_id) && !(mine && r.review_id === mine.review_id));
    if (mine && d.page === 1) reviews = [mine, ...reviews];
    return { ...d, reviews: reviews.map(withReplies) };
  }
  if ((m = path.match(/^\/stalls\/(\d+)\/slots$/))) return { ...data, slots: data.slots.map(seat) };
  if (/^\/slots\/\d+$/.test(path)) return { ...data, slot: seat(data.slot) };
  if (path === "/me/preorders") {
    const all = [...s.preorders, ...(data.preorders as Preorder[])];
    return { preorders: all.map((p) => (s.cancelled.has(p.preorder_id) ? { ...p, status: "cancelled" } : p)) };
  }
  if ((m = path.match(/^\/centres\/(\d+)$/))) return { ...data, closures: [...data.closures, ...(s.closures.get(num(m)) ?? [])] };
  if (path === "/insights/top" && s.refreshedAt) return { ...data, refreshed_at: s.refreshedAt };
  if (path === "/admin/consistency" && s.repaired) return { ...data, sql_orphans: [], mongo_orphans: [] };
  if (path === "/admin/stalls") {
    const added = [...s.stalls.values()].filter((x) => s.created.has(x.stall_id!))
      .map((x) => ({ stall_id: x.stall_id, name: x.name, unit_number: x.unit_number, centre_name: "", cuisine_name: null,
        hygiene_grade: x.hygiene_grade ?? null, is_active: x.is_active ?? true }) as AdminStallRow);
    return { stalls: [...added, ...data.stalls.map((r: AdminStallRow) => edited(r, "name"))] };
  }
  if ((m = path.match(/^\/admin\/stalls\/(\d+)$/))) {
    return { ...data, stall: { ...data.stall, ...s.stalls.get(num(m)) },
      ...(data.grades || s.grades.has(num(m)) ? { grades: [...(s.grades.get(num(m)) ?? []), ...(data.grades ?? [])] } : {}) };
  }
  if ((m = path.match(/^\/admin\/stalls\/(\d+)\/menu$/))) {
    return { ...data, stall: { ...data.stall, ...s.stalls.get(num(m)) }, menu: menuOf(num(m), data.menu), dishes: mergeDishes(data.dishes) };
  }
  if ((m = path.match(/^\/admin\/stalls\/(\d+)\/slots$/))) return { slots: [...data.slots, ...(s.slots.get(num(m)) ?? [])] };
  if (path === "/admin/dishes") return { dishes: mergeDishes(data.dishes) };
  if ((m = path.match(/^\/admin\/centres\/(\d+)\/closures$/))) return { ...data, closures: [...data.closures, ...(s.closures.get(num(m)) ?? [])] };
  return data;
}

const mergeDishes = (dishes: Dish[]) =>
  [...dishes.map((d) => s.dishes.get(d.dish_id) ?? d), ...[...s.dishes.values()].filter((d) => s.created.has(d.dish_id))];
