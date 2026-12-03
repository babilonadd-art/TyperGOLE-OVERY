-- BTTS DUBLE private mobile feed
create table if not exists public.mobile_feed (
  id smallint primary key check (id = 1),
  payload jsonb not null,
  updated_at timestamptz not null default now()
);

alter table public.mobile_feed enable row level security;
revoke all on public.mobile_feed from anon;
revoke all on public.mobile_feed from authenticated;
grant select on public.mobile_feed to authenticated;

drop policy if exists "signed in users can read BTTS feed" on public.mobile_feed;
create policy "signed in users can read BTTS feed"
  on public.mobile_feed
  for select
  to authenticated
  using (auth.uid() is not null);

-- No client INSERT/UPDATE/DELETE policy exists. Only the server-side service role
-- used by the private bot workflow can publish the feed.
