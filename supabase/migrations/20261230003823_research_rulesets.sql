-- Markdown rulesets for the research desk. Personal rules belong to one research thread; shared rules apply
-- everywhere once an Owner publishes or approves them. The bot (service_role) is the only reader and writer.
begin;

create table if not exists public.research_rulesets (
  id bigint generated always as identity primary key,
  shared boolean not null,
  thread_id bigint,
  author_id bigint not null,
  name text not null check (char_length(name) between 1 and 100),
  content text not null check (char_length(content) between 1 and 4000),
  status text not null check (status in ('pending', 'active', 'rejected', 'removed')),
  created_at timestamptz not null default now(),
  decided_by bigint,
  decided_at timestamptz,
  check (shared = (thread_id is null)),
  check (shared or status in ('active', 'removed'))
);

alter table public.research_rulesets enable row level security;
revoke all on public.research_rulesets from public, anon, authenticated;
grant all on public.research_rulesets to service_role;
grant usage, select on sequence public.research_rulesets_id_seq to service_role;

commit;
