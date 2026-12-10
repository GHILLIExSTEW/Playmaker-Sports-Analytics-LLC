begin;

alter table public.plays add column entry_payout jsonb;
alter table public.play_legs alter column odds drop not null;

alter table public.capper_ballots
  drop constraint capper_ballot_roster,
  add constraint capper_ballot_roster check (
    eligible_voter_ids is null or (
      cardinality(eligible_voter_ids) >= 2
      and array_position(eligible_voter_ids, null) is null
      and (policy_version in ('slip-v1', 'slip-v2', 'slip-v3')
        or cardinality(eligible_voter_ids) between 3 and 5)
    )
  ),
  drop constraint slip_review_deadline,
  add constraint slip_review_deadline check (
    cutoff_at is null or event_starts_at is not null and cutoff_at <= event_starts_at
  );

alter table public.plays add constraint fixed_entry_payout_record check (
  entry_payout is null or (
    tracking_scope in ('official', 'capper')
    and jsonb_typeof(entry_payout) = 'object'
    and entry_payout ->> 'type' = 'fixed'
    and case
      when coalesce(entry_payout ->> 'multiplier', '') ~ '^[0-9]+([.][0-9]+)?$'
        and coalesce(entry_payout ->> 'american_odds', '') ~ '^-?[0-9]+$'
      then (entry_payout ->> 'multiplier')::numeric > 1
        and (entry_payout ->> 'american_odds')::integer <> 0
        and (entry_payout ->> 'american_odds')::integer = case
          when (entry_payout ->> 'multiplier')::numeric >= 2
            then round(((entry_payout ->> 'multiplier')::numeric - 1) * 100)::integer
          else -round(100 / ((entry_payout ->> 'multiplier')::numeric - 1))::integer
        end
      else false
    end
  )
);

alter table public.plays add constraint objective_slip_v3_stake check (
  team_approval ->> 'policy_version' is distinct from 'slip-v3' or (
    tracking_scope = 'official'
    and team_approval ?& array['author_id', 'units', 'stars', 'policy_version', 'voter_choices',
      'peer_approval_count', 'approval_required', 'lead_id', 'peer_approver_id']
    and team_approval ->> 'author_id' ~ '^[0-9]{1,20}$'
    and team_approval -> 'voter_choices' ->> (team_approval ->> 'author_id') = 'yes'
    and team_approval -> 'voter_choices' =
      jsonb_build_object(team_approval ->> 'author_id', 'yes')
    and units = (team_approval ->> 'units')::numeric
    and stars is not distinct from nullif(team_approval ->> 'stars', '')::integer
    and coalesce((team_approval ->> 'peer_approval_count')::integer, -1) between 0 and 1
    and (team_approval ->> 'peer_approval_count')::integer =
      case when (team_approval ->> 'approval_required')::boolean then 1 else 0 end
    and (case when (team_approval ->> 'approval_required')::boolean then
      coalesce(team_approval ->> 'peer_approver_id', '') ~ '^[0-9]{1,20}$'
      and team_approval ->> 'peer_approver_id' <> team_approval ->> 'author_id'
      else team_approval ->> 'peer_approver_id' is null end)
    and units between 1 and 3
    and mod(units * 4, 1) = 0
  ) is true
);

create table public.capper_daily_leads (
  eastern_day date primary key,
  capper_id text not null check (capper_id ~ '^[0-9]{1,20}$'),
  assigned_at timestamptz not null default clock_timestamp()
);
alter table public.capper_daily_leads enable row level security;
revoke all on public.capper_daily_leads from public, anon, authenticated;
grant all on public.capper_daily_leads to service_role;

create function public.capper_daily_lead(p_day date, p_roster text[])
returns text language plpgsql security definer set search_path = ''
as $$
declare selected text; previous text;
begin
  if p_day is null or p_roster is null or cardinality(p_roster) < 2
     or array_position(p_roster, null) is not null
     or exists(select 1 from unnest(p_roster) id where id !~ '^[0-9]{1,20}$')
     or (select count(distinct id) from unnest(p_roster) id) <> cardinality(p_roster) then
    raise exception 'A valid active capper roster is required for daily lead assignment.';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('capper-daily-lead:' || p_day::text, 0));
  select capper_id into selected from public.capper_daily_leads where eastern_day = p_day;
  if selected is not null then
    return selected;
  end if;
  select capper_id into previous
  from public.capper_daily_leads where eastern_day = p_day - 1;
  select id into selected from unnest(p_roster) id
  where previous is null or id <> previous
  order by random() limit 1;
  insert into public.capper_daily_leads(eastern_day, capper_id)
  values(p_day, selected)
  on conflict(eastern_day) do update set capper_id = excluded.capper_id;
  return selected;
end;
$$;
revoke all on function public.capper_daily_lead(date, text[]) from public, anon, authenticated;
grant execute on function public.capper_daily_lead(date, text[]) to service_role;

create or replace function public.register_capper_slip(p_message_id text, p_review jsonb)
returns boolean language plpgsql security definer set search_path = ''
as $$
begin
  if coalesce(p_message_id, '') !~ '^[0-9]{1,20}$'
     or jsonb_typeof(p_review) is distinct from 'object'
     or coalesce(p_review ->> 'author_id', '') !~ '^[0-9]{1,20}$'
     or coalesce(p_review ->> 'slip_base64', '') = '' then
    raise exception 'A slip requires its author and a saved original image.';
  end if;
  insert into public.capper_ballots(message_id, policy_version, review)
  values(p_message_id, 'slip-v3', p_review) on conflict do nothing;
  return found;
end;
$$;

create function public.open_capper_slip_v3(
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
     or (p_parsed ->> 'units')::numeric not between 1 and 3
     or mod((p_parsed ->> 'units')::numeric * 4, 1) <> 0 then
    raise exception 'Confirm 1-10 legs and an author stake from 1u to 3u in 0.25u steps.';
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

create function public.approve_capper_slip_v3(p_message_id text, p_voter_id text)
returns text language plpgsql security definer set search_path = ''
as $$
declare b public.capper_ballots;
begin
  select * into b from public.capper_ballots where message_id = p_message_id for update;
  if not found or b.policy_version is distinct from 'slip-v3' then
    raise exception 'Unknown objective capper play.';
  end if;
  if b.state <> 'pending' or b.event_starts_at is null or clock_timestamp() >= b.event_starts_at
     or coalesce((b.decision ->> 'approval_required')::boolean, false) is not true then
    return 'closed';
  end if;
  if not (p_voter_id = any(b.eligible_voter_ids)) then return 'ineligible'; end if;
  if p_voter_id = b.review ->> 'author_id' then return 'author-confirmed'; end if;
  if b.decision ->> 'peer_approver_id' = p_voter_id then return 'already-approved'; end if;
  if b.decision ? 'peer_approver_id' then return 'closed'; end if;
  update public.capper_ballots set decision = decision || jsonb_build_object('peer_approver_id', p_voter_id)
  where message_id = p_message_id;
  return 'saved';
end;
$$;

create function public.finalize_capper_slip_v3(p_message_id text)
returns jsonb language plpgsql security definer set search_path = ''
as $$
declare
  b public.capper_ballots; d jsonb; parsed jsonb; legs jsonb; leg jsonb;
  leg_count integer; slip_author_id text; lead_id text; lead_day date;
  published_count integer; total_return numeric := 1; leg_odds integer;
  combined_odds integer; objective_ok boolean := true; reason text;
  approval_required boolean; peer_id text; units numeric; payout jsonb;
  choices jsonb; counts jsonb; final_decision jsonb;
begin
  select * into b from public.capper_ballots where message_id = p_message_id for update;
  if not found or b.policy_version is distinct from 'slip-v3' or b.state <> 'pending'
     or b.event_starts_at is null then return null; end if;
  if clock_timestamp() >= b.event_starts_at
     or (clock_timestamp() at time zone 'America/New_York')::date
       <> (b.decision ->> 'lead_day')::date then
    update public.capper_ballots set state = 'failed',
      error = 'Event started or the Eastern lead day ended before publication.'
    where message_id = p_message_id;
    return jsonb_build_object('outcome', 'expired');
  end if;

  slip_author_id := b.review ->> 'author_id';
  lead_id := b.decision ->> 'lead_id';
  lead_day := (b.decision ->> 'lead_day')::date;
  perform pg_advisory_xact_lock(hashtextextended('capper-team-play:' || slip_author_id, 0));
  parsed := b.review -> 'parsed';
  legs := parsed -> 'legs';
  leg_count := jsonb_array_length(legs);
  units := (parsed ->> 'units')::numeric;
  payout := parsed -> 'entry_payout';

  if leg_count > 3 then
    objective_ok := false;
    reason := 'Official picks are limited to singles and 2-3 leg parlays.';
  elsif payout is not null and payout <> 'null'::jsonb then
    combined_odds := (payout ->> 'american_odds')::integer;
    if leg_count = 1 and combined_odds > 350 then
      objective_ok := false;
      reason := 'Singles must be +350 or lower; negative odds have no lower limit.';
    elsif leg_count >= 2 then
      total_return := (payout ->> 'multiplier')::numeric;
      if leg_count = 2 and total_return > 6 then
        objective_ok := false;
        reason := 'Two-leg parlays must have combined odds of +500 or lower.';
      elsif leg_count = 3 and total_return >= 6 then
        objective_ok := false;
        reason := 'Three-leg parlays must have combined odds below +500.';
      end if;
    end if;
  else
    for leg in select value from jsonb_array_elements(legs)
    loop
      leg_odds := (leg ->> 'odds')::integer;
      total_return := total_return * case when leg_odds > 0
        then 1 + leg_odds::numeric / 100
        else 1 + 100::numeric / abs(leg_odds) end;
    end loop;
    if total_return >= 2 then
      combined_odds := round((total_return - 1) * 100)::integer;
    else
      combined_odds := -round(100 / (total_return - 1))::integer;
    end if;
    if leg_count = 1 and (legs -> 0 ->> 'odds')::integer > 350 then
      objective_ok := false;
      reason := 'Singles must be +350 or lower; negative odds have no lower limit.';
    elsif leg_count = 2 and total_return > 6 then
      objective_ok := false;
      reason := 'Two-leg parlays must have combined odds of +500 or lower.';
    elsif leg_count = 3 and total_return >= 6 then
      objective_ok := false;
      reason := 'Three-leg parlays must have combined odds below +500.';
    end if;
  end if;

  if not objective_ok then
    final_decision := jsonb_build_object(
      'policy_version', 'slip-v3', 'author_id', slip_author_id, 'lead_id', lead_id,
      'lead_day', lead_day, 'outcome', 'rejected', 'eligibility_reason', reason,
      'free_play_eligible', true, 'units', null, 'stars', null,
      'approval_required', false, 'peer_approval_count', 0,
      'counts', jsonb_build_object('yes', 0, 'no', 0, 'pass', 0)
    );
    update public.capper_ballots set decision = final_decision, votes = final_decision -> 'counts',
      state = 'rejected' where message_id = p_message_id;
    return final_decision;
  end if;

  select count(*) into published_count from (
    select coalesce(p.ballot_message_id, p.id::text) as id
    from public.plays p
    left join public.capper_ballots prior on prior.message_id = p.ballot_message_id
    left join public.users u on u.id = p.user_id
    where p.tracking_scope = 'official'
      and coalesce(p.team_approval ->> 'author_id', prior.review ->> 'author_id',
                   prior.author_id, u.discord_user_id) = slip_author_id
      and p.message_id is not null
      and (p.created_at at time zone 'America/New_York')::date = lead_day
    union
    select prior.message_id
    from public.capper_ballots prior
    where prior.message_id <> p_message_id and prior.policy_version in ('slip-v2', 'slip-v3')
      and prior.review ->> 'author_id' = slip_author_id
      and prior.state = 'processing' and prior.decision ->> 'outcome' = 'processing'
      and coalesce(prior.decision ->> 'lead_day',
        (prior.opened_at at time zone 'America/New_York')::date::text) = lead_day::text
  ) reservations;

  approval_required := published_count >= 3
    and not (slip_author_id = lead_id and published_count = 3);
  peer_id := b.decision ->> 'peer_approver_id';
  if approval_required and peer_id is null then
    d := b.decision || jsonb_build_object(
      'approval_required', true, 'outcome', 'pending',
      'eligibility_reason', null, 'free_play_eligible', false
    );
    update public.capper_ballots set decision = d where message_id = p_message_id;
    return null;
  end if;
  if peer_id is not null and (not (peer_id = any(b.eligible_voter_ids)) or peer_id = slip_author_id) then
    raise exception 'The saved peer approval is not from another eligible capper.';
  end if;
  choices := jsonb_build_object(slip_author_id, 'yes');
  counts := jsonb_build_object(
    'yes', case when approval_required then 1 else 0 end, 'no', 0, 'pass', 0
  );
  final_decision := jsonb_build_object(
    'policy_version', 'slip-v3', 'author_id', slip_author_id, 'lead_id', lead_id,
    'lead_day', lead_day, 'roster_size', case when approval_required then 1 else 0 end,
    'yes', case when approval_required then 1 else 0 end, 'counts', counts,
    'voter_choices', choices, 'peer_approver_id', peer_id,
    'peer_approval_count', case when approval_required then 1 else 0 end,
    'approval_required', approval_required,
    'units', units, 'stars', null, 'odds', combined_odds,
    'event_starts_at', b.event_starts_at, 'team_limit_day', lead_day,
    'outcome', 'processing'
  );
  update public.capper_ballots set decision = final_decision, votes = counts, state = 'processing'
  where message_id = p_message_id;
  return final_decision;
end;
$$;

create function public.opt_in_capper_slip_free_play_v3(
  p_message_id text, p_author_id text, p_channel_id text, p_units numeric
)
returns boolean language plpgsql security definer set search_path = ''
as $$
declare b public.capper_ballots; legs jsonb;
begin
  select * into b from public.capper_ballots where message_id = p_message_id for update;
  if not found or b.policy_version is distinct from 'slip-v3' or b.state <> 'rejected'
     or b.decision ->> 'outcome' is distinct from 'rejected'
     or b.decision ->> 'free_play_eligible' is distinct from 'true'
     or b.review ->> 'author_id' is distinct from p_author_id
     or b.event_starts_at is null or clock_timestamp() >= b.event_starts_at
     or b.review ? 'personal_free_play'
     or coalesce(p_channel_id, '') !~ '^[0-9]{1,20}$'
     or coalesce(p_units::text, '') !~ '^[0-9]+([.][0-9]+)?$'
     or p_units <= 0 or p_units > 1.5 or mod(p_units * 4, 1) <> 0
     or exists(select 1 from public.plays p where p.ballot_message_id = p_message_id) then
    return false;
  end if;
  legs := b.review #> '{parsed,legs}';
  update public.capper_ballots
  set review = jsonb_set(
    jsonb_set(review, '{parsed,units}', to_jsonb(p_units), true),
    '{personal_free_play}', jsonb_build_object(
      'state', 'sending', 'channel_id', p_channel_id, 'units', p_units,
      'provided_by', p_author_id, 'claimed_at', clock_timestamp()
    ), true
  )
  where message_id = p_message_id and jsonb_array_length(legs) between 1 and 10;
  return found;
end;
$$;

create or replace function public.cancel_capper_slip(p_message_id text, p_author_id text)
returns boolean language plpgsql security definer set search_path = ''
as $$
declare b public.capper_ballots;
begin
  select * into b from public.capper_ballots where message_id = p_message_id for update;
  if not found or b.state <> 'pending' or b.policy_version not in ('slip-v2', 'slip-v3')
     or b.review ->> 'author_id' is distinct from p_author_id
     or (b.event_starts_at is not null and clock_timestamp() >= b.event_starts_at) then
    return false;
  end if;
  update public.capper_ballots set state = 'rejected', error = 'Cancelled by author.',
    cancelled_at = clock_timestamp() where message_id = p_message_id;
  return found;
end;
$$;

revoke all on function public.open_capper_slip_v3(text,text,text[],jsonb,timestamptz),
  public.approve_capper_slip_v3(text,text), public.finalize_capper_slip_v3(text),
  public.opt_in_capper_slip_free_play_v3(text,text,text,numeric)
  from public, anon, authenticated;
grant execute on function public.open_capper_slip_v3(text,text,text[],jsonb,timestamptz),
  public.approve_capper_slip_v3(text,text), public.finalize_capper_slip_v3(text),
  public.opt_in_capper_slip_free_play_v3(text,text,text,numeric)
  to service_role;

commit;
