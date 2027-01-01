begin;

-- The public homepage teaser gets a number only; open Official selections stay member-only.
create function public.public_open_official_play_count()
returns integer
language sql stable security definer set search_path = ''
as $$
  select count(distinct p.message_id)::integer
  from public.plays p
  where p.tracking_scope = 'official' and p.message_id is not null
    and p.status = 'open' and p.settled_at is null
    and p.created_at >= (select starts_at from public.tracking_display_settings where singleton);
$$;
revoke all on function public.public_open_official_play_count() from public, anon, authenticated;
grant execute on function public.public_open_official_play_count() to anon, authenticated;

-- The Discord card artwork, limited to picks the member feed already allows (it rejects non-members).
create function public.member_pick_art(p_play_ids bigint[])
returns table (play_id bigint, badge_base64 text, badge_label text)
language sql stable security definer set search_path = ''
as $$
  select a.play_id, a.badge_base64, a.badge_label
  from public.member_current_picks(null, null) pick
  join public.play_card_assets a on a.play_id = pick.id
  where pick.id = any(p_play_ids[1:50]);
$$;
revoke all on function public.member_pick_art(bigint[]) from public, anon, authenticated;
grant execute on function public.member_pick_art(bigint[]) to authenticated;

commit;
