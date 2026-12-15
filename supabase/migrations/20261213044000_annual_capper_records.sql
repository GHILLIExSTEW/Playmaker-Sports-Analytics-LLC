begin;

create table public.play_first_settlements (
  play_id bigint primary key references public.plays(id) on delete cascade,
  settled_at timestamptz not null
);
alter table public.play_first_settlements enable row level security;
revoke all on public.play_first_settlements from public, anon, authenticated;
grant select on public.play_first_settlements to service_role;

create function public.keep_first_settlement() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.play_first_settlements values (new.id, new.settled_at)
  on conflict (play_id) do nothing;
  return null;
end;
$$;
revoke all on function public.keep_first_settlement() from public, anon, authenticated;
create trigger keep_first_settlement after insert or update of status, settled_at
on public.plays for each row when (new.settled_at is not null and new.status in ('win', 'loss', 'void', 'partial'))
execute function public.keep_first_settlement();
insert into public.play_first_settlements
select id, settled_at from public.plays where settled_at is not null and status in ('win', 'loss', 'void', 'partial');

-- A later year's /capper_start or shared cutoff must not erase a finished year's record.
lock table public.tracking_display_settings, public.capper_tracking_settings in share row exclusive mode;
create table public.capper_record_cutoffs (
  scope text not null, -- 'shared' or the stable internal user ID
  effective_year integer not null,
  starts_at timestamptz not null,
  primary key (scope, effective_year)
);
alter table public.capper_record_cutoffs enable row level security;
revoke all on public.capper_record_cutoffs from public, anon, authenticated;
insert into public.capper_record_cutoffs
select 'shared', 1, starts_at from public.tracking_display_settings where singleton
union all
select user_id::text, 1, starts_at::timestamp at time zone 'America/New_York'
from public.capper_tracking_settings;

create function public.track_annual_record_cutoff() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  key text;
  cutoff timestamptz;
begin
  if tg_table_name = 'tracking_display_settings' then
    key := 'shared';
    cutoff := coalesce(new.starts_at, 'infinity'::timestamptz);
  else
    key := coalesce(new.user_id, old.user_id)::text;
    cutoff := coalesce(new.starts_at::timestamp at time zone 'America/New_York', '-infinity'::timestamptz);
  end if;
  insert into public.capper_record_cutoffs values
    (key, extract(year from now() at time zone 'America/New_York')::integer, cutoff)
  on conflict (scope, effective_year) do update set starts_at = excluded.starts_at;
  return null;
end;
$$;
revoke all on function public.track_annual_record_cutoff() from public, anon, authenticated;
create trigger record_capper_cutoff after insert or update or delete on public.capper_tracking_settings
for each row execute function public.track_annual_record_cutoff();
create trigger record_shared_cutoff after insert or update or delete on public.tracking_display_settings
for each row execute function public.track_annual_record_cutoff();

create view public.capper_record_entries with (security_invoker = true) as
with published as (
  select distinct on (p.message_id, p.tracking_scope) p.id, p.user_id, p.odds, p.units, p.status,
    p.created_at, p.team_approval, p.ballot_message_id, p.tracking_scope, y.record_year
  from public.plays p join public.play_first_settlements f on f.play_id = p.id
  cross join lateral (select extract(year from f.settled_at at time zone 'America/New_York')::integer as record_year) y
  where p.message_id is not null and p.settled_at is not null
    and p.status in ('win', 'loss', 'void', 'partial')
    and p.created_at >= (select c.starts_at from public.capper_record_cutoffs c
      where c.scope = 'shared' and c.effective_year <= y.record_year order by c.effective_year desc limit 1)
    and (p.tracking_scope <> 'capper' or p.created_at >= coalesce((select c.starts_at from public.capper_record_cutoffs c
      where c.scope = p.user_id::text and c.effective_year <= y.record_year order by c.effective_year desc limit 1), '-infinity'::timestamptz))
    and ((p.tracking_scope = 'capper' and p.units <= 3) or
         (p.tracking_scope = 'official' and p.created_at >= '2026-10-15T00:00:00-04:00'::timestamptz))
  order by p.message_id, p.tracking_scope, p.id
), attributed as (
  select p.id as play_id, p.user_id as capper_id, p.record_year, 'authored'::text as record_type,
    p.units, p.odds, p.status, p.created_at
  from published p where p.tracking_scope = 'capper'
  union all
  select p.id, u.id, p.record_year, case when a.is_author then 'authored' else 'tailed' end,
    case when a.is_author then p.units else least(p.units, 1) end, p.odds, p.status, p.created_at
  from published p
  cross join lateral jsonb_each_text(p.team_approval -> 'voter_choices') v
  join public.users u on u.discord_user_id = v.key
  left join public.capper_ballots b on b.message_id = p.ballot_message_id
  cross join lateral (select v.key = coalesce(p.team_approval ->> 'author_id', b.author_id)
                             or p.user_id = u.id as is_author) a
  where p.tracking_scope = 'official' and v.value = 'yes'
    and p.created_at >= coalesce((select c.starts_at from public.capper_record_cutoffs c
      where c.scope = u.id::text and c.effective_year <= p.record_year order by c.effective_year desc limit 1), '-infinity'::timestamptz)
)
select r.*, case r.status when 'loss' then -r.units when 'void' then 0::numeric
  else round(r.units * (case when r.odds > 0 then r.odds::numeric / 100 else 100::numeric / abs(r.odds) end)
                     * (case when r.status = 'partial' then 0.5 else 1 end), 2) end as net_units
from attributed r;

create view public.capper_annual_totals with (security_invoker = true) as
select capper_id, record_year, record_type, count(*) as settled_plays,
  count(*) filter (where status = 'win') as wins, count(*) filter (where status = 'loss') as losses,
  count(*) filter (where status = 'void') as voids, count(*) filter (where status = 'partial') as partials,
  sum(units) as units_risked, sum(net_units) as net_units
from public.capper_record_entries group by capper_id, record_year, record_type;
revoke all on public.capper_record_entries, public.capper_annual_totals from public, anon, authenticated;
grant select on public.capper_record_cutoffs, public.capper_record_entries, public.capper_annual_totals to service_role;

create function public.current_capper_record_results()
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
  where r.record_year = extract(year from now() at time zone 'America/New_York')
  order by f.settled_at desc, p.id, r.capper_id;
$$;
revoke all on function public.current_capper_record_results() from public;
grant execute on function public.current_capper_record_results() to anon, authenticated, service_role;

commit;
