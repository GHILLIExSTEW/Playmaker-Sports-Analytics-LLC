import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { PGlite } from '@electric-sql/pglite'

test('shared intake links and cancels only the submitting capper’s own unpublished play', async (t) => {
  const db = new PGlite()
  t.after(() => db.close())
  await db.exec(`
    create role anon;
    create role authenticated;
    create role service_role;
    create table public.plays (id bigint primary key, ballot_message_id text);
  `)
  await db.exec(await readFile(new URL('../../supabase/migrations/20261223042000_capper_share_inbox.sql', import.meta.url), 'utf8'))
  await db.exec(await readFile(new URL('../../supabase/migrations/20261227202700_direct_ballot_free_routing.sql', import.meta.url), 'utf8'))
  await db.exec(`
    insert into public.plays values (7, null), (8, null), (9, '302');
    insert into public.capper_share_entries
      (message_id, thread_id, author_id, submitted_at, state, target_thread_id, kind)
    values
      ('100', '200', '42', now(), 'created', '300', 'free'),
      ('101', '200', '42', now(), 'created', '301', 'free'),
      ('102', '200', '42', now(), 'created', '302', 'official');
    insert into public.capper_share_entries
      (message_id, thread_id, author_id, submitted_at, state, target_thread_id, kind, source_kind)
    values ('103', '103', '42', now(), 'created', '303', 'free', 'ballot');
  `)
  const value = async (sql, params) => (await db.query(sql, params)).rows[0].result
  assert.equal(await value('select public.bind_shared_free_play($1, $2, $3) as result', ['300', '43', 7]), false)
  assert.equal(await value('select public.bind_shared_free_play($1, $2, $3) as result', ['300', '42', 7]), true)
  assert.equal(await value('select public.bind_shared_free_play($1, $2, $3) as result', ['300', '42', 7]), true)
  assert.equal(await value('select public.bind_shared_free_play($1, $2, $3) as result', ['300', '42', 8]), false)
  assert.equal(await value('select public.bind_shared_free_play($1, $2, $3) as result', ['303', '42', 8]), true)
  assert.equal(await value('select public.cancel_shared_slip($1, $2) as result', ['300', '42']), false)
  assert.equal(await value('select public.cancel_shared_slip($1, $2) as result', ['301', '43']), false)
  assert.equal(await value('select public.cancel_shared_slip($1, $2) as result', ['301', '42']), true)
  assert.equal(await value('select public.bind_shared_free_play($1, $2, $3) as result', ['301', '42', 8]), false)
  assert.equal(await value('select public.cancel_shared_slip($1, $2) as result', ['302', '42']), false)
  assert.equal(await value("select has_table_privilege('authenticated', 'public.capper_share_entries', 'select') as result"), false)
})
