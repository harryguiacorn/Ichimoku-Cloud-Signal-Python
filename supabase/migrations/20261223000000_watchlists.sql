-- Watchlists of signed-in users.
--
-- The site talks to these tables from the browser with the public anon key
-- and the user's session, so Row Level Security is what keeps every user to
-- their own rows. Visitors who are not signed in have no access at all: their
-- watchlist stays in the browser (assets/watchlist.js).
--
-- Apply with `supabase db push`, or paste this file into the SQL editor of
-- the Supabase dashboard. See docs/supabase_setup.md.

-- ---------------------------------------------------------------- watchlist

create table public.watchlist_items (
    user_id uuid not null default auth.uid()
        references auth.users (id) on delete cascade,
    -- As in the scan tables' Symbol column: AAPL, BRK-B, 0005.HK, ES=F,
    -- EUR_USD, ^GSPC, BTCUSD.
    symbol text not null
        check (symbol ~ '^[A-Za-z0-9._=^-]{1,24}$'),
    added_at timestamptz not null default now(),
    primary key (user_id, symbol)
);

comment on table public.watchlist_items is
    'Symbols a user starred on the scan pages.';

-- ------------------------------------------------------------------ limits

-- Generous caps, so one account cannot fill the database. Later migrations
-- reuse enforce_row_limit for their own tables.
create function public.enforce_row_limit()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
    row_limit integer := tg_argv[0]::integer;
    current_rows integer;
begin
    execute format(
        'select count(*) from %I.%I where user_id = $1',
        tg_table_schema,
        tg_table_name
    ) into current_rows using new.user_id;
    if current_rows >= row_limit then
        raise exception 'You can keep at most % entries here.', row_limit
            using errcode = 'check_violation';
    end if;
    return new;
end;
$$;

create trigger watchlist_items_limit
    before insert on public.watchlist_items
    for each row execute function public.enforce_row_limit('500');

-- ------------------------------------------------------------------ access

alter table public.watchlist_items enable row level security;

-- Supabase grants new tables to anon and authenticated; anon needs nothing.
revoke all on public.watchlist_items from anon;
revoke all on public.watchlist_items from authenticated;
grant select, insert, delete on public.watchlist_items to authenticated;

-- (select auth.uid()) is evaluated once per query rather than once per row.
create policy "Users read their own watchlist"
    on public.watchlist_items for select to authenticated
    using (user_id = (select auth.uid()));
create policy "Users add to their own watchlist"
    on public.watchlist_items for insert to authenticated
    with check (user_id = (select auth.uid()));
create policy "Users remove from their own watchlist"
    on public.watchlist_items for delete to authenticated
    using (user_id = (select auth.uid()));
