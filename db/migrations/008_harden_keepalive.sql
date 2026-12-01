-- Harden keepalive after 001. The keepalive workflow authenticates with the
-- service_role key, so no anon/authenticated access to the RPC or table is needed.
revoke execute on function public.keep_alive_ping() from public, anon, authenticated;
grant execute on function public.keep_alive_ping() to service_role;

drop policy if exists "Allow keepalive for all" on public.keepalive_logs;
revoke select, insert on public.keepalive_logs from anon, authenticated;
grant select, insert, delete on public.keepalive_logs to service_role;
