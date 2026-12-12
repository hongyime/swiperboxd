-- Server-side record of Letterboxd write-back attempts.
-- The extension remains the only writer to letterboxd.com; this table lets the
-- web app show Synced / Queued / Failed instead of claiming success blindly.

begin;

create table if not exists public.writeback_events (
  id bigserial primary key,
  user_id uuid not null references public.users(id) on delete cascade,
  movie_slug text not null,
  action text not null check (action in ('watchlist', 'log')),
  status text not null check (status in ('synced', 'queued', 'failed', 'unverified')),
  attempts int not null default 1 check (attempts >= 0),
  error text,
  extension_version text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (user_id, movie_slug, action)
);

create index if not exists idx_writeback_events_user
  on public.writeback_events(user_id, updated_at desc);

alter table public.writeback_events enable row level security;

revoke all on public.writeback_events from anon, authenticated;
grant select, insert, update, delete on public.writeback_events to service_role;
grant usage, select on sequence public.writeback_events_id_seq to service_role;

commit;
