import { expect, test, type Page } from '@playwright/test'

const picks = [
  { id: 2, created_at: '2026-10-07T20:00:00Z', sport: 'NHL', capper: 'New Capper', avatar_url: null, selection: 'New NHL selection', analysis: 'NHL analysis', odds: -120, units: 2 },
  { id: 1, created_at: '2026-10-07T19:00:00Z', sport: 'NFL', capper: 'First Capper', avatar_url: null, selection: 'First NFL selection', analysis: 'NFL analysis', odds: 110, units: 1 },
]
const defaultAppearance = { name_color: null, link_color: null, text_color: null, heading_font: 'barlow',
  banner_url: null, section_order: ['stats', 'picks', 'charts', 'results'] }

test('live membership offers three renewing intervals with trials and matching checkout links', async ({ page }) => {
  await mockApi(page)
  await page.goto('/membership')
  await expect(page.getByText('Membership is live', { exact: true })).toBeVisible()
  for (const [name, price, interval, id] of [
    ['Monthly', '$19.99', '1 month', 'plan_0MxgyyucPbdQZ'],
    ['Three months', '$49.99', '3 months', 'plan_sN89nOD7airIA'],
    ['Annual', '$199.99', '12 months', 'plan_FAZPnnd4WxDOU'],
  ]) {
    const card = page.locator('.membership-plan').filter({ has: page.getByRole('heading', { name, exact: true }) })
    await expect(card).toContainText(price)
    await expect(card).toContainText(interval)
    await expect(card).toContainText('seven days free')
    await expect(card.getByRole('link')).toHaveAttribute('href', `https://whop.com/checkout/${id}`)
    await expect(card).toContainText('Automatically renews until canceled')
  }
  await expect(page.getByRole('heading', { name: 'Seven days free. Choose your billing interval.' })).toBeVisible()
  await expect(page.getByText(/Three-month and annual prices are charged in full/)).toBeVisible()
  await expect(page.getByRole('link', { name: 'join our Discord server' })).toHaveAttribute('href', 'https://discord.com/invite/mwxRsWUp5W')
  await expect(page.locator('main')).not.toContainText(/Get launch updates|checkout remains closed|30 days prepaid|no automatic renewal|no automatic paid conversion/i)
})

test('homepage announces all live membership intervals without obsolete prepaid terms', async ({ page }) => {
  await mockApi(page)
  await page.goto('/')
  await expect(page.locator('#membership')).toContainText('$19.99/month')
  await expect(page.locator('#membership')).toContainText('$49.99 every 3 months')
  await expect(page.locator('#membership')).toContainText('$199.99 every 12 months')
  await expect(page.locator('#membership')).toContainText('automatically renews at that interval until canceled')
  await expect(page.locator('#membership')).not.toContainText(/closed|prepaid|30-day pass|no automatic charges/i)
})

for (const route of ['terms', 'privacy', 'refunds']) {
  test(`live ${route} policy removes closed-launch messaging and preserves disclosures`, async ({ page }) => {
    await mockApi(page)
    await page.goto(`/${route}`)
    await expect(page.getByText(/Membership enrollment is live through Whop/)).toBeVisible()
    await expect(page.locator('.policy-page')).not.toContainText(/Draft for launch|Checkout remains closed|trial expires without an automatic charge/i)
    if (route !== 'privacy') {
      await expect(page.locator('.policy-content')).toContainText('$19.99')
      await expect(page.locator('.policy-content')).toContainText('$49.99')
      await expect(page.locator('.policy-content')).toContainText('$199.99')
      await expect(page.locator('.policy-content')).toContainText('Whop')
      await expect(page.locator('.policy-content')).toContainText('before the trial ends')
    }
  })
}

test('official picks show the saved roster approval and matching official stake', async ({ page }) => {
  const dataset = [
    { ...picks[0], capper: 'Official Playmaker Picks', approval_yes: 2, eligible_cappers: 3 },
    picks[1],
  ]
  await mockApi(page, { dataset })
  await page.goto('/picks')
  const official = page.getByRole('article').filter({ hasText: 'New NHL selection' })
  await expect(official.getByText('Team approval: 2 of 3 cappers | Official stake: 2u')).toBeVisible()
  await expect(official.getByText('Risk: 2u')).toBeVisible()
  const personal = page.getByRole('article').filter({ hasText: 'First NFL selection' })
  await expect(personal.getByText(/Team approval:/)).toHaveCount(0)
})

test('inconsistent approval and stake are rejected rather than displayed', async ({ page }) => {
  const dataset = [{ ...picks[0], approval_yes: 2, eligible_cappers: 3, units: 1 }]
  await mockApi(page, { dataset })
  await page.goto('/picks')
  await expect(page.getByRole('alert').filter({ hasText: 'Current picks could not be loaded' })).toBeVisible()
  await expect(page.getByRole('article').filter({ hasText: 'New NHL selection' })).toHaveCount(0)
})

test('slip approval shows missing responses separately and uses additional-supporter units', async ({ page }) => {
  const dataset = [{ ...picks[0], capper: 'Official Playmaker Picks', units: 1,
    approval_yes: 2, eligible_cappers: 5, approval_policy: 'slip-v1', approval_no: 0, approval_pass: 1 }]
  await mockApi(page, { dataset })
  await page.goto('/picks')
  const official = page.getByRole('article').filter({ hasText: 'New NHL selection' })
  await expect(official).toContainText('2 supported | 0 opposed | 1 passed | 2 did not respond | Official stake: 1u')
  await expect(official).not.toContainText('Unanimous')
})

test('slip approval distinguishes respondent unanimity from whole-team unanimity', async ({ page }) => {
  const dataset = [
    { ...picks[0], capper: 'Official Playmaker Picks', units: 2,
      approval_yes: 3, eligible_cappers: 5, approval_policy: 'slip-v1', approval_no: 0, approval_pass: 0 },
    { ...picks[1], capper: 'Official Playmaker Picks', units: 3,
      approval_yes: 6, eligible_cappers: 6, approval_policy: 'slip-v1', approval_no: 0, approval_pass: 0 },
  ]
  await mockApi(page, { dataset })
  await page.goto('/picks')
  const partial = page.getByRole('article').filter({ hasText: 'New NHL selection' })
  const full = page.getByRole('article').filter({ hasText: 'First NFL selection' })
  await expect(partial).toContainText('2 did not respond')
  await expect(partial).toContainText('Unanimous among respondents')
  await expect(partial).not.toContainText('Unanimous team approval')
  await expect(full).toContainText('Unanimous team approval')
})

test('original team slip author can add website justification without owning the bot team page', async ({ page }) => {
  const dataset = [{ ...picks[0], capper: 'Official Playmaker Picks', units: 1,
    analysis: '', approval_yes: 2, eligible_cappers: 5, approval_policy: 'slip-v1',
    approval_no: 0, approval_pass: 0, can_edit_insight: true }]
  await mockApi(page, { dataset, pageOwner: 'Original Capper' })
  await page.goto('/picks')
  const official = page.getByRole('article').filter({ hasText: 'New NHL selection' })
  await official.getByRole('button', { name: 'Add your insight' }).click()
  await official.getByLabel('Your reasoning for this pick').fill('Matchup advantage from the original capper.')
  await official.getByRole('button', { name: 'Save insight', exact: true }).click()
  await expect(official.getByRole('status')).toHaveText('Insight saved.')
  await official.getByText('Capper insight', { exact: true }).click()
  await expect(official.getByText('Matchup advantage from the original capper.', { exact: true })).toBeVisible()
})

test('Owner does not receive an editor for another cappers team slip justification', async ({ page }) => {
  const dataset = [{ ...picks[0], capper: 'Official Playmaker Picks', units: 1,
    approval_yes: 2, eligible_cappers: 5, approval_policy: 'slip-v1',
    approval_no: 0, approval_pass: 0, can_edit_insight: false }]
  await mockApi(page, { dataset, editAll: true })
  await page.goto('/picks')
  const official = page.getByRole('article').filter({ hasText: 'New NHL selection' })
  await expect(official).toBeVisible()
  await expect(official.getByRole('button', { name: /your insight/ })).toHaveCount(0)
})

for (const invalid of [
  { units: 2 }, { approval_no: 2 }, { approval_pass: 4 }, { approval_policy: 'unknown' },
]) {
  test(`invalid slip approval is rejected: ${JSON.stringify(invalid)}`, async ({ page }) => {
    const dataset = [{ ...picks[0], units: 1, approval_yes: 2, eligible_cappers: 5,
      approval_policy: 'slip-v1', approval_no: 0, approval_pass: 0, ...invalid }]
    await mockApi(page, { dataset })
    await page.goto('/picks')
    await expect(page.getByRole('alert').filter({ hasText: 'Current picks could not be loaded' })).toBeVisible()
    await expect(page.getByRole('article').filter({ hasText: 'New NHL selection' })).toHaveCount(0)
  })
}

test('insight stays collapsed and missing insight has no reveal control', async ({ page }) => {
  await mockApi(page, { dataset: [{ ...picks[0], analysis: '' }, picks[1]] })
  await page.goto('/picks')
  const withInsight = page.getByRole('article').filter({ hasText: 'First NFL selection' })
  const withoutInsight = page.getByRole('article').filter({ hasText: 'New NHL selection' })
  await expect(withoutInsight.locator('summary')).toHaveCount(0)
  await expect(withInsight.getByText('NFL analysis', { exact: true })).not.toBeVisible()
  await withInsight.getByText('Capper insight', { exact: true }).click()
  await expect(withInsight.getByText('NFL analysis', { exact: true })).toBeVisible()
  await withInsight.getByText('Capper insight', { exact: true }).click()
  await expect(withInsight.getByText('NFL analysis', { exact: true })).not.toBeVisible()
})

async function mockApi(page: Page, options: { state?: string; kind?: string; feedError?: boolean; accessError?: boolean; dataset?: typeof picks; teamResults?: Record<string, unknown>[]; expiresAt?: string; pageOwner?: string; pageSaveError?: boolean; editAll?: boolean } = {}) {
  if (options.pageOwner || options.editAll) await page.addInitScript(() => {
    const userId = '11111111-1111-1111-1111-111111111111'
    const expiresAt = Math.floor(Date.now() / 1000) + 3600
    const token = `${btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' }))}.${btoa(JSON.stringify({ sub: userId, exp: expiresAt, aud: 'authenticated', role: 'authenticated' }))}.test-signature`
    localStorage.setItem('sb-lhsevzucmmzetpshpffv-auth-token', JSON.stringify({
      access_token: token, refresh_token: 'synthetic-refresh', token_type: 'bearer', expires_in: 3600, expires_at: expiresAt,
      user: { id: userId, aud: 'authenticated', role: 'authenticated', created_at: '2026-10-01T00:00:00Z',
        app_metadata: { provider: 'discord', providers: ['discord'] }, user_metadata: { avatar_url: 'https://example.com/current-discord-avatar.png' } },
    }))
  })
  const control = { state: options.state ?? 'active', feedRequests: 0, offsets: [] as number[], failAccess: options.accessError ?? false }
  const profiles = new Map<string, { name: string; accent_color: string; background_color: string; appearance: typeof defaultAppearance; bio: string; avatar_url: string | null; play_card_frame_path: string | null; social_links: Record<string, string> }>()
  await page.route('https://lhsevzucmmzetpshpffv.supabase.co/**', async (route) => {
    const rpc = new URL(route.request().url()).pathname.split('/').at(-1)
    if (rpc === 'website_member_access') {
      await route.fulfill({
        status: control.failAccess ? 500 : 200,
        json: control.failAccess ? { message: 'Access verification unavailable' }
          : control.state === 'active' ? { state: 'active', kind: options.kind ?? 'paid', expires_at: options.kind === 'operator' ? null : options.expiresAt ?? '2099-01-01T00:00:00Z' } : { state: control.state },
      })
    } else if (rpc === 'member_current_picks') {
      control.feedRequests += 1
      const body = route.request().postDataJSON()
      const query = new URL(route.request().url()).searchParams
      const offset = Number(query.get('offset') ?? 0)
      control.offsets.push(offset)
      const limit = Number(query.get('limit') ?? 1000)
      const matching = (options.dataset ?? picks).filter((pick) => !body?.p_capper || pick.capper === body.p_capper)
      await route.fulfill({ status: options.feedError ? 500 : 200,
        json: options.feedError ? { message: 'Feed unavailable' } : matching.slice(offset, offset + limit) })
    } else if (rpc === 'capper_page_profile') {
      const name = route.request().postDataJSON().p_capper
      await route.fulfill({ json: profiles.get(name) ?? { name, accent_color: '#96d38d', background_color: '#040916', appearance: defaultAppearance, bio: '', avatar_url: null, play_card_frame_path: null, social_links: {} } })
    } else if (rpc === 'owned_capper_page') {
      await route.fulfill({ json: options.pageOwner ?? null })
    } else if (rpc === 'website_can_edit_all_cappers') {
      await route.fulfill({ json: options.editAll ?? false })
    } else if (rpc === 'save_my_pick_insight') {
      await route.fulfill({ json: true })
    } else if (rpc === 'save_capper_page') {
      const body = route.request().postDataJSON()
      const next = { name: body.p_capper, accent_color: body.p_accent_color,
        background_color: body.p_background_color, appearance: body.p_appearance, bio: body.p_bio, avatar_url: body.p_avatar_url || null,
        play_card_frame_path: profiles.get(body.p_capper)?.play_card_frame_path ?? null, social_links: body.p_social_links }
      if (!options.pageSaveError) profiles.set(next.name, next)
      await route.fulfill({ status: options.pageSaveError ? 403 : 200,
        json: options.pageSaveError ? { message: 'Verified original OPERATOR page owner required.' } : next })
    } else if (rpc === 'save_capper_play_card_frame') {
      const body = route.request().postDataJSON()
      const previous = profiles.get(body.p_capper) ?? {
        name: body.p_capper, accent_color: '#96d38d', background_color: '#040916',
        appearance: defaultAppearance, bio: '', avatar_url: null, social_links: {},
      }
      const next = { ...previous, play_card_frame_path: body.p_frame_path }
      profiles.set(body.p_capper, next)
      await route.fulfill({ json: next })
    } else if (rpc === 'public_capper_directory') {
      await route.fulfill({ json: picks.map((pick) => ({ name: pick.capper, avatar_url: profiles.get(pick.capper)?.avatar_url ?? null })) })
    } else if (rpc === 'public_settled_results') {
      await route.fulfill({ json: [] })
    } else if (rpc === 'current_capper_record_results') {
      await route.fulfill({ json: [
        { created_at: '2026-10-06T19:00:00Z', settled_at: '2026-10-06T23:00:00Z',
          sport: 'NFL', capper: 'First Capper', selection: 'Past selection', odds: 150, units: 1.25, status: 'win', net_units: 1.88, tracking_scope: 'capper', capper_record: true, avatar_url: null },
        { created_at: '2026-10-06T19:00:00Z', settled_at: '2026-10-06T23:00:00Z',
          sport: 'NFL', capper: 'First Capper', selection: 'Invalid 10u play', odds: 235125, units: 10, status: 'win', net_units: 23512.5, tracking_scope: 'capper', capper_record: true, avatar_url: null },
        ...(options.teamResults ?? []),
      ] })
    } else if (rpc === 'member_profiles') {
      await route.fulfill({ json: [{ age_verified_at: '2026-10-01T00:00:00Z', created_at: '2026-10-01T00:00:00Z',
        display_name: 'Saved Member', public_handle: 'saved-member', avatar_url: null, public_profile_enabled: true,
        timezone: 'America/Chicago', discord_alerts_enabled: true, email_alerts_enabled: false }] })
    } else if (rpc === 'logout') {
      control.state = 'signed-out'
      await route.fulfill({ json: {} })
    } else {
      await route.fulfill({ json: [] })
    }

  })
  return control
}

test('account saves automatic Discord avatar as null and preserves custom image overrides', async ({ page }) => {
  await mockApi(page, { pageOwner: 'First Capper' })
  const saves: Record<string, unknown>[] = []
  await page.route('**/rest/v1/member_profiles*', async route => {
    if (route.request().method() !== 'PATCH') return route.fallback()
    const body = route.request().postDataJSON()
    saves.push(body)
    return route.fulfill({ json: { ...body, age_verified_at: '2026-10-01T00:00:00Z', created_at: '2026-10-01T00:00:00Z' } })
  })
  await page.goto('/account')
  const avatar = page.getByLabel('Avatar image URL')
  await expect(avatar).toHaveValue('')
  await expect(page.getByText(/After changing it in Discord, sign out/)).toBeVisible()
  await page.getByRole('button', { name: 'Save profile', exact: true }).click()
  await expect(page.getByText('Profile settings saved.')).toBeVisible()
  expect(saves.at(-1)?.avatar_url).toBeNull()
  await avatar.fill('https://example.com/custom.webp')
  await page.getByRole('button', { name: 'Save profile', exact: true }).click()
  await expect.poll(() => saves.at(-1)?.avatar_url).toBe('https://example.com/custom.webp')
  await expect(page.getByText('Profile settings saved.')).toBeVisible()
  await avatar.fill('')
  await page.getByRole('button', { name: 'Save profile', exact: true }).click()
  await expect.poll(() => saves.at(-1)?.avatar_url).toBeNull()
})

test('public member profile reads the latest resolved avatar when reopened', async ({ page }) => {
  await mockApi(page)
  let avatar = 'https://example.com/old-avatar.png'
  await page.route('**/rest/v1/rpc/public_member_profile', route => route.fulfill({ json: {
    display_name: 'Chief', public_handle: 'chief', avatar_url: avatar, created_at: '2026-10-01T00:00:00Z',
    favorite_sports: [], favorite_cappers: [],
  } }))
  await page.route('https://example.com/*', route => route.fulfill({
    contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>',
  }))
  await page.goto('/members/chief')
  await expect(page.getByRole('img', { name: 'Chief avatar' })).toHaveAttribute('src', avatar)
  avatar = 'https://example.com/new-avatar.png'
  await page.reload()
  await expect(page.getByRole('img', { name: 'Chief avatar' })).toHaveAttribute('src', avatar)
})

for (const mobile of [false, true]) {
  test(`cappers navigation opens a dedicated directory and preserves the homepage listing (${mobile ? 'mobile' : 'desktop'})`, async ({ page }) => {
    if (mobile) await page.setViewportSize({ width: 390, height: 844 })
    await mockApi(page)
    await page.goto('/')
    await expect(page.locator('#cappers .capper-card')).toHaveCount(2)
    if (mobile) await page.getByRole('button', { name: 'Toggle navigation' }).click()
    await page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: 'Cappers', exact: true }).click()
    await expect(page).toHaveURL(/\/cappers$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Our cappers.' })).toBeVisible()
    await expect(page.getByText(/Records reset January 1 \(Eastern\)/)).toBeVisible()
    await expect(page.locator('.capper-card')).toHaveCount(2)
    await expect(page.locator('.hero-section, .results-section, .method-section, .membership-promo')).toHaveCount(0)
    if (mobile) await expect(page.getByRole('button', { name: 'Toggle navigation' })).toHaveAttribute('aria-expanded', 'false')
    await expect(page).toHaveTitle('Our Cappers | Playmaker Picks')
    await page.reload()
    const firstCapper = page.locator('.capper-card').filter({ hasText: 'First Capper' })
    await expect(firstCapper).toContainText('1 settled plays · 1-0')
    await expect(firstCapper).toContainText('Net units: +1.88u')
    const homepageLink = firstCapper.getByRole('link', { name: 'Open capper homepage' })
    await homepageLink.click()
    await expect(page).toHaveURL(/\/cappers\/first-capper$/)
    await expect(page.locator('.capper-profile-metrics')).toContainText('Net units+1.88u')
    await expect(page.locator('.capper-profile-results')).toContainText('1 settled plays')
    await expect(page.locator('.capper-profile-results')).not.toContainText('Invalid 10u play')
    await expect(page.locator('.capper-profile-results .result-row:not(.result-head) > span').nth(5)).toHaveText('+1.88u')
    await page.getByRole('link', { name: 'All cappers', exact: true }).click()
    await expect(page).toHaveURL(/\/cappers$/)
    await page.goto('/cappers/missing-capper')
    await page.getByRole('link', { name: 'Return to all cappers' }).click()
    await expect(page).toHaveURL(/\/cappers$/)
    await page.goto('/#cappers')
    await expect(page.locator('#cappers .capper-card')).toHaveCount(2)
    await expect(page.locator('#cappers').getByRole('heading', { name: 'Know who made the call.' })).toBeVisible()
  })
}

test('showtime wordmark and both profile URLs retain Chief picks, history and ownership', async ({ page }) => {
  const dataset = [{ ...picks[0], capper: 'Chief' }, picks[1]]
  await mockApi(page, { dataset, pageOwner: 'Chief', teamResults: [{
    created_at: '2026-10-06T19:00:00Z', settled_at: '2026-10-06T23:00:00Z', sport: 'NHL',
    capper: 'Chief', selection: 'Historical NHL play', odds: 150, units: 1, status: 'win',
    net_units: 1.5, tracking_scope: 'official', capper_record: true, record_type: 'authored',
  }] })
  await page.route('**/rest/v1/rpc/public_capper_directory*', route =>
    route.fulfill({ json: dataset.map(({ capper }) => ({ name: capper, avatar_url: null })) }))
  await page.route('**/rest/v1/rpc/capper_page_profile', route => route.fulfill({ json: {
    name: 'Chief', accent_color: '#ff0000', background_color: '#000000', bio: '', avatar_url: null,
    social_links: {}, play_card_frame_path: null, appearance: { ...defaultAppearance, name_color: '#ffcc00' },
  } }))

  await page.goto('/cappers')
  const card = page.getByRole('article').filter({ has: page.getByRole('heading', { name: 'showtime', exact: true }) })
  await expect(card.locator('h3 svg')).toBeVisible()
  // The directory shows every capper name, wordmark included, in the default white.
  await expect(card.locator('h3 svg')).toHaveCSS('fill', 'rgb(255, 255, 255)')
  await expect(card).toContainText('1 settled plays · 1-0')
  const link = card.getByRole('link', { name: 'Open capper homepage' })
  await expect(link).toHaveAttribute('href', '/cappers/showtime')
  await link.click()
  for (const slug of ['showtime', 'chief']) {
    if (slug === 'chief') {
      await page.setViewportSize({ width: 390, height: 844 })
      await page.goto('/cappers/chief')
    }
    await expect(page).toHaveURL(new RegExp(`/cappers/${slug}$`))
    await expect(page).toHaveTitle('showtime | Playmaker Picks')
    await expect(page.getByRole('button', { name: 'Edit your capper page' })).toBeVisible()
    const wordmark = page.getByRole('heading', { level: 1, name: 'showtime', exact: true }).locator('svg')
    // The saved Display name color applies to the wordmark like any other capper heading.
    await expect(wordmark).toHaveCSS('fill', 'rgb(255, 204, 0)')
    await expect(wordmark).toBeInViewport({ ratio: 1 })
    await expect(page.getByRole('table', { name: 'showtime settled results' })).toContainText('Historical NHL play')
    await expect(page.getByRole('region', { name: 'showtime current picks' })).toContainText('New NHL selection')
  }
  await page.getByRole('button', { name: 'Edit your capper page' }).click()
  const nameColor = page.getByRole('group', { name: 'Display name color' })
  await expect(nameColor.getByLabel('Automatic color')).not.toBeChecked()
  await expect(nameColor.getByLabel('Custom name color')).toHaveValue('#ffcc00')
  await page.goto('/picks')
  const board = page.getByRole('region', { name: 'Current picks', exact: true })
  await board.getByLabel('Capper', { exact: true }).first().selectOption({ label: 'showtime' })
  await expect(board.getByRole('link', { name: 'showtime', exact: true })).toHaveAttribute('href', '/cappers/showtime')
  await expect(board.locator('.current-picks-grid')).not.toContainText('First NFL selection')
})

test('capper directory shows loading, retryable errors and an empty roster', async ({ page }) => {
  await mockApi(page)
  let releaseDirectory!: () => void
  const directoryWait = new Promise<void>((resolve) => { releaseDirectory = resolve })
  let failed = true
  await page.route('**/rest/v1/rpc/public_capper_directory*', async (route) => {
    await directoryWait
    await route.fulfill({ status: failed ? 500 : 200, json: failed ? { message: 'Directory unavailable' } : [] })
  })
  await page.goto('/cappers/')
  await expect(page.getByRole('status')).toContainText('Loading capper directory')
  releaseDirectory()
  await expect(page.getByRole('alert')).toContainText('The capper directory could not be loaded.')
  failed = false
  await page.getByRole('button', { name: 'Retry', exact: true }).click()
  await expect(page.getByText('No current OPERATOR cappers are listed yet.')).toBeVisible()
  await expect(page.locator('.capper-card')).toHaveCount(0)
})

test('public history requests wait until a route needs them', async ({ page }) => {
  await mockApi(page)
  const historyRequests: string[] = []
  page.on('request', (request) => {
    if (/\/rpc\/(public_capper_directory|public_settled_results|current_capper_record_results)/.test(request.url())) {
      historyRequests.push(request.url())
    }
  })

  await page.goto('/terms')
  await expect(page.getByRole('heading', { name: 'Terms of Service' })).toBeVisible()
  expect(historyRequests).toHaveLength(0)

  await page.goto('/results')
  await expect(page.getByRole('heading', { name: 'Settled results.' })).toBeVisible()
  await expect.poll(() => historyRequests.length).toBeGreaterThan(0)
  const officialQuery = new URL(historyRequests.find((url) => url.includes('/rpc/public_settled_results'))!).searchParams
  expect(officialQuery.get('tracking_scope')).toBe('eq.official')
  expect(officialQuery.get('capper_record')).toBe('eq.false')
})

test('capper directory keeps profiles accessible when performance records fail', async ({ page }) => {
  await mockApi(page)
  await page.route('**/rest/v1/rpc/public_settled_results*', (route) => route.fulfill({ status: 500, json: { message: 'Results unavailable' } }))
  await page.goto('/cappers')
  await expect(page.locator('.capper-card')).toHaveCount(2)
  await expect(page.getByRole('alert')).toContainText('Capper performance records could not be loaded.')
  await expect(page.locator('.capper-card').filter({ hasText: 'Net units:' })).toHaveCount(0)
  await page.unroute('**/rest/v1/rpc/public_settled_results*')
  await page.getByRole('button', { name: 'Retry', exact: true }).click()
  await expect(page.locator('.capper-card').filter({ hasText: 'First Capper' })).toContainText('Net units: +1.88u')
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('owner customizes capper bio, color, avatar and links with persistent public rendering', async ({ page }) => {
  await mockApi(page, { pageOwner: 'New Capper' })
  const avatarUrl = 'https://images.example/avatar.svg'
  const avatar = page.getByRole('img', { name: 'New Capper avatar' })
  await page.route(avatarUrl, (route) => route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><circle cx="5" cy="5" r="3" fill="red"/></svg>' }))
  await page.goto('/cappers/new-capper')
  await page.getByRole('button', { name: 'Edit your capper page' }).click()
  await page.getByLabel('Bio / description').fill('My approach to finding value.')
  await page.getByLabel('Accent color').fill('#123abc')
  await page.getByLabel('Page background color').fill('#f0e0cc')
  await page.getByLabel('Profile image URL').fill(avatarUrl)
  await page.getByLabel('X URL', { exact: true }).fill('https://x.com/newcapper')
  await page.getByRole('button', { name: 'Save capper page', exact: true }).click()
  await expect(page.getByText('Capper page saved.', { exact: true })).toBeVisible()
  await expect(page.getByText('My approach to finding value.', { exact: true })).toBeVisible()
  await expect(avatar).toHaveAttribute('src', avatarUrl)
  await expect(avatar).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
  await expect(page.getByRole('navigation', { name: 'New Capper social links' }).getByRole('link', { name: 'X', exact: true })).toHaveAttribute('href', 'https://x.com/newcapper')
  await expect(page.locator('.capper-custom-profile')).toHaveCSS('border-top-color', 'rgb(18, 58, 188)')
  await expect(page.locator('.capper-home')).toHaveCSS('background-color', 'rgb(240, 224, 204)')
  await expect(page.locator('.capper-home')).toHaveCSS('color', 'rgb(17, 17, 17)')
  await page.reload()
  await expect(page.getByText('My approach to finding value.', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Edit your capper page' })).toBeVisible()
  await expect(page.locator('.capper-home')).toHaveCSS('background-color', 'rgb(240, 224, 204)')
  await page.goto('/cappers')
  await expect(avatar).toHaveAttribute('src', avatarUrl)
  await expect(avatar).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
  await page.goto('/')
  await expect(avatar).toHaveAttribute('src', avatarUrl)
  await expect(avatar).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
  await expect(page.locator('.site-header')).toHaveCSS('background-color', 'rgba(7, 7, 15, 0.94)')
})

test('another capper cannot see editing controls and failed saves remain explicit', async ({ page }) => {
  await mockApi(page, { pageOwner: 'First Capper', pageSaveError: true })
  await page.goto('/cappers/new-capper')
  await expect(page.locator('.capper-custom-profile')).toHaveCSS('border-top-color', 'rgb(150, 211, 141)')
  await expect(page.getByRole('button', { name: 'Edit your capper page' })).toHaveCount(0)
  await page.goto('/cappers/first-capper')
  await page.getByRole('button', { name: 'Edit your capper page' }).click()
  await page.getByLabel('Bio / description').fill('Unsaved bio')
  await page.getByRole('button', { name: 'Save capper page', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Page was not saved.')
  await expect(page.getByText('Capper page saved.', { exact: true })).toHaveCount(0)
})

test('owner uploads avatar to own folder as resized WebP with transparency and persists its public URL', async ({ page }) => {
  await mockApi(page, { pageOwner: 'New Capper' })
  const uploads: { path: string; type: string; body: Buffer }[] = []
  await page.route('**/storage/v1/object/website-assets/**', async (route) => {
    uploads.push({ path: new URL(route.request().url()).pathname, type: route.request().headers()['content-type'], body: route.request().postDataBuffer()! })
    await route.fulfill({ json: { Key: 'uploaded' } })
  })
  await page.route('**/storage/v1/object/public/website-assets/**', (route) => route.fulfill({
    contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10" fill="red"/></svg>',
  }))
  await page.goto('/cappers/new-capper')
  await page.getByRole('button', { name: 'Edit your capper page' }).click()
  const png = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 1024
    canvas.height = 768
    const context = canvas.getContext('2d')!
    context.fillStyle = 'red'
    context.fillRect(256, 192, 512, 384)
    return canvas.toDataURL('image/png').split(',')[1]
  })
  await page.getByLabel('Upload profile image').setInputFiles({
    name: 'avatar.png', mimeType: 'image/png',
    buffer: Buffer.from(png, 'base64'),
  })
  await page.getByRole('button', { name: 'Save capper page', exact: true }).click()
  await expect(page.getByText('Capper page saved.', { exact: true })).toBeVisible()
  expect(uploads).toHaveLength(1)
  expect(uploads[0].path).toMatch(/\/website-assets\/capper-avatars\/11111111-1111-1111-1111-111111111111\/[0-9a-f-]{36}\.webp$/)
  expect(uploads[0].type).toContain('multipart/form-data')
  expect(uploads[0].body.toString('latin1')).toContain('Content-Type: image/webp')
  const start = uploads[0].body.indexOf(Buffer.from('RIFF'))
  const size = uploads[0].body.readUInt32LE(start + 4) + 8
  const image = await page.evaluate(async (base64) => {
    const bytes = Uint8Array.from(atob(base64), (character) => character.charCodeAt(0))
    const bitmap = await createImageBitmap(new Blob([bytes], { type: 'image/webp' }))
    const canvas = document.createElement('canvas')
    canvas.width = bitmap.width
    canvas.height = bitmap.height
    const context = canvas.getContext('2d')!
    context.drawImage(bitmap, 0, 0)
    bitmap.close()
    return {
      dimensions: [canvas.width, canvas.height],
      cornerAlpha: context.getImageData(0, 0, 1, 1).data[3],
      centerAlpha: context.getImageData(canvas.width / 2, canvas.height / 2, 1, 1).data[3],
    }
  }, uploads[0].body.subarray(start, start + size).toString('base64'))
  expect(image).toEqual({ dimensions: [512, 384], cornerAlpha: 0, centerAlpha: 255 })
  await expect(page.getByRole('img', { name: 'New Capper avatar' })).toHaveAttribute('src', /\/object\/public\/website-assets\/capper-avatars\/.*\.webp$/)
})

test('invalid image file does not upload or save', async ({ page }) => {
  await mockApi(page, { pageOwner: 'New Capper' })
  await page.goto('/cappers/new-capper')
  await page.getByRole('button', { name: 'Edit your capper page' }).click()
  await page.getByLabel('Upload profile image').setInputFiles({ name: 'script.svg', mimeType: 'image/svg+xml', buffer: Buffer.from('<svg/>') })
  await page.getByRole('button', { name: 'Save capper page', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Choose a PNG, JPEG or WebP')
  await expect(page.getByText('Capper page saved.', { exact: true })).toHaveCount(0)
})

test('banner upload is resized to 1600px and displayed from the saved public URL', async ({ page }) => {
  await mockApi(page, { pageOwner: 'New Capper' })
  const uploads: Buffer[] = []
  let path = ''
  await page.route('**/storage/v1/object/website-assets/**', async (route) => {
    const upload = route.request().postDataBuffer()
    if (upload) uploads.push(upload)
    path = new URL(route.request().url()).pathname
    await route.fulfill({ json: { Key: 'uploaded' } })
  })
  await page.route('**/storage/v1/object/public/website-assets/**', (route) => route.fulfill({
    contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="30"/>',
  }))
  await page.goto('/cappers/new-capper')
  await page.getByRole('button', { name: 'Edit your capper page' }).click()
  const png = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 3200; canvas.height = 1200
    canvas.getContext('2d')!.fillRect(0, 0, 3200, 1200)
    return canvas.toDataURL('image/png').split(',')[1]
  })
  await page.getByLabel('Upload banner image').setInputFiles({ name: 'banner.png', mimeType: 'image/png', buffer: Buffer.from(png, 'base64') })
  await page.getByRole('button', { name: 'Save capper page', exact: true }).click()
  await expect(page.getByText('Capper page saved.', { exact: true })).toBeVisible()
  expect(path).toContain('/website-assets/capper-avatars/11111111-1111-1111-1111-111111111111/')
  const body = uploads[0]
  expect(uploads).toHaveLength(1)
  if (!body) throw new Error('Expected banner upload.')
  const start = body.indexOf(Buffer.from('RIFF'))
  const size = body.readUInt32LE(start + 4) + 8
  const dimensions = await page.evaluate(async (base64) => {
    const bytes = Uint8Array.from(atob(base64), (character) => character.charCodeAt(0))
    const bitmap = await createImageBitmap(new Blob([bytes], { type: 'image/webp' }))
    const result = [bitmap.width, bitmap.height]
    bitmap.close()
    return result
  }, body.subarray(start, start + size).toString('base64'))
  expect(dimensions).toEqual([1600, 600])
  await expect(page.getByRole('img', { name: 'New Capper banner' })).toHaveAttribute('src', /\/object\/public\/website-assets\/capper-avatars\/.*\.webp$/)
})

test('capper can preview and download a sample card, then save a transparent frame for new plays', async ({ page }) => {
  await mockApi(page, { pageOwner: 'New Capper' })
  const uploads: { path: string; body: Buffer }[] = []
  await page.route('**/storage/v1/object/website-assets/**', async (route) => {
    uploads.push({ path: new URL(route.request().url()).pathname, body: route.request().postDataBuffer()! })
    await route.fulfill({ json: { Key: 'uploaded' } })
  })
  await page.goto('/cappers/new-capper')
  await page.getByRole('button', { name: 'Edit your capper page' }).click()
  const png = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 1200
    canvas.height = 900
    const context = canvas.getContext('2d')!
    context.strokeStyle = '#b8ff3d'
    context.lineWidth = 40
    context.strokeRect(20, 20, canvas.width - 40, canvas.height - 40)
    return canvas.toDataURL('image/png').split(',')[1]
  })
  await page.getByLabel('Upload transparent PNG or WebP frame').setInputFiles({
    name: 'frame.png', mimeType: 'image/png', buffer: Buffer.from(png, 'base64'),
  })
  await page.getByRole('button', { name: 'Generate example card' }).click()
  const preview = page.getByRole('img', { name: 'Sample capper play card preview, not a tracked play' })
  await expect(preview).toBeVisible()
  expect(await preview.evaluate((image: HTMLImageElement) => [image.naturalWidth, image.naturalHeight])).toEqual([1200, 900])
  await expect(page.getByRole('link', { name: 'Download example card PNG' })).toHaveAttribute('download', 'capper-play-card-example.png')
  await page.getByRole('button', { name: 'Save play-card frame' }).click()
  await expect(page.getByText('Play-card frame saved. It will be used for new capper plays.')).toBeVisible()
  expect(uploads).toHaveLength(1)
  expect(uploads[0].path).toMatch(/\/website-assets\/capper-frames\/11111111-1111-1111-1111-111111111111\/[0-9a-f-]{36}\.webp$/)
  expect(uploads[0].body.toString('latin1')).toContain('Content-Type: image/webp')
})

test('capper can edit own pick insight on the board but not another authors pick', async ({ page }) => {
  await mockApi(page, { pageOwner: 'New Capper' })
  await page.goto('/picks')
  const ownPick = page.getByRole('article').filter({ hasText: 'New NHL selection' })
  const otherPick = page.getByRole('article').filter({ hasText: 'First NFL selection' })
  await expect(otherPick.getByRole('button', { name: 'Edit your insight' })).toHaveCount(0)
  await ownPick.getByRole('button', { name: 'Edit your insight' }).click()
  await ownPick.getByLabel('Your reasoning for this pick').fill('My updated capper reasoning')
  await ownPick.getByRole('button', { name: 'Save insight', exact: true }).click()
  await expect(ownPick.getByText('Insight saved.', { exact: true })).toBeVisible()
  await ownPick.getByText('Capper insight', { exact: true }).click()
  await expect(ownPick.getByText('My updated capper reasoning', { exact: true })).toBeVisible()
})

test('capper can add missing insight on their page and failed changes remain explicit', async ({ page }) => {
  await mockApi(page, { pageOwner: 'New Capper', dataset: [{ ...picks[0], analysis: '' }] })
  await page.goto('/cappers/new-capper')
  await page.getByRole('button', { name: 'Add your insight' }).click()
  await page.getByLabel('Your reasoning for this pick').fill('First justification')
  await page.route('**/rest/v1/rpc/save_my_pick_insight', (route) => route.fulfill({
    status: 403, json: { message: 'Only the original author can submit insight.' },
  }))
  await page.getByRole('button', { name: 'Save insight', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Insight was not saved.')
  await expect(page.getByText('Capper insight', { exact: true })).toHaveCount(0)
})

test('Owner role editor can customize another capper page and edit every open insight', async ({ page }) => {
  await mockApi(page, { editAll: true, kind: 'owner' })
  await page.goto('/cappers/new-capper')
  await page.getByRole('button', { name: 'Edit your capper page' }).click()
  await page.getByLabel('Bio / description').fill('Updated by site Owner')
  await page.getByRole('button', { name: 'Save capper page', exact: true }).click()
  await expect(page.getByText('Updated by site Owner', { exact: true })).toBeVisible()
  await page.goto('/picks')
  await expect(page.getByRole('button', { name: 'Edit your insight' })).toHaveCount(2)
  const pick = page.getByRole('article').filter({ hasText: 'First NFL selection' })
  await pick.getByRole('button', { name: 'Edit your insight' }).click()
  await pick.getByLabel('Your reasoning for this pick').fill('Owner-assisted reasoning')
  await pick.getByRole('button', { name: 'Save insight', exact: true }).click()
  await expect(pick.getByText('Insight saved.', { exact: true })).toBeVisible()
})

test('custom colors, font, banner and section order persist and render in DOM order', async ({ page }) => {
  await mockApi(page, { pageOwner: 'New Capper' })
  await page.route('https://images.example/banner.png', (route) => route.fulfill({
    contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="30"><rect width="100" height="30" fill="blue"/></svg>',
  }))
  await page.goto('/cappers/new-capper')
  await page.getByRole('button', { name: 'Edit your capper page' }).click()
  await page.getByRole('group', { name: 'Display name color' }).getByLabel('Automatic color').uncheck()
  await page.getByLabel('Custom name color').fill('#ffcc00')
  await page.getByRole('group', { name: 'Link color' }).getByLabel('Automatic color').uncheck()
  await page.getByLabel('Custom link color').fill('#99ddff')
  await page.getByRole('group', { name: 'Body text color' }).getByLabel('Automatic color').uncheck()
  await page.getByLabel('Custom text color').fill('#eeeeee')
  await page.getByLabel('Heading font').selectOption('georgia')
  await page.getByLabel('Banner image URL').fill('https://images.example/banner.png')
  await page.getByLabel('Website URL', { exact: true }).fill('https://example.com')
  await page.getByRole('button', { name: 'Move Current picks up' }).click()
  await page.getByRole('button', { name: 'Save capper page', exact: true }).click()
  await expect(page.getByText('Capper page saved.', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'New Capper', exact: true })).toHaveCSS('color', 'rgb(255, 204, 0)')
  await expect(page.getByRole('heading', { name: 'New Capper', exact: true })).toHaveCSS('font-family', 'Georgia, serif')
  await expect(page.getByRole('navigation', { name: 'New Capper social links' }).getByRole('link', { name: 'Website' })).toHaveCSS('color', 'rgb(153, 221, 255)')
  await expect(page.locator('.capper-home')).toHaveCSS('color', 'rgb(238, 238, 238)')
  await expect(page.getByRole('img', { name: 'New Capper banner' })).toBeVisible()
  expect(await page.locator('[data-capper-section]').evaluateAll((elements) => elements.map((element) => element.getAttribute('data-capper-section')))).toEqual(['picks', 'stats', 'charts', 'results'])
  await page.reload()
  await expect(page.getByRole('img', { name: 'New Capper banner' })).toBeVisible()
  expect(await page.locator('[data-capper-section]').evaluateAll((elements) => elements.map((element) => element.getAttribute('data-capper-section')))).toEqual(['picks', 'stats', 'charts', 'results'])
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

test('homepage gives visitors only an open official count', async ({ page }) => {
  const control = await mockApi(page, { state: 'signed-out' })
  await page.route('**/rest/v1/rpc/public_open_official_play_count', route => route.fulfill({ json: 2 }))
  await page.goto('/')
  const section = page.getByRole('region', { name: 'Open official plays' })
  await expect(section).toContainText('2 official plays are open.')
  await expect(section.getByRole('link', { name: 'Join HIGHROLLER' })).toHaveAttribute('href', '/membership')
  await expect(section.getByRole('article')).toHaveCount(0)
  expect(control.feedRequests).toBe(0)
})

test('homepage shows members open official plays with their Discord artwork', async ({ page }) => {
  await mockApi(page, { dataset: [{ ...picks[0], capper: 'Official Playmaker Picks' }, picks[1]] })
  await page.route('**/rest/v1/rpc/member_pick_art', route => route.fulfill({ json: [
    { play_id: 2, badge_base64: 'iVBORw0KGgo=', badge_label: 'Devils @ Rangers' },
  ] }))
  await page.goto('/')
  const section = page.getByRole('region', { name: 'Open official plays' })
  await expect(section.getByRole('article')).toHaveCount(1)
  await expect(section).toContainText('New NHL selection')
  await expect(section).toContainText('To win: 1.67u')
  await expect(section.getByRole('img', { name: 'Devils @ Rangers' })).toHaveAttribute('src', 'data:image/png;base64,iVBORw0KGgo=')
})

test('capper page collapses open plays into a menu per sport', async ({ page }) => {
  await mockApi(page, { dataset: [{ ...picks[0], capper: 'First Capper' }, picks[1]] })
  await page.goto('/cappers/first-capper')
  await expect(page.locator('.current-picks-sport summary')).toHaveText(['NFL (1)', 'NHL (1)'])
  await expect(page.getByRole('heading', { name: 'First NFL selection' })).toHaveCount(0)
  await page.locator('.current-picks-sport summary', { hasText: 'NFL' }).click()
  await expect(page.getByRole('heading', { name: 'First NFL selection' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'New NHL selection' })).toHaveCount(0)
})

test('filters by sport/capper and opens a current-only capper page', async ({ page }) => {
  await mockApi(page)
  await page.goto('/picks')
  await expect(page.getByRole('heading', { name: 'Expert picks.' })).toBeVisible()
  await expect(page.getByText('Browse team and capper picks with odds, units risked, and post times. Insights are shown when available.')).toBeVisible()
  await expect(page.getByRole('article')).toHaveCount(2)
  // The past-writeups archive below has its own Sport and Capper filters.
  const board = page.locator('.current-picks-toolbar').first()
  await board.getByLabel('Sport', { exact: true }).selectOption('NFL')
  await expect(page.getByRole('article')).toHaveCount(1)
  await expect(page.getByRole('heading', { name: 'First NFL selection' })).toBeVisible()
  await board.getByLabel('Capper', { exact: true }).selectOption('New Capper')
  await expect(page.getByText('No published open picks match these filters.')).toBeVisible()
  await board.getByLabel('Sport', { exact: true }).selectOption('All')
  await page.getByRole('link', { name: 'Capper page & settled record' }).click()
  await expect(page).toHaveURL(/\/cappers\/new-capper$/)
  await expect(page.getByRole('heading', { name: 'New Capper', exact: true })).toBeVisible()
  await expect(page.getByText("See New Capper's latest picks, including odds, units risked, and post times. Insights are shown when available.")).toBeVisible()
  await expect(page.getByRole('heading', { name: 'New NHL selection' })).toBeVisible()
  await expect(page.getByText('No settled results yet.')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'First NFL selection' })).toHaveCount(0)
})

test('OPERATOR access renders the picks board without claiming paid membership', async ({ page }) => {
  await mockApi(page, { kind: 'operator' })
  await page.goto('/picks')
  await expect(page.getByText('HIGHROLLER team access', { exact: false })).toBeVisible()
  await expect(page.getByRole('article')).toHaveCount(2)
  await expect(page.getByText('HIGHROLLER paid access', { exact: false })).toHaveCount(0)
})

for (const [state, message] of [
  ['signed-out', 'Current picks are for HIGHROLLER members.'],
  ['age-required', 'Complete age verification'],
  ['discord-required', 'A verified Discord sign-in is required.'],
  ['launch-pending', 'Membership is live, but website premium access is currently unavailable.'],
  ['membership-required', 'No current verified HIGHROLLER access was found.'],
]) {
  test(`${state} does not request or display premium picks`, async ({ page }) => {
    const control = await mockApi(page, { state })
    await page.goto('/picks')
    await expect(page.getByText(message, { exact: false })).toBeVisible()
    await expect(page.getByRole('article')).toHaveCount(0)
    expect(control.feedRequests).toBe(0)
  })
}

test('revoked access clears previously loaded picks', async ({ page }) => {
  const control = await mockApi(page)
  await page.goto('/picks')
  await expect(page.getByRole('article')).toHaveCount(2)
  control.state = 'membership-required'
  await page.getByRole('button', { name: 'Refresh picks & access' }).click()
  await expect(page.getByText('No current verified HIGHROLLER access was found.', { exact: false })).toBeVisible()
  await expect(page.getByRole('article')).toHaveCount(0)
})

test('access verification failure is explicit and retry recovers', async ({ page }) => {
  const control = await mockApi(page, { accessError: true })
  await page.goto('/picks')
  await expect(page.getByRole('alert')).toContainText('Membership access could not be verified')
  expect(control.feedRequests).toBe(0)
  control.failAccess = false
  await page.getByRole('button', { name: 'Retry access check' }).click()
  await expect(page.getByRole('article')).toHaveCount(2)
})

test('feed failure is not presented as an empty successful board', async ({ page }) => {
  await mockApi(page, { feedError: true })
  await page.goto('/picks')
  await expect(page.getByRole('alert')).toContainText('Current picks could not be loaded')
  await expect(page.getByRole('article')).toHaveCount(0)
  await expect(page.getByText('No published open picks', { exact: false })).toHaveCount(0)
})

test('mobile board fits viewport and navigation reaches picks', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await mockApi(page)
  await page.goto('/picks')
  await expect(page.getByRole('article')).toHaveCount(2)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.getByRole('button', { name: 'Toggle navigation' }).click()
  await expect(page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: 'Expert Picks' })).toBeVisible()
})

test('larger boards fetch every page and progressively display results', async ({ page }) => {
  const dataset = Array.from({ length: 1001 }, (_, index) => ({ ...picks[0], id: index + 1, selection: `Selection ${index + 1}` }))
  const control = await mockApi(page, { dataset })
  await page.goto('/picks')
  await expect(page.getByText('1001 open plays')).toBeVisible()
  expect(control.offsets).toContain(0)
  expect(control.offsets).toContain(1000)
  await expect(page.getByRole('article')).toHaveCount(50)
  await page.getByRole('button', { name: 'Show more picks' }).click()
  await expect(page.getByRole('article')).toHaveCount(100)
})

for (const rosterUnavailable of [false, true]) {
test(`account reloads saved profile controls and displays verified membership; sign-out closes picks (${rosterUnavailable ? 'unavailable' : 'available'} roster)`, async ({ page }) => {
  await mockApi(page)
  if (rosterUnavailable) {
    await page.route('**/rest/v1/rpc/public_favorite_cappers*', (route) => route.fulfill({
      status: 400, json: { message: 'Website capper roster is unavailable or stale. Check the bot OPERATOR role sync.' },
    }))
  }
  await page.addInitScript(() => {
    const userId = '11111111-1111-1111-1111-111111111111'
    const expiresAt = Math.floor(Date.now() / 1000) + 3600
    const token = `${btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' }))}.${btoa(JSON.stringify({ sub: userId, exp: expiresAt, aud: 'authenticated', role: 'authenticated' }))}.test-signature`
    localStorage.setItem('sb-lhsevzucmmzetpshpffv-auth-token', JSON.stringify({
      access_token: token, refresh_token: 'synthetic-refresh', token_type: 'bearer', expires_in: 3600, expires_at: expiresAt,
      user: { id: userId, aud: 'authenticated', role: 'authenticated', created_at: '2026-10-01T00:00:00Z',
        app_metadata: { provider: 'discord', providers: ['discord'] }, user_metadata: { full_name: 'Discord Name' },
        identities: [{ provider: 'discord', provider_id: '123456789', user_id: userId }] },
    }))
  })
  await page.goto('/account')
  await expect(page.getByLabel('Display name', { exact: true })).toHaveValue('Saved Member')
  await expect(page.getByLabel('Public handle', { exact: false })).toHaveValue('saved-member')
  await expect(page.getByLabel('Time zone', { exact: false })).toHaveValue('America/Chicago')
  await expect(page.getByLabel('Make my profile public')).toBeChecked()
  await expect(page.getByText('HIGHROLLER paid', { exact: true })).toBeVisible()
  if (rosterUnavailable) {
    await expect(page.getByRole('alert')).toContainText('Capper choices are unavailable.')
    await expect(page.getByRole('heading', { name: 'Account settings.' })).toBeVisible()
    await page.unroute('**/rest/v1/rpc/public_favorite_cappers*')
    await page.getByRole('button', { name: 'Retry capper choices' }).click()
    await expect(page.getByRole('alert')).toHaveCount(0)
    await expect(page.getByLabel('Display name', { exact: true })).toHaveValue('Saved Member')
  }
  await page.getByRole('button', { name: 'Sign out', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Continue with Discord' })).toBeVisible()
  await page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: 'Expert Picks' }).click()
  await expect(page.getByText('Current picks are for HIGHROLLER members.', { exact: false })).toBeVisible()
  await expect(page.getByRole('article')).toHaveCount(0)
})
}

test('a failed Discord callback is explained on the account page instead of ignored', async ({ page }) => {
  await mockApi(page)
  await page.goto('/account?error=server_error&error_code=unexpected_failure'
    + '&error_description=Unable+to+exchange+external+code%3A+gxJ5'
    + '#error=server_error&error_code=unexpected_failure&error_description=Unable+to+exchange+external+code%253A+gxJ5&sb=')
  const alert = page.getByRole('alert')
  await expect(alert).toContainText('Discord sign-in did not complete: Unable to exchange external code: gxJ5.')
  await expect(alert).toContainText('continue in this browser rather than the Discord app')
  await expect(page.getByRole('button', { name: 'Continue with Discord' })).toBeVisible()
  await expect(page).toHaveURL(/\/account$/)
})

test('no published open picks has a distinct empty state', async ({ page }) => {
  await mockApi(page, { dataset: [] })
  await page.goto('/picks')
  await expect(page.getByText('No published open picks.', { exact: false })).toBeVisible()
  await expect(page.getByText('0 open plays')).toBeVisible()
})

test('historical non-operators cannot become capper pages from settled records', async ({ page }) => {
  await mockApi(page)
  await page.route('**/rest/v1/rpc/public_capper_directory*', (route) => route.fulfill({ json: [{ name: 'New Capper', avatar_url: null }] }))
  await page.goto('/cappers/first-capper')
  await expect(page.getByRole('heading', { name: 'Profile not found' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Current picks.' })).toHaveCount(0)
})

test('capper profile separates authored plays from team plays tailed with a thumbs-up', async ({ page }) => {
  await mockApi(page, { teamResults: [
    { created_at: '2026-10-07T18:00:00Z', settled_at: '2026-10-07T22:00:00Z',
      sport: 'NFL', capper: 'First Capper', selection: 'Tailed team play', odds: 100, units: 1,
      status: 'loss', net_units: -1, tracking_scope: 'official', capper_record: true, record_type: 'tailed',
      analysis: 'Saved team writeup' },
  ] })
  const profileRequests: string[] = []
  page.on('request', (request) => {
    if (/\/rpc\/(public_settled_results|current_capper_record_results)/.test(request.url())) {
      profileRequests.push(request.url())
    }
  })
  await page.goto('/cappers/first-capper')
  const breakdown = page.locator('.capper-record-breakdown')
  await expect(breakdown).toContainText('Authored plays')
  await expect(breakdown.locator('article').nth(0)).toContainText('1-0')
  await expect(breakdown.locator('article').nth(0)).toContainText('1 settled · +1.88u')
  await expect(breakdown).toContainText('Tailed separately')
  await expect(breakdown.locator('article').nth(1)).toContainText('0-1')
  await expect(breakdown.locator('article').nth(1)).toContainText('1 settled · -1u')
  await expect(page.locator('.capper-profile-results')).toContainText('Tailed · thumbs-up')
  await page.locator('.capper-profile-results').getByText('Capper insight', { exact: true }).click()
  await expect(page.locator('.capper-profile-results')).toContainText('Saved team writeup')
  expect(profileRequests).toHaveLength(1)
  expect(profileRequests.every((url) => new URL(url).searchParams.get('capper') === 'eq.First Capper')).toBe(true)
})

test('individual record resets in an open tab at Eastern New Year without resetting team history', async ({ page }) => {
  await page.clock.install({ time: new Date('2027-01-01T04:59:30Z') })
  await mockApi(page)
  const play = { created_at: '2026-12-30T12:00:00Z', settled_at: '2027-01-01T04:58:00Z',
    sport: 'NFL', capper: 'First Capper', selection: 'December winner', odds: 100, units: 1,
    status: 'win', net_units: 1, tracking_scope: 'capper', capper_record: true, record_type: 'authored' }
  let newYear = false
  await page.route('**/rpc/current_capper_record_results*', route => route.fulfill({ json: newYear ? [] : [play] }))
  await page.route('**/rpc/public_settled_results*', route => route.fulfill({ json: [
    { ...play, tracking_scope: 'official', capper_record: false, capper: 'Official Playmaker Picks', selection: 'December team winner' },
  ] }))
  await page.goto('/')
  const card = page.locator('.capper-card').filter({ hasText: 'First Capper' })
  await expect(card).toContainText('1 settled plays · 1-0')
  await card.getByRole('link').click()
  await expect(page.locator('.capper-profile-results')).toContainText('December winner')
  newYear = true
  await page.clock.fastForward(30_000)
  await expect(page.getByText(/2027 individual record/)).toBeVisible()
  await expect(page.locator('.capper-profile-results')).toContainText('No settled results yet.')
  await expect(page.locator('.capper-profile-metrics')).toContainText('Record0-0')
  await page.getByRole('link', {name:'All cappers', exact:true}).click()
  await expect(card).toContainText('0 settled plays · 0-0')
  await page.getByRole('link', {name:'Playmaker Picks home'}).click()
  await expect(page.getByRole('table', {name:'Verified settled results'})).toContainText('December team winner')
})

test('capper pages can switch back to a finished year after the reset', async ({ page }) => {
  await page.clock.setFixedTime(new Date('2027-01-02T12:00:00Z'))
  await mockApi(page)
  const play = { created_at: '2026-12-30T12:00:00Z', settled_at: '2026-12-31T12:00:00Z',
    sport: 'NFL', capper: 'First Capper', selection: 'Last year winner', odds: 100, units: 1,
    status: 'win', net_units: 1, tracking_scope: 'capper', capper_record: true, record_type: 'authored' }
  await page.route('**/rpc/current_capper_record_results*', route => route.fulfill({ json: [] }))
  const requestedYears: number[] = []
  await page.route('**/rpc/capper_record_results*', route => {
    requestedYears.push(route.request().postDataJSON().p_year)
    return route.fulfill({ json: [play] })
  })
  await page.goto('/cappers')
  const card = page.locator('.capper-card').filter({ hasText: 'First Capper' })
  await expect(card).toContainText('0 settled plays · 0-0')
  await page.getByRole('group', { name: 'Record year' }).getByRole('button', { name: '2026' }).click()
  await expect(card).toContainText('1 settled plays · 1-0')
  await card.getByRole('link').click()
  await expect(page.getByText(/2026 individual record/)).toBeVisible()
  await expect(page.locator('.capper-profile-results')).toContainText('Last year winner')
  await page.getByRole('group', { name: 'Record year' }).getByRole('button', { name: '2027' }).click()
  await expect(page.locator('.capper-profile-results')).toContainText('No settled results yet.')
  expect(new Set(requestedYears)).toEqual(new Set([2026]))
})

for (const [name, expiresAt, elapsed] of [
  ['pass expiry', '2026-10-08T01:00:05Z', 5000],
] as const) {
  test(`${name} automatically hides previously loaded picks`, async ({ page }) => {
    await page.clock.install({ time: new Date('2026-10-08T01:00:00Z') })
    const control = await mockApi(page, { expiresAt })
    await page.goto('/picks')
    await expect(page.getByRole('article')).toHaveCount(2)
    control.state = 'membership-required'
    await page.clock.fastForward(elapsed)
    await expect(page.getByText('No current verified HIGHROLLER access was found.', { exact: false })).toBeVisible()
    await expect(page.getByRole('article')).toHaveCount(0)
  })
}
