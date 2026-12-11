-- Round-robin cursor for the daily user-history sync.
-- Without it the cron picked one user by day index, which caps the platform at
-- one refreshed account per day. Ordering by last_synced_at lets each run take
-- the stalest batch and stop on a time budget.

begin;

alter table public.users
  add column if not exists last_synced_at timestamptz;

create index if not exists idx_users_last_synced_at
  on public.users(last_synced_at asc nulls first)
  where letterboxd_session is not null;

commit;
