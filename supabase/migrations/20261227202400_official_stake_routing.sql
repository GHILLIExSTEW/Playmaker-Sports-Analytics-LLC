-- Restrict new official confirmations without changing existing play records.
begin;

create or replace function public.open_capper_slip_v3(
  p_message_id text, p_author_id text, p_roster text[], p_parsed jsonb, p_start timestamptz
)
returns jsonb language plpgsql security definer set search_path = ''
as $$
declare
  b public.capper_ballots; lead_id text; lead_day date; leg jsonb;
  entry_payout jsonb; multiplier numeric; payout_odds integer; expected_odds integer;
begin
  select * into b from public.capper_ballots where message_id = p_message_id for update;
  if not found or b.policy_version is distinct from 'slip-v3' or b.state <> 'pending'
     or b.event_starts_at is not null or b.review_message_id is null
     or b.review ->> 'author_id' is distinct from p_author_id then
    raise exception 'This slip is not awaiting author confirmation.';
  end if;
  if p_roster is null or cardinality(p_roster) < 2
     or array_position(p_roster, null) is not null
     or exists(select 1 from unnest(p_roster) id where id !~ '^[0-9]{1,20}$')
     or (select count(distinct id) from unnest(p_roster) id) <> cardinality(p_roster)
     or not (p_author_id = any(p_roster)) then
    raise exception 'A verified active roster including the author and another capper is required.';
  end if;
  if p_start is null or p_start <= clock_timestamp() then
    raise exception 'The earliest event must be in the future.';
  end if;
  if jsonb_typeof(p_parsed -> 'legs') is distinct from 'array'
     or jsonb_array_length(p_parsed -> 'legs') not between 1 and 10
     or coalesce(p_parsed ->> 'units', '') !~ '^[0-9]+([.][0-9]+)?$'
     or (p_parsed ->> 'units')::numeric not between 1.75 and 3
     or mod((p_parsed ->> 'units')::numeric * 4, 1) <> 0 then
    raise exception 'Confirm 1-10 legs and an author stake from 1.75u to 3u in 0.25u steps.';
  end if;

  entry_payout := p_parsed -> 'entry_payout';
  if entry_payout is not null and entry_payout <> 'null'::jsonb then
    if jsonb_typeof(entry_payout) is distinct from 'object'
       or entry_payout ->> 'type' is distinct from 'fixed'
       or coalesce(entry_payout ->> 'multiplier', '') !~ '^[0-9]+([.][0-9]+)?$'
       or coalesce(entry_payout ->> 'american_odds', '') !~ '^-?[0-9]+$' then
      raise exception 'Only a confirmed fixed whole-entry payout can be priced.';
    end if;
    multiplier := (entry_payout ->> 'multiplier')::numeric;
    payout_odds := (entry_payout ->> 'american_odds')::integer;
    if multiplier <= 1 or payout_odds = 0 then
      raise exception 'The fixed entry payout must be valid and cannot be combined with per-leg odds.';
    end if;
    expected_odds := case when multiplier >= 2
      then round((multiplier - 1) * 100)::integer
      else -round(100 / (multiplier - 1))::integer end;
    if payout_odds <> expected_odds
       or exists(select 1 from jsonb_array_elements(p_parsed -> 'legs') l
                 where nullif(l ->> 'odds', '') is not null) then
      raise exception 'The fixed entry payout must be valid and cannot be combined with per-leg odds.';
    end if;
  else
    for leg in select value from jsonb_array_elements(p_parsed -> 'legs')
    loop
      if coalesce(leg ->> 'selection', '') = ''
         or coalesce(leg ->> 'odds', '') !~ '^-?[0-9]+$'
         or (leg ->> 'odds')::integer = 0
         or abs((leg ->> 'odds')::integer) > 10000 then
        raise exception 'Every leg needs a readable selection and non-zero American odds.';
      end if;
    end loop;
  end if;
  if exists(select 1 from jsonb_array_elements(p_parsed -> 'legs') l
            where coalesce(l ->> 'selection', '') = '') then
    raise exception 'Every leg needs a readable selection.';
  end if;

  lead_day := (clock_timestamp() at time zone 'America/New_York')::date;
  lead_id := public.capper_daily_lead(lead_day, p_roster);
  update public.capper_ballots
  set eligible_voter_ids = p_roster,
      review = jsonb_set(review, '{parsed}', p_parsed),
      event_starts_at = p_start, cutoff_at = p_start,
      opened_at = clock_timestamp(),
      decision = jsonb_build_object(
        'policy_version', 'slip-v3', 'author_id', p_author_id, 'lead_id', lead_id,
        'lead_day', lead_day, 'approval_required', false, 'outcome', 'pending'
      )
  where message_id = p_message_id;
  return jsonb_build_object('lead_id', lead_id, 'lead_day', lead_day);
end;
$$;

commit;
