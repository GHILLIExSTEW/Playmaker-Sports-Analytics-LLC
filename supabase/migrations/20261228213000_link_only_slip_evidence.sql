begin;

alter table public.play_card_assets
  add column link_only boolean not null default false,
  add constraint link_only_without_slip check (not link_only or slip_base64 is null);

create or replace function public.register_capper_slip(p_message_id text, p_review jsonb)
returns boolean language plpgsql security definer set search_path = ''
as $$
begin
  if coalesce(p_message_id, '') !~ '^[0-9]{1,20}$'
     or jsonb_typeof(p_review) is distinct from 'object'
     or coalesce(p_review ->> 'author_id', '') !~ '^[0-9]{1,20}$'
     or (
       coalesce(p_review ->> 'slip_base64', '') = ''
       and not (
         p_review -> 'shared_slip' = 'true'::jsonb
         and p_review -> 'link_only' = 'true'::jsonb
         and coalesce(p_review ->> 'sportsbook_share_url', '') ~ '^https://[^[:space:]]+$'
       ) is true
     ) then
    raise exception 'A slip requires its author and a saved original image or shared link.';
  end if;
  insert into public.capper_ballots(message_id, policy_version, review)
  values(p_message_id, 'slip-v3', p_review) on conflict do nothing;
  return found;
end;
$$;

create or replace function public.changed_capper_record_ballot()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
  if (new.state, new.votes, new.error, new.review - array['slip_base64','source_text','image_filename','sportsbook_share_url'])
     is distinct from (old.state, old.votes, old.error, old.review - array['slip_base64','source_text','image_filename','sportsbook_share_url']) then
    perform public.touch_capper_record(new.message_id);
  end if;
  return new;
end;
$$;

create or replace function public.complete_capper_record_refresh(
  p_message_id text, p_revision bigint, p_content text, p_remove_evidence boolean default false
) returns boolean language plpgsql security definer set search_path = '' as $$
declare r public.capper_review_records;
begin
  select * into r from public.capper_review_records where message_id = p_message_id for update;
  if not found or r.revision <> p_revision then return false; end if;
  if p_remove_evidence then
    if r.evidence_purge_started_at is null or r.source_deleted_at is null or r.evidence_eligible_at is null
       or r.evidence_eligible_at > now() - interval '365 days'
       or not public.capper_record_is_resolved(p_message_id) then
      raise exception 'Pending, unresolved, or unexpired review evidence must be preserved.';
    end if;
    update public.capper_ballots
      set review = review - array['slip_base64', 'source_text', 'image_filename', 'sportsbook_share_url']
      where message_id = p_message_id;
  end if;
  update public.capper_review_records set rendered_content = p_content, rendered_revision = p_revision,
    evidence_removed_at = case when p_remove_evidence then coalesce(evidence_removed_at, now()) else evidence_removed_at end
    where message_id = p_message_id;
  return true;
end;
$$;

commit;
