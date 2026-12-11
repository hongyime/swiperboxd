-- Scrape pipeline: queued jobs, run history, and explicit metadata state.
-- The queue lets a GitHub Actions worker (residential or hosted runner) pull
-- work instead of scraping everything in one serverless request.

begin;

alter table public.movies
  add column if not exists metadata_status text not null default 'placeholder';

update public.movies
  set metadata_status = case
    when coalesce(synopsis, '') <> '' and coalesce(poster_url, '') <> '' then 'complete'
    else 'placeholder'
  end
  where metadata_status = 'placeholder';

create index if not exists idx_movies_metadata_status
  on public.movies(metadata_status);

create table if not exists public.scrape_jobs (
  id bigserial primary key,
  kind text not null check (kind in ('list_members', 'film_metadata', 'list_discovery')),
  target text not null,
  payload jsonb not null default '{}'::jsonb,
  priority int not null default 100,
  status text not null default 'pending' check (status in ('pending', 'running', 'done', 'failed')),
  attempts int not null default 0,
  last_error text,
  next_run_at timestamptz not null default now(),
  locked_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (kind, target)
);

create index if not exists idx_scrape_jobs_claim
  on public.scrape_jobs(status, next_run_at, priority, id);

create table if not exists public.scrape_runs (
  id uuid primary key default gen_random_uuid(),
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  trigger_source text,
  host text,
  status text not null default 'running' check (status in ('running', 'ok', 'partial', 'failed')),
  jobs_done int not null default 0,
  jobs_failed int not null default 0,
  films_upserted int not null default 0,
  lists_updated int not null default 0,
  errors jsonb not null default '[]'::jsonb
);

create index if not exists idx_scrape_runs_started
  on public.scrape_runs(started_at desc);

-- Atomically claim pending work. SKIP LOCKED lets multiple workers share the
-- queue without handing the same job to two runners.
create or replace function public.claim_scrape_jobs(p_kind text, p_limit int)
returns setof public.scrape_jobs
language plpgsql
security definer
as $$
begin
  return query
  with picked as (
    select id
    from public.scrape_jobs
    where status = 'pending'
      and next_run_at <= now()
      and (p_kind is null or kind = p_kind)
    order by priority asc, id asc
    limit greatest(p_limit, 0)
    for update skip locked
  )
  update public.scrape_jobs j
  set status = 'running',
      locked_at = now(),
      attempts = j.attempts + 1,
      updated_at = now()
  from picked
  where j.id = picked.id
  returning j.*;
end;
$$;

revoke execute on function public.claim_scrape_jobs(text, int) from public, anon, authenticated;
grant execute on function public.claim_scrape_jobs(text, int) to service_role;

alter table public.scrape_jobs enable row level security;
alter table public.scrape_runs enable row level security;

revoke all on public.scrape_jobs from anon, authenticated;
revoke all on public.scrape_runs from anon, authenticated;
grant select, insert, update, delete on public.scrape_jobs to service_role;
grant select, insert, update, delete on public.scrape_runs to service_role;
grant usage, select on sequence public.scrape_jobs_id_seq to service_role;

commit;
