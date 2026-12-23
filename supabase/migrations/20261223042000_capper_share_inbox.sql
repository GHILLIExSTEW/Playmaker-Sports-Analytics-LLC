begin;

create table public.capper_share_inboxes (
  forum_id text primary key check (forum_id ~ '^[0-9]{1,20}$'),
  thread_id text not null check (thread_id = 'sending' or thread_id ~ '^[0-9]{1,20}$')
);

create table public.capper_share_entries (
  message_id text primary key check (message_id ~ '^[0-9]{1,20}$'),
  thread_id text not null check (thread_id ~ '^[0-9]{1,20}$'),
  author_id text not null check (author_id ~ '^[0-9]{1,20}$'),
  submitted_at timestamptz not null,
  state text not null check (state in ('awaiting', 'prompting', 'ready', 'sending', 'created', 'cancelled', 'cleaned')),
  prompt_id text check (prompt_id is null or prompt_id ~ '^[0-9]{1,20}$'),
  target_thread_id text unique check (target_thread_id is null or target_thread_id ~ '^[0-9]{1,20}$'),
  play_id bigint references public.plays(id) on delete restrict,
  kind text check (kind is null or kind in ('official', 'free')),
  dispatch_state text not null default 'pending' check (dispatch_state in ('pending', 'sending', 'done'))
);

alter table public.capper_share_inboxes enable row level security;
alter table public.capper_share_entries enable row level security;
revoke all on public.capper_share_inboxes, public.capper_share_entries from public, anon, authenticated;
grant select, insert, update on public.capper_share_inboxes, public.capper_share_entries to service_role;

create function public.bind_shared_free_play(p_thread_id text, p_author_id text, p_play_id bigint)
returns boolean language plpgsql security definer set search_path = '' as $$
begin
  update public.capper_share_entries
  set play_id = p_play_id
  where target_thread_id = p_thread_id and author_id = p_author_id
    and kind = 'free' and state = 'created' and (play_id is null or play_id = p_play_id);
  return found;
end;
$$;
revoke all on function public.bind_shared_free_play(text, text, bigint) from public, anon, authenticated;
grant execute on function public.bind_shared_free_play(text, text, bigint) to service_role;

create function public.cancel_shared_slip(p_thread_id text, p_author_id text)
returns boolean language plpgsql security definer set search_path = '' as $$
begin
  update public.capper_share_entries e
  set state = 'cancelled'
  where e.target_thread_id = p_thread_id and e.author_id = p_author_id
    and e.state = 'created' and e.play_id is null
    and not exists (select 1 from public.plays p where p.ballot_message_id = e.target_thread_id);
  return found;
end;
$$;
revoke all on function public.cancel_shared_slip(text, text) from public, anon, authenticated;
grant execute on function public.cancel_shared_slip(text, text) to service_role;

commit;
