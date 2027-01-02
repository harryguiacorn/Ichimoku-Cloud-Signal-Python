# Supabase setup: accounts and watchlists

The site's accounts use [Supabase](https://supabase.com) Auth. A signed-in
user's watchlist is kept in the `watchlist_items` table, created by
`supabase/migrations/`. Until the steps below
are done, the account page says sign-up is not open yet, and the watchlist
still works but is kept only in each visitor's browser.

## 1. Create the project

1. Create a project at <https://supabase.com/dashboard>. Pick the region
   closest to most users.
2. Under **Project Settings → API**, note the **Project URL** and the
   **anon** (or **publishable**) key. Both are public by design: the browser
   can only do what Row Level Security allows. The **service_role** (or
   **secret**) key bypasses Row Level Security: never put it in the site or
   the repository.

## 2. Create the tables

Either paste each file in `supabase/migrations/`, in order
(`20261223000000_watchlists.sql`, then `20261230000000_delete_account.sql`),
into the dashboard's **SQL Editor** and run it, or with the
[Supabase CLI](https://supabase.com/docs/guides/cli):

```sh
supabase link --project-ref <project-ref>
supabase db push
```

This creates the table with Row Level Security on: a signed-in user can
read and change only their own rows, and visitors who are not signed in
cannot read or write anything. A watchlist holds at most 500 symbols.

`delete_my_account()` lets a signed-in user delete their own account from
the account page, which asks for their password first. It deletes their
`auth.users` row; every table of user data references it with
`on delete cascade`, so their rows go too. Signed-out visitors cannot call it.

## 3. Auth settings

Under **Authentication → URL Configuration**:

- **Site URL:** `https://ichimoku-cloud-signal-python.pages.dev`
- **Redirect URLs:** add
  `https://ichimoku-cloud-signal-python.pages.dev/account/` and
  `https://ichimoku-cloud-signal-python.pages.dev/account/reset`
  (the sign-up confirmation and password reset links land there).

Under **Authentication → Providers → Email**, keep **Confirm email** on.
Supabase's built-in email sender is limited to a few messages an hour; set
up custom SMTP under **Authentication → Emails** before opening sign-up to
the public.

## 4. Switch accounts on

Put the Project URL and the anon key in `assets/site.js`:

```js
const CONFIG = {
    supabaseUrl: "https://<project-ref>.supabase.co",
    supabaseAnonKey: "<anon or publishable key>"
};
```

Once deployed, the **Log in** button in the header opens sign-up and log-in.

## 5. Check it

1. Create an account on `/account/` and confirm it from the email.
2. Star a few symbols on a scan page. They appear under **Watchlist** on the
   account page, and in the dashboard's `watchlist_items` table.
3. Stars added before signing in are added to the account at the first
   sign-in. Signing out clears the account's copy from the browser.

## 6. Make an account an admin

An admin also sees the scan log on the status page. In the dashboard's
**SQL Editor**, with the account's own email:

```sql
update auth.users
set raw_app_meta_data = coalesce(raw_app_meta_data, '{}'::jsonb) || '{"role": "admin"}'::jsonb
where email = '<the account's email>'
returning email, raw_app_meta_data;
```

It must return one row. Reload the status page while signed in to that account.
To undo it, run the same with `raw_app_meta_data - 'role'`. Users cannot change
`app_metadata` themselves. The role only decides what the page shows: the log's
data comes from GitHub's public API, so it is not secret.

## Tests

The access rules are tested without a Supabase project, in PGlite (Postgres
compiled to WebAssembly), as part of CI:

```sh
cd supabase/tests && npm ci && npm test
node --test tests/js/*.test.mjs    # the watchlist script, from the repository root
```

A migration whose first line is `-- rls_test: skip` is left out of
`rls_test.mjs`, for migrations that are tested elsewhere.
