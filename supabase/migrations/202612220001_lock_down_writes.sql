-- The browser only talks to Supabase for sign-in; every change goes through
-- the API, which uses the service role. Direct writes skipped the API's checks
-- and audit log, and let any user edit their own profile's role and email.

-- 1) No direct writes for browser roles. Reads stay limited by RLS.
drop policy if exists "Users can update own profile" on public.profiles;
revoke insert, update, delete, truncate on all tables in schema public from anon, authenticated;

-- 2) Undo any profile email that no longer matches the account's real email.
-- (Roles can't be checked this way: review who has role = 'builder' by hand.)
update public.profiles p
set email = coalesce(u.email, '')
from auth.users u
where u.id = p.id and p.email is distinct from coalesce(u.email, '');

-- 3) Default categories for builders. The old function had never run: accounts
-- are created as supervisors and promoted afterwards, while its trigger only
-- watched inserts. It would also have failed, for lack of the enum cast.
create or replace function public.seed_default_categories(owner uuid)
returns void
language sql
security definer set search_path = public
as $$
  insert into public.categories (name, type, is_default, is_active, created_by)
  select d.name, d.type::public.category_type, true, true, owner
  from (values
    ('Materials', 'expense'),
    ('Labour', 'expense'),
    ('Equipment', 'expense'),
    ('Transport', 'expense'),
    ('Subcontractor', 'expense'),
    ('Permits and Fees', 'expense'),
    ('Utilities', 'expense'),
    ('Miscellaneous', 'expense'),
    ('Client payment', 'income'),
    ('Advance', 'income'),
    ('Loan', 'income'),
    ('Refund', 'income')
  ) as d(name, type)
  where not exists (
    select 1 from public.categories u
    where u.created_by = owner and u.site_id is null and lower(u.name) = lower(d.name)
  );
$$;

-- Not callable through the API: it writes on behalf of any user id.
revoke execute on function public.seed_default_categories(uuid) from public, anon, authenticated;

create or replace function public.seed_user_categories()
returns trigger
language plpgsql
security definer set search_path = public
as $$
begin
  if new.role = 'builder' then
    perform public.seed_default_categories(new.id);
  end if;
  return new;
end;
$$;

create trigger on_profile_promoted_seed_categories
  after update of role on public.profiles
  for each row
  when (new.role = 'builder' and old.role is distinct from new.role)
  execute procedure public.seed_user_categories();

-- 4) Existing builders who have no categories of their own get them now.
select public.seed_default_categories(p.id)
from public.profiles p
where p.role = 'builder'
  and not exists (
    select 1 from public.categories c where c.created_by = p.id and c.site_id is null
  );
