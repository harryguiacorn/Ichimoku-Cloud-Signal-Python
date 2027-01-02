-- Self-service account deletion: a signed-in user deletes their own account.
--
-- Every table holding a user's data references auth.users with
-- "on delete cascade", so deleting the auth.users row removes their
-- watchlist (and, in the Pro schema, alert rules, saved screens, the
-- "What changed" snapshot and the subscription row) in the same transaction.
--
-- security definer: the function runs as its owner (postgres), which may
-- delete from auth.users; it deletes only the row of the caller, auth.uid().
-- The account page asks for the password again before calling it.
create or replace function public.delete_my_account()
returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
    me uuid := auth.uid();
begin
    if me is null then
        raise exception 'Sign in to delete your account.' using errcode = '42501';
    end if;
    delete from auth.users where id = me;
end;
$$;

revoke all on function public.delete_my_account() from public, anon;
grant execute on function public.delete_my_account() to authenticated;
