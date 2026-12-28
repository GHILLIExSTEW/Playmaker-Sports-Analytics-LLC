import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { PGlite } from '@electric-sql/pglite'

async function setup(t) {
  const db = new PGlite()
  t.after(() => db.close())
  await db.exec(`
    create role anon;
    create role authenticated;
    create role service_role;
    create table public.plays (
      id bigint primary key, tracking_scope text, units numeric, stars integer,
      team_approval jsonb, ballot_message_id text, user_id bigint, message_id text,
      created_at timestamptz not null default now(), odds integer, legs integer,
      status text, play_text text
    );
    create table public.play_legs (play_id bigint, leg_number integer, odds integer not null);
    create table public.play_card_assets (play_id bigint primary key, slip_base64 text);
    create table public.capper_review_records (
      message_id text primary key, revision bigint, rendered_revision bigint, rendered_content text,
      evidence_removed_at timestamptz, evidence_purge_started_at timestamptz,
      source_deleted_at timestamptz, evidence_eligible_at timestamptz
    );
    create function public.capper_record_is_resolved(text) returns boolean language sql as $$ select true $$;
    create table public.users (id bigint primary key, discord_user_id text);
    create table public.capper_ballots (
      message_id text primary key, policy_version text, state text not null default 'pending',
      review jsonb not null, review_message_id text, eligible_voter_ids text[],
      event_starts_at timestamptz, cutoff_at timestamptz, opened_at timestamptz,
      decision jsonb, votes jsonb, error text, cancelled_at timestamptz, author_id text,
      play_id bigint, official_message_id text, official_channel_id text,
      constraint capper_ballot_roster check (eligible_voter_ids is null or cardinality(eligible_voter_ids) >= 3),
      constraint slip_review_deadline check (cutoff_at is null or event_starts_at is not null)
    );
  `)
  await db.exec(await readFile(new URL('../../supabase/migrations/20261129010000_objective_capper_play_policy.sql', import.meta.url), 'utf8'))
  await db.exec(await readFile(new URL('../../supabase/migrations/20261227000000_play_unit_ranges.sql', import.meta.url), 'utf8'))
  await db.exec(await readFile(new URL('../../supabase/migrations/20261227202400_official_stake_routing.sql', import.meta.url), 'utf8'))
  await db.exec(await readFile(new URL('../../supabase/migrations/20261228213000_link_only_slip_evidence.sql', import.meta.url), 'utf8'))
  return db
}

test('registration accepts a shared link without an image but rejects missing evidence', async (t) => {
  const db = await setup(t)
  const register = (id, review) => db.query('select public.register_capper_slip($1,$2)', [id, review])
  await register('990', {
    author_id: '42', shared_slip: true, link_only: true, sportsbook_share_url: 'https://sportsbook.example/share/123',
    source_text: 'https://sportsbook.example/share/123', slip_base64: '',
  })
  await assert.rejects(register('991', { author_id: '42', slip_base64: '' }), /image or shared link/)
  await assert.rejects(register('992', { author_id: '42', shared_slip: true, sportsbook_share_url: '' }), /image or shared link/)
  await assert.rejects(register('993', {
    author_id: '42', shared_slip: true, sportsbook_share_url: 'https://sportsbook.example/share/123',
  }), /image or shared link/)
  await db.exec(`insert into public.capper_review_records
    (message_id, revision, evidence_purge_started_at, source_deleted_at, evidence_eligible_at)
    values ('990', 1, now(), now(), now() - interval '366 days')`)
  await db.query("select public.complete_capper_record_refresh('990', 1, 'summary', true)")
  const saved = (await db.query("select review from public.capper_ballots where message_id='990'")).rows[0].review
  assert.equal(saved.sportsbook_share_url, undefined)
  assert.equal(saved.source_text, undefined)
})

async function openSlip(db, id, author, roster, parsed) {
  await db.query('select public.register_capper_slip($1,$2)', [id, {
    author_id: author, slip_base64: 'c2xpcA==',
  }])
  await db.query("update public.capper_ballots set review_message_id='900' where message_id=$1", [id])
  await db.query(
    'select public.open_capper_slip_v3($1,$2,$3,$4,clock_timestamp() + interval \'2 hours\')',
    [id, author, roster, parsed],
  )
}

async function finalize(db, id) {
  return (await db.query('select public.finalize_capper_slip_v3($1) as decision', [id])).rows[0].decision
}

test('objective rules reject an ineligible slip without auto-publishing and allow explicit Free Play opt-in', async (t) => {
  const db = await setup(t)
  const legs = [1, 2, 3, 4].map((number) => ({ selection: `Team ${number}`, odds: 100 }))
  await openSlip(db, '500', '42', ['42', '43'], { legs, units: 1.75 })

  const decision = await finalize(db, '500')

  assert.equal(decision.outcome, 'rejected')
  assert.equal(decision.free_play_eligible, true)
  assert.match(decision.eligibility_reason, /limited to singles/)
  assert.equal((await db.query(
    "select public.opt_in_capper_slip_free_play_v3('500','42','300',1.5) as accepted",
  )).rows[0].accepted, true)
  assert.equal((await db.query(
    "select review #>> '{personal_free_play,units}' as units from public.capper_ballots where message_id='500'",
  )).rows[0].units, '1.5')
  assert.equal((await db.query(
    "select public.opt_in_capper_slip_free_play_v3('500','42','300',0.5) as accepted",
  )).rows[0].accepted, false)
})

test('new stake ranges apply to official and both Free Play claim paths', async (t) => {
  const db = await setup(t)
  await db.query(`insert into public.plays (id, tracking_scope, units, team_approval)
    values (1, 'official', 1.25, $1)`, [{
    policy_version: 'slip-v3', author_id: '42', units: 1.25, stars: null,
    voter_choices: { '42': 'yes' }, peer_approval_count: 0, approval_required: false,
    lead_id: '42', peer_approver_id: null,
  }])
  await db.exec("update public.plays set status='win' where id=1")
  const legs = [{ selection: 'Team A', odds: -110 }]
  for (const [id, units] of [['601', 1], ['602', 1.25], ['603', 1.6], ['604', 3.25], ['605', 1.5]]) {
    await assert.rejects(openSlip(db, id, '42', ['42', '43'], { legs, units }), /author stake/)
  }
  for (const [id, units] of [['606', 1.75], ['607', 3]]) {
    await openSlip(db, id, '42', ['42', '43'], { legs, units })
  }

  const ineligibleLegs = [1, 2, 3, 4].map((n) => ({ selection: `Team ${n}`, odds: 100 }))
  await openSlip(db, '608', '42', ['42', '43'], { legs: ineligibleLegs, units: 1.75 })
  await finalize(db, '608')
  for (const units of [0.25, 0.6, 1.75]) {
    assert.equal((await db.query(
      "select public.opt_in_capper_slip_free_play_v3('608','42','300',$1) as accepted", [units],
    )).rows[0].accepted, false)
  }
  assert.equal((await db.query(
    "select public.opt_in_capper_slip_free_play_v3('608','42','300',0.5) as accepted",
  )).rows[0].accepted, true)

  await db.query(`insert into public.capper_ballots
    (message_id, policy_version, state, review_message_id, review, decision)
    values ('609', 'slip-v2', 'rejected', '900', $1, '{"outcome":"rejected"}')`, [{
    author_id: '42', parsed: { legs },
    personal_free_play: {
      state: 'awaiting_units', channel_id: '300', prompt_channel_id: '301', prompt_message_id: '302',
    },
  }])
  for (const units of [0.25, 0.6, 1.75]) {
    assert.equal((await db.query(
      "select public.claim_capper_slip_free_play_units('609','300','42','301','302',$1) as accepted", [units],
    )).rows[0].accepted, false)
  }
  assert.equal((await db.query(
    "select public.claim_capper_slip_free_play_units('609','300','42','301','302',1.5) as accepted",
  )).rows[0].accepted, true)
})

test('fixed whole-entry payout uses aggregate odds and an escalated pick needs another capper', async (t) => {
  const db = await setup(t)
  const roster = ['42', '43', '44']
  const lead = (await db.query(
    "select public.capper_daily_lead((clock_timestamp() at time zone 'America/New_York')::date,$1) as id",
    [roster],
  )).rows[0].id
  const author = roster.find((id) => id !== lead)
  const peer = roster.find((id) => id !== lead && id !== author)
  await db.query('insert into public.users values (1,$1)', [author])
  for (let id = 1; id <= 3; id += 1) {
    await db.query(
      `insert into public.plays
        (id, tracking_scope, units, user_id, message_id, team_approval, ballot_message_id)
       values ($1,'official',1,1,$2,jsonb_build_object('author_id',$3::text),$2)`,
      [id, String(100 + id), author],
    )
  }
  await openSlip(db, '501', author, roster, {
    legs: [{ selection: 'A', odds: null }, { selection: 'B', odds: null }],
    units: 2,
    entry_payout: { type: 'fixed', multiplier: '3', american_odds: 200 },
  })

  assert.equal(await finalize(db, '501'), null)
  assert.equal((await db.query(
    "select (decision ->> 'approval_required')::boolean as required from public.capper_ballots where message_id='501'",
  )).rows[0].required, true)
  assert.equal((await db.query(
    "select public.approve_capper_slip_v3('501',$1) as result",
    [peer],
  )).rows[0].result, 'saved')

  const decision = await finalize(db, '501')

  assert.equal(decision.outcome, 'processing')
  assert.equal(decision.odds, 200)
  assert.equal(decision.peer_approver_id, peer)
  assert.deepEqual(decision.voter_choices, { [author]: 'yes' })
})
