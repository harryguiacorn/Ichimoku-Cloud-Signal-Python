// Row Level Security and limits of supabase/migrations, checked in PGlite
// (Postgres compiled to WebAssembly), with the parts of a Supabase project the
// migrations rely on stubbed: the auth schema, auth.uid() and the anon and
// authenticated roles with Supabase's default grants.
//
//   cd supabase/tests && npm ci && npm test
//
// A migration whose first line is SKIP is not applied: it belongs to another
// schema built on this one, with its own tests.
import { PGlite } from "@electric-sql/pglite";
import { readdirSync, readFileSync } from "node:fs";

const SKIP = "-- rls_test: skip";
const MIGRATIONS = new URL("../migrations/", import.meta.url);
const migrations = readdirSync(MIGRATIONS).filter(name => name.endsWith(".sql")).sort()
    .map(name => readFileSync(new URL(name, MIGRATIONS), "utf8"))
    .filter(sql => sql.split("\n", 1)[0].trim() !== SKIP);
const db = new PGlite();
const ALICE = "11111111-1111-1111-1111-111111111111";
const BOB = "22222222-2222-2222-2222-222222222222";

// What a Supabase project provides before any migration.
await db.exec(`
  create role anon nologin; create role authenticated nologin;
  create schema auth;
  create table auth.users (id uuid primary key);
  create function auth.uid() returns uuid language sql stable as
    $$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
  grant usage on schema auth, public to anon, authenticated;
  grant execute on function auth.uid() to anon, authenticated;
  alter default privileges in schema public grant all on tables to anon, authenticated;
  alter default privileges in schema public grant all on sequences to anon, authenticated;
  insert into auth.users values ('${ALICE}'), ('${BOB}');
`);
for (const migration of migrations) await db.exec(migration);

let failures = 0;
const as = async (role, user, sql) => {
  await db.exec(`reset role; select set_config('request.jwt.claim.sub', '${user ?? ""}', false); set role ${role};`);
  try { return { rows: (await db.query(sql)).rows }; }
  catch (error) { return { error: error.message }; }
  finally { await db.exec("reset role"); }
};
const check = (label, ok, detail) => {
  console.log(`${ok ? "ok  " : "FAIL"} ${label}${ok ? "" : `  -> ${JSON.stringify(detail)}`}`);
  if (!ok) failures++;
};

// Watchlist
let r = await as("authenticated", ALICE, `insert into watchlist_items (symbol) values ('AAPL'), ('BRK-B'), ('0005.HK'), ('ES=F'), ('EUR_USD'), ('^GSPC') returning user_id`);
check("alice stars symbols; user_id defaults to her", !r.error && r.rows.every(x => x.user_id === ALICE), r);
r = await as("authenticated", BOB, `insert into watchlist_items (symbol) values ('MSFT')`);
check("bob stars a symbol", !r.error, r);
r = await as("authenticated", ALICE, `select symbol from watchlist_items order by symbol`);
check("alice sees only her symbols", r.rows?.length === 6 && !r.rows.some(x => x.symbol === "MSFT"), r);
r = await as("authenticated", ALICE, `insert into watchlist_items (user_id, symbol) values ('${BOB}', 'TSLA')`);
check("alice cannot add to bob's list", /row-level security/.test(r.error ?? ""), r);
r = await as("authenticated", ALICE, `delete from watchlist_items where symbol = 'MSFT' returning symbol`);
check("alice cannot delete bob's symbol", r.rows?.length === 0, r);
r = await as("authenticated", ALICE, `update watchlist_items set user_id = '${BOB}'`);
check("watchlist rows cannot be updated", /permission denied/.test(r.error ?? ""), r);
r = await as("authenticated", ALICE, `insert into watchlist_items (symbol) values ('AAPL')`);
check("duplicate symbol rejected", /duplicate key/.test(r.error ?? ""), r);
r = await as("authenticated", ALICE, `insert into watchlist_items (symbol) values ('<script>')`);
check("odd symbol rejected", /check constraint/.test(r.error ?? ""), r);
r = await as("anon", null, `select * from watchlist_items`);
check("anon cannot read", /permission denied/.test(r.error ?? ""), r);
r = await as("anon", null, `insert into watchlist_items (user_id, symbol) values ('${ALICE}', 'X')`);
check("anon cannot write", /permission denied/.test(r.error ?? ""), r);
r = await as("authenticated", ALICE, `delete from watchlist_items where symbol = 'AAPL' returning symbol`);
check("alice removes her symbol", r.rows?.length === 1, r);

// Limit (500), also within one statement.
r = await as("authenticated", BOB, `insert into watchlist_items (symbol) select 'B' || g from generate_series(1, 600) g`);
check("one statement cannot pass the 500 cap", /at most 500/.test(r.error ?? ""), r);
// Alice has 5 symbols: 495 more reach the cap.
r = await as("authenticated", ALICE, `insert into watchlist_items (symbol) select 'S' || g from generate_series(1, 495) g`);
check("alice fills her watchlist to 500", !r.error, r);
r = await as("authenticated", ALICE, `insert into watchlist_items (symbol) values ('ONEMORE')`);
check("501st symbol rejected", /at most 500/.test(r.error ?? ""), r);
r = await as("authenticated", BOB, `insert into watchlist_items (symbol) values ('AMZN')`);
check("bob is not affected by alice's count", !r.error, r);

// Account deletion: delete_my_account() deletes the caller's auth.users
// row, and the cascade deletes their rows.
r = await as("anon", null, `select public.delete_my_account()`);
check("anon cannot call delete_my_account", /permission denied/.test(r.error ?? ""), r);
r = await as("authenticated", null, `select public.delete_my_account()`);
check("delete_my_account needs a signed-in user", /Sign in to delete/.test(r.error ?? ""), r);
r = await as("authenticated", ALICE, `select public.delete_my_account()`);
check("alice deletes her own account", !r.error, r);
r = await db.query(`select id from auth.users`);
check("only alice's user row is gone", r.rows.length === 1 && r.rows[0].id === BOB, r.rows);
r = await db.query(`select count(*) w from watchlist_items where user_id = '${ALICE}'`);
check("deleting the account deletes its rows", Number(r.rows[0].w) === 0, r.rows);
r = await db.query(`select count(*) w from watchlist_items where user_id = '${BOB}'`);
check("bob's rows stay", Number(r.rows[0].w) > 0, r.rows);

console.log(failures ? `${failures} FAILED` : "all passed");
process.exit(failures ? 1 : 0);
