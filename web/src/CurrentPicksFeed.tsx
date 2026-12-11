import { useEffect, useId, useState } from 'react'
import { Link } from 'react-router-dom'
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

export default function CurrentPicksFeed({ capper }: { capper?: string }) {
  const filterId = useId()
  const { access, refresh } = useMemberAccess()
  const [loaded, setLoaded] = useState<{ access: typeof access; capper?: string; picks: CurrentPick[] } | null>(null)
  const [error, setError] = useState('')
  const [sport, setSport] = useState('All')
  const [author, setAuthor] = useState('All')
  const [visibleCount, setVisibleCount] = useState(50)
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
        <div className="current-picks-filter"><label htmlFor={`${filterId}-sport`}>Sport</label><select id={`${filterId}-sport`} value={sport} onChange={(event) => { setSport(event.target.value); setVisibleCount(50) }}>
          {[...new Set([...sports, sport])].map((name) => <option key={name}>{name}</option>)}
        </select></div>
        {!capper && <div className="current-picks-filter"><label htmlFor={`${filterId}-capper`}>Capper</label><select id={`${filterId}-capper`} value={author} onChange={(event) => { setAuthor(event.target.value); setVisibleCount(50) }}>
          {[...new Set([...authors, author])].map((name) => <option key={name} value={name}>{capperDisplayName(name)}</option>)}
        </select></div>}
        <button className="account-secondary-button" type="button" onClick={refresh}>Refresh picks & access</button>
        <span role="status">{ready && !error ? `${filtered.length} open plays` : 'Checking current picks...'}</span>
      </div>
      {ready && error ? <p className="account-message" role="alert">{error}</p>
        : !ready ? <p className="account-state">Loading current picks...</p>
        : filtered.length === 0 ? <p className="account-state">No published open picks{sport !== 'All' || author !== 'All' ? ' match these filters' : capper ? ` from ${displayName}` : ''}. <Link to="/results">Browse settled results</Link>.</p>
        : <div className="current-picks-grid">{filtered.slice(0, visibleCount).map((pick) => <article className="current-pick-card" key={pick.id}>
          <header>{pick.capper === 'Official Playmaker Picks'
            ? <span>{pick.capper}</span>
            : <Link to={`/cappers/${capperSlug(pick.capper)}`}><CapperName name={pick.capper} /></Link>}<span>{pick.sport} · Open</span></header>
          <h3>{pick.selection}</h3>
          <p className="current-pick-line">{pick.odds > 0 ? '+' : ''}{pick.odds} <span>Risk: {pick.units}u</span></p>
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
          {(pick.approval_policy === 'slip-v1' ? pick.can_edit_insight
            : owner?.access === access && (owner.all || owner.name === pick.capper)) && <PickInsightEditor
            key={pick.id} playId={pick.id} insight={pick.analysis}
            onSaved={(value) => setLoaded((current) => current && current.access === access
              ? { ...current, picks: current.picks.map((item) => item.id === pick.id ? { ...item, analysis: value } : item) }
              : current)}
          />}
          {pick.capper === 'Official Playmaker Picks'
            ? <Link to="/results">Official team settled record</Link>
            : <Link to={`/cappers/${capperSlug(pick.capper)}`}>Capper page & settled record</Link>}
        </article>)}</div>}
      {ready && !error && filtered.length > visibleCount && <button className="account-secondary-button" onClick={() => setVisibleCount((count) => count + 50)}>Show more picks</button>}
    </>}
    {!capper && <PastPicksFeed />}
  </section>
}
