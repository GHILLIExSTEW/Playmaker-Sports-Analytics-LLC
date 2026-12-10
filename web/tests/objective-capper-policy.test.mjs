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
    create table public.users (id bigint primary key, discord_user_id text);
    create table public.capper_ballots (
      message_id text primary key, policy_version text, state text not null default 'pending',
      review jsonb not null, review_message_id text, eligible_voter_ids text[],
      event_starts_at timestamptz, cutoff_at timestamptz, opened_at timestamptz,
      decision jsonb, votes jsonb, error text, cancelled_at timestamptz, author_id text,
      constraint capper_ballot_roster check (eligible_voter_ids is null or cardinality(eligible_voter_ids) >= 3),
      constraint slip_review_deadline check (cutoff_at is null or event_starts_at is not null)
    );
  `)
  await db.exec(await readFile(new URL('../../supabase/migrations/20261129010000_objective_capper_play_policy.sql', import.meta.url), 'utf8'))
  return db
}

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
  await openSlip(db, '500', '42', ['42', '43'], { legs, units: 1.25 })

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
