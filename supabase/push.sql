-- Push notifications: tells nigel's phone when expenses are waiting for approval.
-- Run once in Supabase > SQL Editor, after approval.sql (safe to run again).
-- The result shows PUSH_SECRET: copy it into the "push" function's secrets (see README).

create extension if not exists pg_net;

-- Phones that have notifications turned on. Only nigel can add or see them.
create table if not exists public.push_subscriptions (
  endpoint    text primary key check (endpoint like 'https://%'),
  p256dh      text        not null,
  auth        text        not null,
  created_at  timestamptz not null default now()
);

alter table public.push_subscriptions enable row level security;
grant select, insert, update, delete on public.push_subscriptions to authenticated;
revoke all on public.push_subscriptions from anon;

drop policy if exists "nigel's phones" on public.push_subscriptions;
create policy "nigel's phones" on public.push_subscriptions for all to authenticated
  using      ((auth.jwt() ->> 'email') = 'nigel@expenses.local')
  with check ((auth.jwt() ->> 'email') = 'nigel@expenses.local');

-- Password between the database and the function, made up here so it is never in the code
select vault.create_secret(replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', ''), 'push_secret')
where not exists (select 1 from vault.secrets where name = 'push_secret');

-- One push per save, however many expenses it contains. It carries everything that is waiting (newest 20 in detail),
-- so the phone can put its notifications, and with them the number on the icon, right.
create or replace function public.push_waiting()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  changed jsonb;
  phones  jsonb;
  waiting jsonb;
begin
  select jsonb_agg(id) into changed from (select id from new_rows where approved_at is null order by id desc limit 20) n;
  if changed is null then return null; end if;  -- nothing in this save needs approval

  select jsonb_agg(jsonb_build_object('endpoint', endpoint, 'p256dh', p256dh, 'auth', auth)) into phones
  from public.push_subscriptions;
  if phones is null then return null; end if;

  select jsonb_agg(jsonb_build_object('id', id, 'who', created_by, 'category', category, 'amount', amount,
                                      'comment', left(comment, 40), 'at', at) order by at desc, id desc) into waiting
  from (select *, coalesce(updated_at, created_at) as at from public.expenses
        where approved_at is null order by at desc, id desc limit 20) w;

  perform net.http_post(
    url     := 'https://eerfbykyngzxwxqgdhfu.supabase.co/functions/v1/push',
    headers := jsonb_build_object('Content-Type', 'application/json', 'x-push-secret',
                 (select decrypted_secret from vault.decrypted_secrets where name = 'push_secret')),
    body    := jsonb_build_object('phones', phones, 'changed', changed, 'items', waiting,
                 'total', (select count(*) from public.expenses where approved_at is null)),
    timeout_milliseconds := 10000
  );
  return null;
exception when others then  -- a push problem must never stop an expense being saved
  raise warning 'push_waiting: %', sqlerrm;
  return null;
end;
$$;
revoke all on function public.push_waiting() from public, anon, authenticated;

drop trigger if exists push_waiting_insert on public.expenses;
drop trigger if exists push_waiting_update on public.expenses;
create trigger push_waiting_insert after insert on public.expenses
  referencing new table as new_rows for each statement execute function public.push_waiting();
create trigger push_waiting_update after update on public.expenses
  referencing new table as new_rows for each statement execute function public.push_waiting();

select decrypted_secret as "PUSH_SECRET" from vault.decrypted_secrets where name = 'push_secret';
