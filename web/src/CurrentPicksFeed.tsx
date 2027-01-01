import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'
import { capperDisplayName, capperSlug } from './capperIdentity'
import CapperName from './CapperName'
import { MemberAccessNotice } from './MemberAccess'
import { useMemberAccess } from './memberAccessContext'
import { supabase } from './supabaseClient'
import PickInsightEditor from './PickInsightEditor'
import PastPicksFeed from './PastPicksFeed'

type CurrentPick = {
  id: number
  created_at: string
  sport: string
  capper: string
  avatar_url: string | null
  selection: string
  analysis: string
  odds: number
  units: number
  approval_yes: number | null
  eligible_cappers: number | null
  approval_policy: 'roster-v1' | 'slip-v1' | 'slip-v3' | null
  approval_no: number | null
  approval_pass: number | null
  can_edit_insight: boolean
}

function parsePicks(value: unknown): CurrentPick[] {
  if (!Array.isArray(value)) throw new Error('Unexpected current-picks response.')
  return value.map((row: unknown) => {
    if (!row || typeof row !== 'object' || !('id' in row) || typeof row.id !== 'number'
      || !('created_at' in row) || typeof row.created_at !== 'string' || !Number.isFinite(Date.parse(row.created_at))
      || !('sport' in row) || typeof row.sport !== 'string'
      || !('capper' in row) || typeof row.capper !== 'string'
      || !('selection' in row) || typeof row.selection !== 'string'
      || !('analysis' in row) || typeof row.analysis !== 'string'
      || !('odds' in row) || typeof row.odds !== 'number' || !Number.isFinite(row.odds)
      || !('units' in row) || typeof row.units !== 'number' || !Number.isFinite(row.units)
      || !('avatar_url' in row) || (row.avatar_url !== null && typeof row.avatar_url !== 'string')) {
      throw new Error('Unexpected current-picks record.')
    }
    const approvalYes = 'approval_yes' in row ? row.approval_yes : null
    const eligibleCappers = 'eligible_cappers' in row ? row.eligible_cappers : null
    const policy = 'approval_policy' in row ? row.approval_policy : approvalYes === null ? null : 'roster-v1'
    const opposed = 'approval_no' in row ? row.approval_no : null
    const passed = 'approval_pass' in row ? row.approval_pass : null
    const canEditInsight = 'can_edit_insight' in row ? row.can_edit_insight : false
    if (canEditInsight !== null && typeof canEditInsight !== 'boolean') throw new Error('Unexpected insight editing permission.')
    if (policy !== null && policy !== 'roster-v1' && policy !== 'slip-v1' && policy !== 'slip-v3') throw new Error('Unknown team approval policy.')
    if ((approvalYes !== null || eligibleCappers !== null || policy !== null) && (
      typeof approvalYes !== 'number' || !Number.isInteger(approvalYes)
      || typeof eligibleCappers !== 'number' || !Number.isInteger(eligibleCappers) || approvalYes > eligibleCappers
      || (policy === 'slip-v1'
        ? eligibleCappers < 2 || approvalYes < 2
          || typeof opposed !== 'number' || !Number.isInteger(opposed) || opposed < 0 || opposed >= approvalYes
          || typeof passed !== 'number' || !Number.isInteger(passed) || passed < 0
          || approvalYes + opposed + passed > eligibleCappers || row.units !== Math.min(approvalYes - 1, 3)
        : policy === 'slip-v3'
          ? ![0, 1].includes(eligibleCappers) || approvalYes !== eligibleCappers
            || opposed !== 0 || passed !== 0 || row.units < 1 || row.units > 3
            || Math.abs(row.units * 4 - Math.round(row.units * 4)) > 1e-8
        : policy !== 'roster-v1' || ![3, 4, 5].includes(eligibleCappers)
          || approvalYes <= Math.floor(eligibleCappers / 2)
          || row.units !== (eligibleCappers === 3 ? approvalYes : approvalYes - eligibleCappers + 3))
    )) throw new Error('Unexpected official team approval.')
    return { id: row.id, created_at: row.created_at, sport: row.sport, capper: row.capper,
      selection: row.selection, analysis: row.analysis, odds: row.odds, units: row.units, avatar_url: row.avatar_url,
      approval_yes: approvalYes, eligible_cappers: eligibleCappers,
      approval_policy: policy, approval_no: typeof opposed === 'number' ? opposed : null,
      approval_pass: typeof passed === 'number' ? passed : null, can_edit_insight: canEditInsight === true }
  })
}

type PickArt = { badge_base64: string; badge_label: string }

function PickGrid({ picks, actions }: { picks: CurrentPick[]; actions?: (pick: CurrentPick) => ReactNode }) {
  const [art, setArt] = useState<Record<number, PickArt>>({})
  const requested = useRef(new Set<number>())

  useEffect(() => {
    const ids = picks.map((pick) => pick.id).filter((id) => !requested.current.has(id))
    for (let start = 0; start < ids.length; start += 50) {
      const batch = ids.slice(start, start + 50)
      batch.forEach((id) => requested.current.add(id))
      // Artwork is decoration: a card stays readable if it cannot be loaded.
      void supabase.rpc('member_pick_art', { p_play_ids: batch }).then(({ data, error }) => {
        if (error || !Array.isArray(data)) return
        const rows = data.filter((row) => typeof row?.play_id === 'number' && typeof row.badge_base64 === 'string' && typeof row.badge_label === 'string')
        setArt((current) => ({ ...current, ...Object.fromEntries(rows.map((row) => [row.play_id, row])) }))
      })
    }
  }, [picks])

  return <div className="current-picks-grid">{picks.map((pick) => {
    const image = art[pick.id]
    const toWin = pick.units * (pick.odds > 0 ? pick.odds / 100 : 100 / Math.abs(pick.odds))
    return <article className="current-pick-card" key={pick.id}>
      <header>
        <div className="current-pick-author">
          {pick.avatar_url && <img src={pick.avatar_url} alt="" />}
          {pick.capper === 'Official Playmaker Picks'
            ? <span>{pick.capper}</span>
            : <Link to={`/cappers/${capperSlug(pick.capper)}`}><CapperName name={pick.capper} /></Link>}
        </div>
        <span>{pick.sport} · Open</span>
      </header>
      <div className="current-pick-embed">
        <p className="current-pick-number">Play #{pick.id} • Open</p>
        <div className="current-pick-body">
          <div>
            <h3>{pick.selection}</h3>
            <p className="current-pick-line"><span>{pick.odds > 0 ? '+' : ''}{pick.odds}</span><span>Risk: {pick.units}u</span><span>To win: {Number(toWin.toFixed(2))}u</span></p>
          </div>
          {image && <figure className="current-pick-art">
            <img src={`data:image/png;base64,${image.badge_base64}`} alt={image.badge_label} />
            <figcaption>{image.badge_label}</figcaption>
          </figure>}
        </div>
      </div>
      {pick.approval_yes !== null && <p className="current-pick-line">
        {pick.approval_policy === 'slip-v1'
          ? `${pick.approval_yes} supported | ${pick.approval_no} opposed | ${pick.approval_pass} passed | ${
            (pick.eligible_cappers ?? 0) - pick.approval_yes - (pick.approval_no ?? 0) - (pick.approval_pass ?? 0)
          } did not respond | Official stake: ${pick.units}u${
            pick.approval_yes === pick.eligible_cappers ? ' | Unanimous team approval'
              : pick.approval_no === 0 && pick.approval_pass === 0 ? ' | Unanimous among respondents' : ''
          }`
          : pick.approval_policy === 'slip-v3'
            ? `${pick.eligible_cappers === 1 ? 'One capper approved' : 'No peer approval required'} | Author-selected stake: ${pick.units}u`
            : `Team approval: ${pick.approval_yes} of ${pick.eligible_cappers} cappers | Official stake: ${pick.units}u`}
      </p>}
      <p className="current-pick-time">Published <time dateTime={pick.created_at}>{new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/New_York' }).format(new Date(pick.created_at))}</time> ET</p>
      {pick.analysis.trim() && <details className="current-pick-insight">
        <summary>Capper insight</summary>
        <p className="current-pick-analysis">{pick.analysis}</p>
      </details>}
      {actions?.(pick)}
      {pick.capper === 'Official Playmaker Picks'
        ? <Link to="/results">Official team settled record</Link>
        : <Link to={`/cappers/${capperSlug(pick.capper)}`}>Capper page & settled record</Link>}
    </article>
  })}</div>
}

function SportGroup({ sport, picks, startOpen, actions }: {
  sport: string; picks: CurrentPick[]; startOpen: boolean; actions: (pick: CurrentPick) => ReactNode
}) {
  const [open, setOpen] = useState(startOpen)
  const [visibleCount, setVisibleCount] = useState(50)
  return <details className="current-picks-sport" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>{sport} <span>({picks.length})</span></summary>
    {open && <>
      <PickGrid picks={picks.slice(0, visibleCount)} actions={actions} />
      {picks.length > visibleCount && <button className="account-secondary-button" onClick={() => setVisibleCount((count) => count + 50)}>Show more picks</button>}
    </>}
  </details>
}

export function OpenOfficialPlays() {
  const { access, error: accessError } = useMemberAccess()
  const member = access?.state === 'active'
  const visitor = !member && (access !== null || accessError !== '')
  const [loaded, setLoaded] = useState<{ access: typeof access; picks: CurrentPick[] | null } | null>(null)
  const [count, setCount] = useState<number | null>(null)

  useEffect(() => {
    if (access?.state !== 'active') return
    let cancelled = false
    void (async () => {
      try {
        const { data, error } = await supabase.rpc('member_current_picks', { p_capper: 'Official Playmaker Picks' })
        if (error) throw error
        const picks = parsePicks(data)
        if (!cancelled) setLoaded({ access, picks })
      } catch {
        if (!cancelled) setLoaded({ access, picks: null })
      }
    })()
    return () => { cancelled = true }
  }, [access])

  useEffect(() => {
    if (!visitor) return
    let cancelled = false
    void supabase.rpc('public_open_official_play_count').then(({ data, error }) => {
      if (!cancelled) setCount(!error && typeof data === 'number' ? data : null)
    })
    return () => { cancelled = true }
  }, [visitor])

  const ready = member && loaded?.access === access
  // Visitors see nothing until the count is known, and never any selection.
  if (!ready && !(visitor && count !== null)) return null
  const picks = ready ? loaded.picks : null
  return <section className="current-picks open-official" aria-label="Open official plays">
    <header className="section-heading">
      <div><p className="eyebrow">On the board now</p><h2>Open official plays.</h2></div>
    </header>
    {ready
      ? picks === null ? <p className="account-message" role="alert">Open official plays could not be loaded. <Link to="/picks">Check expert picks</Link>.</p>
        : picks.length === 0 ? <p className="account-state">No official plays are open right now.</p>
        : <PickGrid picks={picks} />
      : <div className="open-official-teaser">
        <p>{count === 0 ? 'No official plays are open right now.' : `${count} official ${count === 1 ? 'play is' : 'plays are'} open. Selections are for HIGHROLLER members.`}</p>
        <Link className="button membership-promo-link" to="/membership">Join HIGHROLLER <ArrowRight size={17} /></Link>
        <Link to="/account">Already a member? Sign in</Link>
      </div>}
  </section>
}

export default function CurrentPicksFeed({ capper }: { capper?: string }) {
  const filterId = useId()
  const { access, refresh } = useMemberAccess()
  const [loaded, setLoaded] = useState<{ access: typeof access; capper?: string; picks: CurrentPick[] } | null>(null)
  const [error, setError] = useState('')
  const [sport, setSport] = useState('All')
  const [author, setAuthor] = useState('All')
  const [owner, setOwner] = useState<{ access: typeof access; name: string | null; all: boolean; error: string } | null>(null)

  useEffect(() => {
    if (access?.state !== 'active') return
    let cancelled = false
    void (async () => {
      try {
        const [{ data, error: ownerError }, adminResult] = await Promise.all([
          supabase.rpc('owned_capper_page'), supabase.rpc('website_can_edit_all_cappers'),
        ])
        if (ownerError) throw ownerError
        if (adminResult.error) throw adminResult.error
        if (data !== null && typeof data !== 'string') throw new Error('Unexpected page ownership response.')
        if (!cancelled) setOwner({ access, name: data, all: adminResult.data === true, error: '' })
      } catch (failure) {
        const detail = failure && typeof failure === 'object' && 'message' in failure && typeof failure.message === 'string'
          ? ` ${failure.message}` : ''
        if (!cancelled) setOwner({ access, name: null, all: false, error: `Insight editing could not be checked.${detail}` })
      }
    })()
    return () => { cancelled = true }
  }, [access])

  useEffect(() => {
    if (access?.state !== 'active') return
    let cancelled = false
    void (async () => {
      try {
        const picks: CurrentPick[] = []
        for (let offset = 0; ; offset += 1000) {
          const { data, error: queryError } = await supabase.rpc('member_current_picks', { p_capper: capper ?? null })
            .range(offset, offset + 999)
          if (queryError) throw queryError
          const page = parsePicks(data)
          picks.push(...page)
          if (cancelled) return
          if (page.length < 1000) break
        }
        if (!cancelled) {
          setLoaded({ access, capper, picks })
          setError('')
        }
      } catch {
        if (!cancelled) {
          setLoaded({ access, capper, picks: [] })
          setError('Current picks could not be loaded. Access may have changed. Retry the access check.')
        }
      }
    })()
    return () => { cancelled = true }
  }, [access, capper])

  const ready = loaded?.access === access && loaded?.capper === capper
  const picks = ready ? loaded.picks : []
  const sports = ['All', ...new Set(picks.map((pick) => pick.sport).sort())]
  const authors = ['All', ...new Set(picks.map((pick) => pick.capper).sort())]
  const filtered = picks.filter((pick) => (sport === 'All' || pick.sport === sport) && (author === 'All' || pick.capper === author))
  const displayName = capper && capperDisplayName(capper)
  return <section className={`current-picks${capper ? ' current-picks-embedded' : ''}`} aria-label={capper ? `${displayName} current picks` : 'Current picks'}>
    <header className="section-heading">
      <div><p className="eyebrow">HIGHROLLER board</p>{capper ? <h2>Current picks.</h2> : <h1>Expert picks.</h1>}</div>
      <p>{capper
        ? `See ${displayName}'s latest picks, including odds, units risked, and post times. Insights are shown when available.`
        : 'Browse team and capper picks with odds, units risked, and post times. Insights are shown when available.'}</p>
    </header>
    <MemberAccessNotice />
    {access?.state === 'active' && <>
      {owner?.access === access && owner.error && <p role="alert">{owner.error}</p>}
      <div className="current-picks-toolbar">
        <div className="current-picks-filter"><label htmlFor={`${filterId}-sport`}>Sport</label><select id={`${filterId}-sport`} value={sport} onChange={(event) => { setSport(event.target.value) }}>
          {[...new Set([...sports, sport])].map((name) => <option key={name}>{name}</option>)}
        </select></div>
        {!capper && <div className="current-picks-filter"><label htmlFor={`${filterId}-capper`}>Capper</label><select id={`${filterId}-capper`} value={author} onChange={(event) => { setAuthor(event.target.value) }}>
          {[...new Set([...authors, author])].map((name) => <option key={name} value={name}>{capperDisplayName(name)}</option>)}
        </select></div>}
        <button className="account-secondary-button" type="button" onClick={refresh}>Refresh picks & access</button>
        <span role="status">{ready && !error ? `${filtered.length} open plays` : 'Checking current picks...'}</span>
      </div>
      {ready && error ? <p className="account-message" role="alert">{error}</p>
        : !ready ? <p className="account-state">Loading current picks...</p>
        : filtered.length === 0 ? <p className="account-state">No published open picks{sport !== 'All' || author !== 'All' ? ' match these filters' : capper ? ` from ${displayName}` : ''}. <Link to="/results">Browse settled results</Link>.</p>
        : <div className="current-picks-groups">{sports.filter((name) => filtered.some((pick) => pick.sport === name)).map((name, _, shown) =>
          <SportGroup key={name} sport={name} picks={filtered.filter((pick) => pick.sport === name)}
            startOpen={!capper || shown.length === 1}
            actions={(pick) => (pick.approval_policy === 'slip-v1' ? pick.can_edit_insight
              : owner?.access === access && (owner.all || owner.name === pick.capper)) && <PickInsightEditor
              key={pick.id} playId={pick.id} insight={pick.analysis}
              onSaved={(value) => setLoaded((current) => current && current.access === access
                ? { ...current, picks: current.picks.map((item) => item.id === pick.id ? { ...item, analysis: value } : item) }
                : current)}
            />} />)}</div>}
    </>}
    {!capper && <PastPicksFeed />}
  </section>
}
