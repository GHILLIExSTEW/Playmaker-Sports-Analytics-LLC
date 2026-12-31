-- Opt-in memories belong to one member and one research thread. Only the bot service role may access them.
begin;

create table public.research_memories (
  thread_id bigint not null,
  user_id bigint not null,
  enabled boolean not null default false,
  version bigint not null default 0,
  memories jsonb not null default '[]'::jsonb,
  suggestions jsonb not null default '[]'::jsonb,
  primary key (thread_id, user_id),
  check (jsonb_typeof(memories) = 'array' and jsonb_array_length(memories) <= 20),
  check (jsonb_typeof(suggestions) = 'array' and jsonb_array_length(suggestions) <= 5)
);

alter table public.research_memories enable row level security;
revoke all on public.research_memories from public, anon, authenticated;
grant all on public.research_memories to service_role;

commit;
