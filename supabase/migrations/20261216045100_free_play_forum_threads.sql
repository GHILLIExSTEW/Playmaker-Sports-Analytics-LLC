begin;

-- A capper owns the starter. The editable bot card is a separate message in that thread.
alter table public.plays add column free_play_thread_id text
  check (free_play_thread_id is null or (
    free_play_thread_id ~ '^[0-9]{1,20}$' and tracking_scope = 'capper' and ballot_message_id is null
  ));

create unique index plays_free_play_thread_id_idx on public.plays (free_play_thread_id)
  where free_play_thread_id is not null;

create or replace view public.display_plays with (security_invoker = true) as
  select p.* from public.plays p
  where p.created_at >= (select starts_at from public.tracking_display_settings where singleton);

commit;
