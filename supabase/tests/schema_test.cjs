// Tests the applications migration on a real Postgres (PGlite, Postgres compiled to WebAssembly), with the
// few Supabase pieces it needs stubbed: auth.users, auth.uid(), and the anon / authenticated roles.
//
//   npm install --prefix /tmp/pglite @electric-sql/pglite@0.2.17
//   PGLITE=/tmp/pglite/node_modules/@electric-sql/pglite node supabase/tests/schema_test.cjs
//
// Checks: users see only their own applications; site lists are replaced on save; "reviewed by N" counts
// only other users and only from 3 up; visible applicants are shown only to visible applicants at the same
// substation; introductions reveal emails only once accepted; anonymous callers can do nothing.
const fs = require("fs");
const path = require("path");
const { PGlite } = require(process.env.PGLITE || "@electric-sql/pglite");

const MIGRATION = path.join(__dirname, "..", "migrations", "20261130000000_applications.sql");
const SUPABASE_STUBS = `
  create schema auth;
  create table auth.users (id uuid primary key, email text);
  create function auth.uid() returns uuid language sql stable as $$
    select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
  create role anon nologin; create role authenticated nologin;
  grant usage on schema auth, public to anon, authenticated;
  grant execute on function auth.uid() to anon, authenticated;`;

let failed = 0;
const check = (name, ok, detail = "") => { console.log(`${ok ? "PASS" : "FAIL"}  ${name}${ok ? "" : `  ${detail}`}`); if (!ok) failed++; };

(async () => {
  const db = new PGlite();
  await db.exec(SUPABASE_STUBS);
  await db.exec(fs.readFileSync(MIGRATION, "utf8"));
  await db.exec(fs.readFileSync(MIGRATION, "utf8"));   // re-runnable
  check("migration applies twice", true);

  const U = {};
  for (const n of ["alice", "bob", "cara", "dan", "eve"]) {
    U[n] = (await db.query("insert into auth.users (id, email) values (gen_random_uuid(), $1) returning id", [`${n}@example.com`])).rows[0].id;
  }
  check("sign-up trigger creates profiles", (await db.query("select count(*)::int n from public.profiles")).rows[0].n === 5);

  // run SQL as a signed-in user (role authenticated + JWT subject), as PostgREST does
  const as = async (user, sql, params = []) => {
    await db.exec("reset role");
    await db.query("select set_config('request.jwt.claim.sub', $1, false)", [user ? U[user] : ""]);
    await db.exec(user === "anon" ? "set role anon" : "set role authenticated");
    try { return (await db.query(sql, params)).rows; } finally { await db.exec("reset role"); }
  };
  const fails = async (user, sql, params = []) => { try { await as(user, sql, params); return false; } catch (e) { return e.message; } };
  const app = (name, nodes, extra = {}) => JSON.stringify({ name, tech: "Solar", mw: 200, radius_mi: 10,
    sites: nodes.map((n, k) => ({ label: `Site ${k + 1}`, lat: 33 + k / 10, lon: -101, bus_node: n, chosen: k === 0,
      estimate: { nearby: 0.3, model: 0.25 } })), ...extra });

  // own data
  const a1 = (await as("alice", "select public.save_application($1::jsonb) r", [app("Alice solar", [100, 200])]))[0].r;
  check("save returns id and two sites", a1.id && a1.sites.length === 2);
  const list = await as("alice", "select * from public.list_applications()");
  check("owner lists it with 2 sites", list.length === 1 && list[0].n_sites === 2, JSON.stringify(list));
  const got = (await as("alice", "select public.get_application($1) r", [a1.id]))[0].r;
  check("get returns sites in order, first chosen", got.sites[0].label === "Site 1" && got.sites[0].chosen && !got.sites[1].chosen && got.sites[0].estimate.nearby === 0.3);
  check("other user lists nothing", (await as("bob", "select * from public.list_applications()")).length === 0);
  check("other user cannot get it", (await as("bob", "select public.get_application($1) r", [a1.id]))[0].r === null);
  check("other user sees no rows in the tables", (await as("bob", "select count(*)::int n from public.applications"))[0].n === 0
    && (await as("bob", "select count(*)::int n from public.application_sites"))[0].n === 0);
  await as("bob", "select public.delete_application($1)", [a1.id]);
  check("other user cannot delete it", (await as("alice", "select count(*)::int n from public.applications"))[0].n === 1);
  const hijack = await fails("bob", "select public.save_application($1::jsonb)", [JSON.stringify({ id: a1.id, name: "mine now", sites: [] })]);
  check("other user cannot overwrite it", !!hijack && (await as("alice", "select name from public.applications"))[0].name === "Alice solar", hijack);
  const steal = await fails("bob", "select public.save_application($1::jsonb)", [JSON.stringify({ name: "x", sites: [{ id: a1.sites[0].id, lat: 1, lon: 1 }] })]);
  check("other user cannot take over a site by id", !!steal, steal);

  // update replaces the site list, keeping ids that are sent back
  const upd = JSON.parse(app("Alice solar v2", [100]));
  upd.id = a1.id; upd.sites[0].id = a1.sites[0].id; upd.sites.push({ label: "New", lat: 34, lon: -100, bus_node: 300 });
  const a1b = (await as("alice", "select public.save_application($1::jsonb) r", [JSON.stringify(upd)]))[0].r;
  const got2 = (await as("alice", "select public.get_application($1) r", [a1.id]))[0].r;
  check("save replaces sites (100 kept, 200 dropped, 300 added)", a1b.sites[0].id === a1.sites[0].id
    && JSON.stringify(got2.sites.map((s) => s.bus_node)) === "[100,300]" && got2.name === "Alice solar v2", JSON.stringify(got2.sites));

  // "reviewed by N": others only, 3 or more
  await as("bob", "select public.save_application($1::jsonb)", [app("Bob", [100])]);
  await as("cara", "select public.save_application($1::jsonb)", [app("Cara", [100, 300])]);
  const two = await as("alice", "select * from public.site_interest(array[100, 300]::bigint[])");
  check("below 3 other applicants: nothing shown", two.length === 0, JSON.stringify(two));
  await as("dan", "select public.save_application($1::jsonb)", [app("Dan", [100])]);
  const three = await as("alice", "select * from public.site_interest(array[100, 300]::bigint[])");
  check("3 other applicants at node 100 are counted", three.length === 1 && Number(three[0].bus_node) === 100 && three[0].applicants === 3, JSON.stringify(three));
  const bobView = await as("bob", "select * from public.site_interest(array[100]::bigint[])");
  check("the caller is never counted (bob sees alice, cara, dan)", bobView.length === 1 && bobView[0].applicants === 3);
  await as("dan", "select public.save_application($1::jsonb)", [app("Dan 2", [100])]);
  check("a second application by the same user counts once", (await as("alice", "select * from public.site_interest(array[100]::bigint[])"))[0].applicants === 3);
  await as("dan", "update public.applications set status = 'archived'");
  check("archived applications are not counted", (await as("alice", "select * from public.site_interest(array[100]::bigint[])")).length === 0);
  await as("dan", "update public.applications set status = 'screening'");

  // visible applicants (give to get)
  check("invisible caller sees no one", (await as("alice", "select * from public.peers_at(100)")).length === 0);
  await as("alice", "select public.save_profile($1::jsonb)", [JSON.stringify({ display_name: "Alice", company: "SunCo", visible_to_peers: true })]);
  await as("bob", "select public.save_profile($1::jsonb)", [JSON.stringify({ display_name: "Bob", company: "WindCo", visible_to_peers: true })]);
  await as("eve", "select public.save_profile($1::jsonb)", [JSON.stringify({ display_name: "Eve", company: "Spy Ltd", visible_to_peers: true })]);
  const peers = await as("alice", "select * from public.peers_at(100)");
  check("visible caller sees only visible peers at the node (bob, not cara or dan)", peers.length === 1 && peers[0].display_name === "Bob", JSON.stringify(peers));
  check("visible user without a site at the node sees no one", (await as("eve", "select * from public.peers_at(100)")).length === 0);
  const prof = (await as("alice", "select public.get_profile() r"))[0].r;
  check("profile round-trips", prof.company === "SunCo" && prof.visible_to_peers === true);

  // introductions
  const intro = (await as("alice", "select public.request_intro($1, 100, 'Co-fund the 345 kV upgrade?') r", [U.bob]))[0].r;
  check("intro request to a visible peer works", !!intro);
  const toCara = await fails("alice", "select public.request_intro($1, 100, 'hi')", [U.cara]);
  check("intro request to an invisible user is refused", !!toCara, toCara);
  const bobIn = await as("bob", "select * from public.my_intros()");
  check("recipient sees it, without the sender's email yet", bobIn.length === 1 && bobIn[0].direction === "received" && bobIn[0].other_email === null && bobIn[0].other_name === "Alice");
  const notMine = await fails("alice", "select public.answer_intro($1, true)", [intro]);
  check("only the recipient can answer", !!notMine, notMine);
  await as("bob", "select public.answer_intro($1, true)", [intro]);
  const aliceOut = await as("alice", "select * from public.my_intros()");
  check("after acceptance both see the other's email", aliceOut[0].status === "accepted" && aliceOut[0].other_email === "bob@example.com"
    && (await as("bob", "select * from public.my_intros()"))[0].other_email === "alice@example.com");
  check("third parties cannot read intro rows", (await as("cara", "select count(*)::int n from public.intro_requests"))[0].n === 0);

  // anonymous and signed-out callers
  const anon = await fails("anon", "select * from public.list_applications()");
  check("anonymous role cannot call the functions", !!anon && /permission denied/.test(anon), anon);
  const anonTable = await fails("anon", "select count(*) from public.applications");
  check("anonymous role cannot read the tables", !!anonTable, anonTable);
  const noUser = await fails(null, "select public.save_application($1::jsonb)", [app("x", [1])]);
  check("signed-out caller is refused", !!noUser && /not signed in/.test(noUser), noUser);
  const tooMany = await fails("alice", "select public.save_application($1::jsonb)", [app("big", Array.from({ length: 21 }, (_, k) => k))]);
  check("at most 20 sites per application", !!tooMany, tooMany);

  console.log(failed ? `\n${failed} check(s) FAILED` : "\nall checks passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error("ERROR", e); process.exit(1); });
