begin;

-- Legacy slip-v1 reviews were all closed by the tail-policy cutover. A failed one only needs staff
-- reconciliation while publication or its fallback Free Play delivery may be partially done.
create or replace function public.capper_review_health()
returns jsonb language sql stable security definer set search_path = '' as $$
  select jsonb_build_object(
    'version', 1,
    'pending', (select count(*) from public.capper_ballots where policy_version = 'slip-v1' and state = 'pending'),
    'interrupted', (select count(*) from public.capper_ballots b
      where b.policy_version = 'slip-v1' and (
        b.state = 'processing'
        or b.state = 'failed' and (
          b.play_id is not null
          or b.official_message_id is not null
          or b.official_channel_id is not null
          or b.decision ->> 'outcome' in ('processing', 'published')
          or b.review ? 'personal_free_play' and b.review #>> '{personal_free_play,state}' is distinct from 'sent'
        )
      )),
    'record_jobs', (select count(*) from public.capper_review_record_work),
    'uncertain_records', (select count(*) from public.capper_review_records where record_message_id = 'sending')
      + (select count(*) from public.capper_review_record_days where thread_id = 'sending')
      + (select count(*) from public.capper_forum_notices where thread_id = 'sending')
  );
$$;

revoke all on function public.capper_review_health() from public, anon, authenticated;
grant execute on function public.capper_review_health() to service_role;

commit;
