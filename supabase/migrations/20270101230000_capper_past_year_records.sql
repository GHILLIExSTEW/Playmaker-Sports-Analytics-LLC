-- Lets the website show a finished year's capper records after the January 1 reset.
create or replace function public.capper_record_results(p_year integer)
returns table (created_at timestamptz, settled_at timestamptz, sport text, capper text,
  avatar_url text, selection text, odds integer, units numeric, status text, net_units numeric,
  tracking_scope text, capper_record boolean, analysis text, record_type text)
language sql stable security definer set search_path = '' as $$
  select p.created_at, f.settled_at, coalesce(nullif(btrim(s.name), ''), 'Other'),
    coalesce(nullif(btrim(u.display_name), ''), 'Playmaker Picks'),
    case when u.public_avatar_url like 'https://%' then u.public_avatar_url end,
    coalesce((select string_agg(nullif(btrim(l.selection), ''), ' / ' order by l.leg_number)
              from public.play_legs l where l.play_id = p.id), nullif(btrim(p.team_name), ''), 'Official play'),
    p.odds, r.units, r.status, r.net_units, p.tracking_scope, true, coalesce(i.justification, ''), r.record_type
  from public.capper_record_entries r
  join public.plays p on p.id = r.play_id
  join public.play_first_settlements f on f.play_id = r.play_id
  join public.users u on u.id = r.capper_id
  left join public.sports s on s.id = p.sport_id
  left join public.play_insights i on i.play_id = p.id
  where r.record_year = p_year
  order by f.settled_at desc, p.id, r.capper_id;
$$;
revoke all on function public.capper_record_results(integer) from public;
grant execute on function public.capper_record_results(integer) to anon, authenticated, service_role;
