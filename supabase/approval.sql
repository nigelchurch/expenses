-- Approval of expenses. Run once in Supabase > SQL Editor (safe to run again).
-- approved_at empty = still waiting for nigel. The database decides this itself, whatever the app sends:
--   nigel adds or changes an expense   -> approved
--   anyone else adds or changes one    -> needs approval (again)
-- Deleting is unchanged: any signed-in user can delete.

-- Everything already in the table when this first runs counts as approved (the default fills the existing rows).
alter table public.expenses add column if not exists approved_at timestamptz default now();
alter table public.expenses alter column approved_at drop default;

create or replace function public.set_expense_approval()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
  who text := lower(auth.jwt() ->> 'email');
begin
  if who = 'nigel@expenses.local' then
    new.approved_at := now();
  elsif who is not null then
    new.approved_at := null;
  elsif tg_op = 'INSERT' then  -- added by hand in the Supabase dashboard
    new.approved_at := coalesce(new.approved_at, now());
  end if;
  return new;
end;
$$;

drop trigger if exists expense_approval on public.expenses;
create trigger expense_approval before insert or update on public.expenses
  for each row execute function public.set_expense_approval();

-- Check: "waiting" should be 0 straight after the first run.
select count(*) as expenses, count(*) filter (where approved_at is null) as waiting from public.expenses;
