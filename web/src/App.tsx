import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import {
  ArrowRight, Menu,
  MessageCircle, X,
} from 'lucide-react'
import { BrowserRouter, Link, useLocation } from 'react-router-dom'
import { getCapperAvatarUrl } from './capperAvatars'
import { capperDisplayName, capperSlug } from './capperIdentity'
import CapperName from './CapperName'
import { headingFonts, type CapperTheme, type CapperSection } from './capperAppearance'
import { MemberAccessProvider, OperatorResearchAccess } from './MemberAccess'
import { supabase } from './supabaseClient'
import { getSportResultNames, sportsCatalog } from './sportsCatalog'
import SportsDropdown from './SportsDropdown'
import type { PolicyKind } from './PolicyPage'
import './App.css'

type ResultStatus = 'win' | 'loss' | 'void' | 'partial'
type Result = {
  created_at: string
  settled_at: string
  sport: string
  capper: string
  selection: string
  odds: number
  units: number
  status: ResultStatus
  net_units: number
  analysis?: string
  avatar_url?: string | null
  tracking_scope: 'official' | 'capper'
  capper_record: boolean
  record_type?: 'authored' | 'tailed'
}
type LoadState = 'loading' | 'ready' | 'error' | 'configuration'
type CapperSummary = { name: string; slug: string; avatar_url?: string | null; plays: number; wins: number; losses: number; net_units: number }
type CapperRecordBreakdown = { plays: number; wins: number; losses: number; net_units: number }
type PublicResultsQuery = { capper?: string; sport?: string; sports?: string[]; officialOnly?: boolean; pastYear?: number }

const resultsPageSize = 1000
const firstRecordYear = 2026
const maxCapperUnits = 3
const localBrandLogoUrl = '/playmaker-mark-transparent.webp'
const brandLogoUrl = import.meta.env.VITE_BRAND_LOGO_URL || 'https://lhsevzucmmzetpshpffv.supabase.co/storage/v1/object/public/website-assets/brand/playmaker-mark-transparent-512.webp'
const localHeroArtUrl = '/playmaker-arch-transparent.webp'
const heroArtUrl = 'https://lhsevzucmmzetpshpffv.supabase.co/storage/v1/object/public/website-assets/brand/playmaker-arch-transparent-1024.webp'
const CapperAnalyticsCharts = lazy(() => import('./CapperAnalyticsCharts'))
const AllResultsPage = lazy(() => import('./AllResultsPage'))
const NflPage = lazy(() => import('./NflPage'))
const NflMatchupLab = lazy(() => import('./NflMatchupLab'))
const DataModelsPage = lazy(() => import('./DataModelsPage'))
const ResearchWorkspace = lazy(() => import('./ResearchWorkspacePage'))
const MemberStatsPage = lazy(() => import('./MemberStatsPage'))
const CapperApiPage = lazy(() => import('./CapperApiPage'))
const CapperToolsPage = lazy(() => import('./CapperToolsPage'))
const UserGuidePage = lazy(() => import('./UserGuidePage'))
const SportsHomePreview = lazy(() => import('./SportsHomePreview'))
const MemberAccountPage = lazy(() => import('./MemberAccountPage'))
const MemberPublicPage = lazy(() => import('./MemberPublicPage'))
const MemberHomeFeed = lazy(() => import('./MemberHomeFeed'))
const MembershipPage = lazy(() => import('./MembershipPage'))
const PolicyPage = lazy(() => import('./PolicyPage'))
const MerchandisePage = lazy(() => import('./MerchandisePage'))
const SportPage = lazy(() => import('./SportPage'))
const CurrentPicksFeed = lazy(() => import('./CurrentPicksFeed'))
const OpenOfficialPlays = lazy(() => import('./CurrentPicksFeed').then((module) => ({ default: module.OpenOfficialPlays })))
const CapperPageProfile = lazy(() => import('./CapperPageProfile'))

type CapperDirectoryEntry = { name: string; avatar_url: string | null }

async function fetchCapperDirectory(): Promise<CapperDirectoryEntry[]> {
  const entries: CapperDirectoryEntry[] = []
  for (let offset = 0; ; offset += resultsPageSize) {
    const { data, error } = await supabase.rpc('public_capper_directory').range(offset, offset + resultsPageSize - 1)
    if (error) throw error
    if (!Array.isArray(data)) throw new Error('Unexpected capper directory response.')
    for (const row of data) {
      if (!row || typeof row.name !== 'string' || (row.avatar_url !== null && typeof row.avatar_url !== 'string')) {
        throw new Error('Unexpected capper directory entry.')
      }
      entries.push({ name: row.name, avatar_url: row.avatar_url })
    }
    if (data.length < resultsPageSize) return entries
  }
}

async function fetchPublicResults(options: PublicResultsQuery = {}): Promise<Result[]> {
  if (!supabase) throw new Error('Public Supabase configuration is missing.')

  const fetchAll = async (rpc: 'public_settled_results' | 'current_capper_record_results' | 'capper_record_results', sport?: string) => {
    const results: Result[] = []
    for (let offset = 0; ; offset += resultsPageSize) {
      let request = rpc === 'capper_record_results' ? supabase.rpc(rpc, { p_year: options.pastYear }) : supabase.rpc(rpc)
      if (options.capper) request = request.eq('capper', options.capper)
      if (rpc === 'public_settled_results') request = request.eq('tracking_scope', 'official').eq('capper_record', false)
      if (sport ?? options.sport) request = request.eq('sport', sport ?? options.sport)
      const { data, error } = await request.range(offset, offset + resultsPageSize - 1)
      if (error) throw error
      if (!Array.isArray(data)) throw new Error('Unexpected results response.')
      results.push(...data as unknown as Result[])
      if (data.length < resultsPageSize) return results
    }
  }
  const [team, individual] = await Promise.all([
    options.capper ? [] : options.sports?.length
      ? Promise.all(options.sports.map((sport) => fetchAll('public_settled_results', sport))).then(rows => rows.flat())
      : fetchAll('public_settled_results'),
    options.officialOnly ? [] : fetchAll(options.pastYear ? 'capper_record_results' : 'current_capper_record_results'),
  ])
  return [...team, ...individual].sort((first, second) =>
    Date.parse(second.settled_at) - Date.parse(first.settled_at))
}

function summarizeCappers(results: Result[], directory: CapperDirectoryEntry[]): CapperSummary[] {
  const summaries = new Map<string, CapperSummary>()
  for (const entry of directory) {
    summaries.set(entry.name, { name: entry.name, slug: capperSlug(entry.name),
      avatar_url: entry.avatar_url ?? getCapperAvatarUrl(entry.name), plays: 0, wins: 0, losses: 0, net_units: 0 })
  }
  for (const result of results) {
    if (!result.capper_record || result.record_type === 'tailed') continue
    const summary = summaries.get(result.capper)
    if (!summary) continue
    summary.plays += 1
    summary.net_units += capperNetUnits(result)
    summary.avatar_url ??= result.avatar_url ?? getCapperAvatarUrl(result.capper)
    if (result.status === 'win') summary.wins += 1
    if (result.status === 'loss') summary.losses += 1
    summaries.set(result.capper, summary)
  }
  return [...summaries.values()].sort((first, second) => second.net_units - first.net_units)
}

function capperBackgroundStyle(theme: CapperTheme): CSSProperties {
  const color = theme.background_color
  const channels = [1, 3, 5].map((start) => {
    const value = parseInt(color.slice(start, start + 2), 16) / 255
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
  })
  const luminance = channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722
  const light = luminance > 0.179
  const ink = theme.appearance.text_color ?? (light ? '#111111' : '#ffffff')
  return { backgroundColor: color, color: ink,
    '--ink': ink, '--muted': ink,
    '--capper-name': theme.appearance.name_color ?? ink,
    '--capper-link': theme.appearance.link_color ?? ink,
    '--display': headingFonts[theme.appearance.heading_font],
    '--capper-accent': theme.accent_color,
    '--line': light ? 'rgba(0,0,0,0.25)' : 'rgba(255,255,255,0.25)' } as CSSProperties
}

function CapperSections({ order, sections }: { order: CapperSection[]; sections: Record<CapperSection, ReactNode> }) {
  return <div className="capper-sections">{order.map((section) => <div key={section} data-capper-section={section}>{sections[section]}</div>)}</div>
}

function CapperBanner({ url, name }: { url: string; name: string }) {
  const [failed, setFailed] = useState(false)
  return failed ? <p role="status">The banner image is unavailable.</p>
    : <img className="capper-banner" src={url} alt={`${name} banner`} onError={() => setFailed(true)} />
}

function generatedAvatarUrl(name: string): string {
  return `https://api.dicebear.com/9.x/initials/svg?seed=${encodeURIComponent(name)}&backgroundColor=0b6843,d94f45,6746bf`
}

function CapperAvatar({ name, avatarUrl, large = false }: { name: string; avatarUrl?: string | null; large?: boolean }) {
  const [failed, setFailed] = useState(false)
  const initials = name.split(/\s+/).slice(0, 2).map((part) => part[0]).join('').toUpperCase()
  if (failed) return <span className={`capper-avatar-fallback${large ? ' is-large' : ''}`} aria-label={`${name} avatar`}>{initials}</span>
  return <img className={`capper-avatar-image${large ? ' is-large' : ''}`} src={avatarUrl || generatedAvatarUrl(name)} alt={`${name} avatar`} onError={() => setFailed(true)} />
}

function RecordYearPicker({ year, currentYear, onChange }: { year: number; currentYear: number; onChange: (year: number) => void }) {
  if (currentYear <= firstRecordYear) return null
  const years = Array.from({ length: currentYear - firstRecordYear + 1 }, (_, index) => currentYear - index)
  return <div className="results-toolbar">
    <div className="filter-group" role="group" aria-label="Record year">
      {years.map((item) => <button className={year === item ? 'active' : ''} type="button" aria-pressed={year === item} key={item} onClick={() => onChange(item)}>{item}</button>)}
    </div>
    <span>Record year</span>
  </div>
}

function CapperDirectory({ cappers, directoryState, loadState, onRetry, standalone = false, yearPicker }: {
  cappers: CapperSummary[]; directoryState: LoadState; loadState: LoadState; onRetry: () => void; standalone?: boolean; yearPicker?: ReactNode
}) {
  return <section className={`cappers-section${standalone ? ' cappers-page' : ''}`} id="cappers">
    <div className="section-heading compact">
      <div><p className="eyebrow">The room</p>{standalone ? <h1>Our cappers.</h1> : <h2>Know who made the call.</h2>}</div>
      <p>Compare each calendar year's settled records, then visit a capper profile for current picks, performance trends, and results. Records reset January 1 (Eastern).</p>
    </div>
    {yearPicker}
    <div className="capper-grid">
      {cappers.map((capper, index) => (
        <article className="capper-card" key={capper.name}>
          <CapperAvatar key={capper.avatar_url} name={capperDisplayName(capper.name)} avatarUrl={capper.avatar_url} /><span className="capper-index">0{index + 1}</span>
          <h3 aria-label={capperDisplayName(capper.name)}><CapperName name={capper.name} heading /></h3>
          {loadState === 'ready' && <>
            <strong>{capper.plays} settled plays · {capper.wins}-{capper.losses}</strong>
            <p>Net units: <span className={capper.net_units > 0 ? 'net-positive' : capper.net_units < 0 ? 'net-negative' : ''}>{formatNetUnits(capper.net_units)}</span></p>
            <span className="capper-record-label">Calculated from posted stake and odds; plays over 3u excluded</span>
          </>}
          <Link to={`/cappers/${capper.slug}`}>Open capper homepage <ArrowRight size={16} /></Link>
        </article>
      ))}
    </div>
    {directoryState === 'loading' && <p className="results-empty" role="status">Loading capper directory...</p>}
    {directoryState === 'ready' && cappers.length === 0 && <p className="results-empty">No current OPERATOR cappers are listed yet.</p>}
    {directoryState === 'error' && <p className="data-notice" role="alert">The capper directory could not be loaded. <button className="results-retry" type="button" onClick={onRetry}>Retry</button></p>}
    {directoryState === 'ready' && cappers.length > 0 && loadState === 'loading' && <p className="results-empty" role="status">Loading capper performance records...</p>}
    {directoryState === 'ready' && cappers.length > 0 && loadState === 'error' && <p className="data-notice" role="alert">Capper performance records could not be loaded. <button className="results-retry" type="button" onClick={onRetry}>Retry</button></p>}
  </section>
}

function BrandLogo({ className }: { className: string }) {
  const [source, setSource] = useState(brandLogoUrl)
  return <img
    className={className}
    src={source}
    alt="Playmaker Picks"
    onError={() => { if (source !== localBrandLogoUrl) setSource(localBrandLogoUrl) }}
  />
}

function HeroArtwork() {
  const [source, setSource] = useState(heroArtUrl)
  return <img
    className="hero-logo-art"
    src={source}
    alt="Arched Playmaker Picks logo"
    fetchPriority="high"
    onError={() => { if (source !== localHeroArtUrl) setSource(localHeroArtUrl) }}
  />
}

function buildCapperAnalytics(results: Result[]) {
  const chronological = [...results].sort((first, second) => Date.parse(first.settled_at) - Date.parse(second.settled_at))
  const daily = new Map<string, { date: string; daily_net_units: number }>()
  const bySport = new Map<string, { sport: string; plays: number; wins: number; losses: number; net_units: number }>()

  for (const result of chronological) {
    const date = formatDate(result.settled_at)
    const day = daily.get(date) ?? { date, daily_net_units: 0 }
    day.daily_net_units += Number(result.net_units)
    daily.set(date, day)

    const sport = bySport.get(result.sport) ?? { sport: result.sport, plays: 0, wins: 0, losses: 0, net_units: 0 }
    sport.plays += 1
    sport.net_units += Number(result.net_units)
    if (result.status === 'win') sport.wins += 1
    if (result.status === 'loss') sport.losses += 1
    bySport.set(result.sport, sport)
  }

  let cumulative = 0
  const trend = [...daily.values()].map((day) => {
    cumulative += day.daily_net_units
    return { date: day.date, cumulative_net_units: Math.round(cumulative * 100) / 100 }
  })
  return { trend, bySport: [...bySport.values()].sort((first, second) => second.net_units - first.net_units) }
}

function capperNetUnits(result: Result): number {
  return Number(result.net_units)
}

function summarizeCapperRecord(results: Result[]): CapperRecordBreakdown {
  return results.reduce<CapperRecordBreakdown>((record, result) => ({
    plays: record.plays + 1,
    wins: record.wins + Number(result.status === 'win'),
    losses: record.losses + Number(result.status === 'loss'),
    net_units: record.net_units + capperNetUnits(result),
  }), { plays: 0, wins: 0, losses: 0, net_units: 0 })
}

function formatDate(value: string): string {
  return new Intl.DateTimeFormat('en-US', {
    month: 'short', day: 'numeric', year: 'numeric', timeZone: 'America/New_York',
  }).format(new Date(value))
}

function easternRecordYear(): number {
  return Number(new Intl.DateTimeFormat('en-US', { year: 'numeric', timeZone: 'America/New_York' }).format(Date.now()))
}

function formatUnits(value: number): string {
  return `${new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 }).format(Number(value))}u`
}

function formatNetUnits(value: number): string {
  const amount = Number(value)
  const sign = amount > 0 ? '+' : amount < 0 ? '-' : ''
  return `${sign}${new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 }).format(Math.abs(amount))}u`
}

function isPublicCapperResult(result: Result): boolean {
  const units = Number(result.units)
  return result.tracking_scope !== 'capper' || Number.isFinite(units) && units > 0 && units <= maxCapperUnits
}

function App() {
  return <BrowserRouter><MemberAccessProvider><Website /></MemberAccessProvider></BrowserRouter>
}

function Website() {
  const [capperBackground, setCapperBackground] = useState<{ name: string; theme: CapperTheme } | null>(null)
  const updateCapperBackground = useCallback((name: string, theme: CapperTheme) => setCapperBackground({ name, theme }), [])
  const location = useLocation()
  const routePath = location.pathname.replace(/\/+$/, '') || '/'
  const policyKind: PolicyKind | null = routePath === '/terms' ? 'terms' : routePath === '/privacy' ? 'privacy' : routePath === '/refunds' ? 'refunds' : null
  const sportRouteSlug = routePath.startsWith('/sports/') ? routePath.slice('/sports/'.length) : null
  const profileSlug = routePath.startsWith('/cappers/') ? capperDisplayName(decodeURIComponent(routePath.slice('/cappers/'.length))) : null
  const sportRoute = sportsCatalog.find((item) => item.slug === sportRouteSlug)
  const sportRouteName = sportRoute?.name
  const sportRouteResultNames = useMemo(
    () => sportRoute ? getSportResultNames(sportRoute) : [],
    [sportRoute],
  )
  const [menuOpen, setMenuOpen] = useState(false)
  const [sport, setSport] = useState('All')
  const [resultsPage, setResultsPage] = useState(0)
  const [results, setResults] = useState<Result[]>([])
  const [loadState, setLoadState] = useState<LoadState>('loading')
  const [directoryRetryCount, setDirectoryRetryCount] = useState(0)
  const [resultsRetryCount, setResultsRetryCount] = useState(0)
  const [directory, setDirectory] = useState<CapperDirectoryEntry[]>([])
  const [directoryState, setDirectoryState] = useState<LoadState>('loading')
  const needsDirectory = routePath === '/' || routePath === '/cappers' || routePath.startsWith('/cappers/')
  const needsPublicResults = needsDirectory || routePath === '/results' || Boolean(sportRouteSlug)
  const profileCapperName = profileSlug
    ? directory.find((entry) => capperSlug(entry.name) === profileSlug)?.name
    : undefined
  const publicResultsMode = !needsPublicResults
    ? null
    : profileSlug && directoryState === 'loading'
      ? null
      : profileCapperName
        ? `capper:${profileCapperName}`
        : routePath === '/results'
          ? 'official'
          : sportRouteSlug
            ? `sport:${sportRouteSlug}`
            : 'all'
  const directoryLoaded = useRef(false)
  const publicResultsCache = useRef(new Map<string, Result[]>())
  const [recordYear, setRecordYear] = useState(easternRecordYear)
  useEffect(() => {
    let timer: number
    const refreshYear = () => {
      window.clearTimeout(timer)
      const year = easternRecordYear()
      setRecordYear(year)
      // January 1 midnight in New York is 05:00 UTC. Long browser timeouts overflow at ~25 days.
      timer = window.setTimeout(refreshYear, Math.min(Date.UTC(year + 1, 0, 1, 5) - Date.now(), 2_147_483_647))
    }
    refreshYear()
    window.addEventListener('focus', refreshYear)
    return () => { window.clearTimeout(timer); window.removeEventListener('focus', refreshYear) }
  }, [])
  const retryResults = () => {
    publicResultsCache.current.clear()
    setResultsRetryCount((count) => count + 1)
  }
  const retryPublicData = () => {
    directoryLoaded.current = false
    setDirectoryRetryCount((count) => count + 1)
    retryResults()
  }
  useEffect(() => {
    if (!needsDirectory || directoryLoaded.current) return
    let cancelled = false
    fetchCapperDirectory().then((entries) => {
      if (!cancelled) {
        directoryLoaded.current = true
        setDirectory(entries)
        setDirectoryState('ready')
      }
    }).catch(() => {
      if (!cancelled) setDirectoryState('error')
    })
    return () => { cancelled = true }
  }, [needsDirectory, directoryRetryCount])
  const [chosenYear, setChosenYear] = useState<number | null>(null)
  // Only the capper pages offer past years; everywhere else shows the current one.
  const viewYear = (routePath === '/cappers' || profileSlug ? chosenYear : null) ?? recordYear
  useEffect(() => {
    if (!publicResultsMode) return
    const key = `${viewYear}:${publicResultsMode}`
    const cached = publicResultsCache.current.get(key)
    if (cached) {
      setResults(cached)
      setLoadState('ready')
      return
    }
    const fullHistory = publicResultsCache.current.get(`${viewYear}:all`)
    if (fullHistory) {
      const projected = publicResultsMode === 'official'
        ? fullHistory.filter((result) => result.tracking_scope === 'official' && !result.capper_record)
        : publicResultsMode.startsWith('sport:')
          ? fullHistory.filter((result) =>
              result.tracking_scope === 'official' && !result.capper_record
              && sportRouteResultNames.some((name) => name.toLowerCase() === result.sport.toLowerCase()))
          : fullHistory.filter((result) => result.capper === profileCapperName)
      publicResultsCache.current.set(key, projected)
      setResults(projected)
      setLoadState('ready')
      return
    }
    let cancelled = false
    setResults([])
    setLoadState('loading')
    const options: PublicResultsQuery = publicResultsMode.startsWith('capper:')
      ? { capper: profileCapperName }
      : publicResultsMode === 'official'
        ? { officialOnly: true }
        : publicResultsMode.startsWith('sport:')
        ? { officialOnly: true, sports: sportRouteResultNames }
          : {}
    if (viewYear !== recordYear) options.pastYear = viewYear
    fetchPublicResults(options)
      .then((loadedResults) => {
        if (!cancelled) {
          publicResultsCache.current.set(key, loadedResults)
          setResults(loadedResults)
          setLoadState('ready')
        }
      })
      .catch(() => {
        if (!cancelled) setLoadState('error')
      })

    return () => { cancelled = true }
  }, [publicResultsMode, recordYear, viewYear, resultsRetryCount, profileCapperName, sportRouteName, sportRouteResultNames])

  useEffect(() => {
    if (location.pathname !== '/') {
      window.scrollTo(0, 0)
      return
    }
    const sectionId = location.hash.slice(1)
    if (sectionId) requestAnimationFrame(() => document.getElementById(sectionId)?.scrollIntoView())
  }, [location.hash, location.pathname])

  const publicResults = results.filter(isPublicCapperResult)
  const sports: string[] = ['All', ...Array.from(new Set(publicResults.map((result) => result.sport)))]
  const officialResults = publicResults.filter((result) => result.tracking_scope === 'official' && !result.capper_record)
  const visibleResults = officialResults.filter((result) => sport === 'All' || result.sport === sport)
  const cappers = summarizeCappers(publicResults, directory)
  const teamWins = officialResults.filter((result) => result.status === 'win').length
  const teamLosses = officialResults.filter((result) => result.status === 'loss').length
  const teamVoids = officialResults.filter((result) => result.status === 'void').length
  const teamRisked = officialResults.reduce((total, result) => total + result.units, 0)
  const teamNetUnits = officialResults.reduce((total, result) => total + result.net_units, 0)
  const teamRoi = teamRisked > 0 ? teamNetUnits / teamRisked * 100 : 0
  const memberHandle = routePath.startsWith('/members/') ? decodeURIComponent(routePath.slice('/members/'.length)) : null
  const selectedCapper = cappers.find((capper) => capper.slug === profileSlug)
  const selectedCapperName = selectedCapper ? capperDisplayName(selectedCapper.name) : ''
  const isDesignPreview = routePath === '/' || routePath === '/results' || Boolean(selectedCapper)
  useEffect(() => {
    document.title = policyKind
      ? `${policyKind === 'terms' ? 'Terms of Service' : policyKind === 'privacy' ? 'Privacy Notice' : 'Refund Policy'} | Playmaker Picks`
      : selectedCapperName
      ? `${selectedCapperName} | Playmaker Picks`
      : routePath === '/cappers'
        ? 'Our Cappers | Playmaker Picks'
      : routePath === '/results'
        ? 'Settled Results | Playmaker Picks'
        : routePath === '/picks'
          ? 'Expert Picks | Playmaker Picks'
        : routePath === '/account'
          ? 'Member Account | Playmaker Picks'
        : routePath === '/merchandise/admin'
          ? 'Merchandise Management | Playmaker Picks'
        : routePath === '/merchandise'
          ? 'Merchandise | Playmaker Picks'
        : routePath === '/stats'
          ? 'Member Stats | Playmaker Picks'
        : routePath === '/tools'
          ? 'Capper Research Tools | Playmaker Picks'
        : routePath === '/integrations'
          ? 'Capper API Integrations | Playmaker Picks'
        : routePath === '/guide'
          ? 'User Guide | Playmaker Picks'
            : routePath === '/membership'
              ? 'Membership | Playmaker Picks'
              : sportRouteSlug
                ? `${sportsCatalog.find((item) => item.slug === sportRouteSlug)?.name || 'Sport'} | Playmaker Picks`
        : 'Playmaker Picks | Sports Analysis With Receipts'
    document.querySelector('meta[name="description"]')?.setAttribute(
      'content',
      selectedCapperName
        ? `${selectedCapperName}'s current picks, settled results, and performance trends.`
        : routePath === '/cappers'
          ? 'Meet the Playmaker cappers, compare their settled records, and visit their profiles for picks and results.'
        : routePath === '/picks'
          ? 'See the latest team and capper picks, with odds, unit sizes, and insights when available.'
        : routePath === '/results'
          ? 'Review settled team and capper picks, including posted odds, units risked, results, and net units.'
        : sportRouteSlug
          ? `Browse ${sportsCatalog.find((item) => item.slug === sportRouteSlug)?.name || 'sport'} schedules, scores, and official settled picks.`
        : 'Verified sports analysis, transparent play tracking, and the Playmaker Picks community.',
    )
  }, [routePath, selectedCapperName, sportRouteSlug, policyKind])
  const capperResults = selectedCapper ? publicResults.filter((result) => result.capper_record && result.capper === selectedCapper.name) : []
  const authoredCapperResults = capperResults.filter((result) => result.record_type !== 'tailed')
  const tailedCapperResults = capperResults.filter((result) => result.record_type === 'tailed')
  const capperAnalytics = buildCapperAnalytics(authoredCapperResults)
  const authoredUnitsRisked = authoredCapperResults.reduce((total, result) => total + result.units, 0)
  const authoredRoi = authoredUnitsRisked > 0
    ? authoredCapperResults.reduce((total, result) => total + capperNetUnits(result), 0) / authoredUnitsRisked * 100
    : 0
  const authoredRecord = summarizeCapperRecord(authoredCapperResults)
  const tailedRecord = summarizeCapperRecord(tailedCapperResults)
  const capperSports = ['All', ...Array.from(new Set(capperResults.map((result) => result.sport)))]
  const visibleCapperResults = sport === 'All' ? capperResults : capperResults.filter((result) => result.sport === sport)
  const closeMenu = () => setMenuOpen(false)
  const retryCapperDirectory = () => {
    setDirectoryState('loading')
    setLoadState('loading')
    retryPublicData()
  }
  const yearPicker = <RecordYearPicker year={viewYear} currentYear={recordYear} onChange={(year) => {
    setChosenYear(year === recordYear ? null : year)
    setSport('All')
  }} />
  const capperDirectory = <CapperDirectory cappers={cappers} directoryState={directoryState} loadState={loadState} onRetry={retryCapperDirectory} standalone={routePath === '/cappers'} yearPicker={routePath === '/cappers' ? yearPicker : null} />
  const sectionHref = (section: string) => routePath === '/' ? `#${section}` : `/#${section}`
  const homepagePageCount = Math.max(1, Math.ceil(officialResults.length / 10))
  const homepagePage = Math.min(resultsPage, homepagePageCount - 1)
  const homepageResults = officialResults.slice(homepagePage * 10, (homepagePage + 1) * 10)

  return (
    <div className={`site-shell${isDesignPreview ? ' design-preview' : ''}`}>
      <header className="site-header">
        <Link className="brand" to="/" aria-label="Playmaker Picks home" onClick={closeMenu}>
          <BrandLogo className="brand-logo" />
        </Link>
        <nav className={menuOpen ? 'main-nav is-open' : 'main-nav'} aria-label="Primary navigation">
          <Link to="/picks" onClick={closeMenu}>Expert Picks</Link>
          <a href="/results" onClick={closeMenu}>Results</a>
          <SportsDropdown onNavigate={closeMenu} />
          <Link to="/merchandise" onClick={closeMenu}>Merchandise</Link>
          <a href="/account" onClick={closeMenu}>Account</a>
          <Link to="/cappers" onClick={closeMenu}>Cappers</Link>
          <Link to="/guide" onClick={closeMenu}>Guide (team only)</Link>
          <Link to="/membership" onClick={closeMenu}>Membership</Link>
          <a href={sectionHref('method')} onClick={closeMenu}>Method</a>
          <a className="nav-community" href="https://discord.gg/mwxRsWUp5W" target="_blank" rel="noreferrer" onClick={closeMenu}>Join Discord <ArrowRight size={16} /></a>
        </nav>
        <button className="menu-button" type="button" onClick={() => setMenuOpen((open) => !open)} aria-expanded={menuOpen} aria-label="Toggle navigation">{menuOpen ? <X /> : <Menu />}</button>
      </header>

      <main id="top">
        {policyKind ? (
          <Suspense fallback={<section className="membership-page"><p className="account-state">Loading policy...</p></section>}>
            <PolicyPage kind={policyKind} />
          </Suspense>
        ) : memberHandle ? (
          <Suspense fallback={<section className="member-public-page"><p className="account-state">Loading public profile…</p></section>}>
            <MemberPublicPage handle={memberHandle} />
          </Suspense>
        ) : routePath === '/account' ? (
          <Suspense fallback={<section className="account-page"><p className="account-state">Loading account…</p></section>}>
            <MemberAccountPage />
          </Suspense>
        ) : routePath === '/membership' ? (
          <Suspense fallback={<section className="membership-page"><p className="account-state">Loading membership options…</p></section>}>
            <MembershipPage />
          </Suspense>
        ) : routePath === '/merchandise' || routePath === '/merchandise/admin' ? (
          <Suspense fallback={<section className="merchandise-page"><p className="account-state">Loading merchandise…</p></section>}>
            <MerchandisePage key={routePath} isAdmin={routePath === '/merchandise/admin'} />
          </Suspense>
        ) : routePath === '/picks' ? (
          <Suspense fallback={<p className="account-state">Loading expert picks...</p>}>
            <CurrentPicksFeed />
          </Suspense>
        ) : routePath === '/nfl/lab' ? (
          <OperatorResearchAccess><Suspense fallback={<p className="account-state">Loading NFL research...</p>}><NflMatchupLab /></Suspense></OperatorResearchAccess>
        ) : routePath === '/models' ? (
          <OperatorResearchAccess><Suspense fallback={<p className="account-state">Loading sports models...</p>}><DataModelsPage /></Suspense></OperatorResearchAccess>
        ) : routePath === '/tools' ? (
          <Suspense fallback={<p className="account-state">Loading your research tools...</p>}><CapperToolsPage /></Suspense>
        ) : routePath === '/integrations' ? (
          <Suspense fallback={<p className="account-state">Loading API integrations...</p>}><CapperApiPage /></Suspense>
        ) : routePath === '/stats' ? (
          <Suspense fallback={<p className="account-state">Loading member stats...</p>}><MemberStatsPage /></Suspense>
        ) : routePath === '/research' ? (
          <OperatorResearchAccess><Suspense fallback={<p className="account-state">Loading capper research...</p>}><ResearchWorkspace /></Suspense></OperatorResearchAccess>
        ) : routePath === '/guide' ? (
          <OperatorResearchAccess><Suspense fallback={<p className="account-state">Loading user guide...</p>}><UserGuidePage /></Suspense></OperatorResearchAccess>
        ) : sportRouteSlug ? (
          <Suspense fallback={<section className="sport-page"><p className="account-state">Loading sport page…</p></section>}>
            <SportPage slug={sportRouteSlug} results={officialResults} loadState={loadState} />
          </Suspense>
        ) : routePath === '/nfl' ? (
          <Suspense fallback={<section className="nfl-page"><p className="nfl-state">Loading NFL data…</p></section>}>
            <NflPage />
          </Suspense>
        ) : routePath === '/results' ? (
          <Suspense fallback={<section className="results-page results-section"><p className="results-empty">Loading the full results ledger…</p></section>}>
            <AllResultsPage
              results={visibleResults}
              totalResults={officialResults.length}
              sports={sports}
              sport={sport}
              loadState={loadState}
              onSportChange={setSport}
              onRetry={() => { setLoadState('loading'); retryResults() }}
            />
          </Suspense>
        ) : routePath === '/cappers' ? (
          capperDirectory
        ) : selectedCapper ? (
          <section className="capper-home" style={capperBackground?.name === selectedCapper.name ? capperBackgroundStyle(capperBackground.theme) : undefined}>
            {capperBackground?.name === selectedCapper.name && capperBackground.theme.appearance.banner_url && <CapperBanner key={capperBackground.theme.appearance.banner_url} url={capperBackground.theme.appearance.banner_url} name={selectedCapperName} />}
            <div className="capper-profile-heading">
              <Link to="/cappers" className="capper-back-link"><ArrowRight size={16} /> All cappers</Link>
              <div className="capper-identity">
                <CapperAvatar key={selectedCapper.avatar_url} name={selectedCapperName} avatarUrl={selectedCapper.avatar_url} large />
                <div><p className="eyebrow">Capper profile</p><h1 aria-label={selectedCapperName}><CapperName name={selectedCapper.name} heading /></h1>                <p>{viewYear} individual record · Based on first settlement, January 1 through December 31 (Eastern).</p></div>
              </div>
            </div>
                            {yearPicker}
            <Suspense fallback={<p className="account-state">Loading capper profile...</p>}>
              <CapperPageProfile key={selectedCapper.name} name={selectedCapper.name} onAppearance={updateCapperBackground} onSaved={retryPublicData} />
            </Suspense>
            <CapperSections order={capperBackground?.name === selectedCapper.name ? capperBackground.theme.appearance.section_order : ['stats', 'picks', 'charts', 'results']} sections={{
            stats: loadState !== 'ready'
              ? <p className="results-empty" role="status">{loadState === 'loading' ? 'Loading the annual record…' : 'Annual record unavailable.'}</p>
              : <><div className="capper-profile-metrics">
              <div><span>Settled plays</span><strong>{selectedCapper.plays}</strong></div>
              <div><span>Record</span><strong>{selectedCapper.wins}-{selectedCapper.losses}</strong></div>
              <div><span>ROI</span><strong className={authoredRoi > 0 ? 'net-positive' : authoredRoi < 0 ? 'net-negative' : ''}>{authoredUnitsRisked ? `${authoredRoi > 0 ? '+' : ''}${authoredRoi.toFixed(1)}%` : '—'}</strong></div>
              <div><span>Net units</span><strong className={selectedCapper.net_units > 0 ? 'net-positive' : selectedCapper.net_units < 0 ? 'net-negative' : ''}>{formatNetUnits(selectedCapper.net_units)}</strong></div>
            </div><div className="capper-record-breakdown" aria-label="Record breakdown">
              <article><span>Authored plays</span><strong>{authoredRecord.wins}-{authoredRecord.losses}</strong><small>{authoredRecord.plays} settled · {formatNetUnits(authoredRecord.net_units)}</small></article>
              <article><span>Tailed separately</span><strong>{tailedRecord.wins}-{tailedRecord.losses}</strong><small>{tailedRecord.plays} settled · {formatNetUnits(tailedRecord.net_units)} · excluded from capper record</small></article>
            </div></>,
            picks: <Suspense fallback={<p className="account-state">Loading current picks...</p>}>
              <CurrentPicksFeed key={selectedCapper.name} capper={selectedCapper.name} />
            </Suspense>,
            charts: <div className="capper-analytics-grid">
              <Suspense fallback={<div className="results-empty">Loading analytics graphs…</div>}>
                <CapperAnalyticsCharts trend={capperAnalytics.trend} bySport={capperAnalytics.bySport} />
              </Suspense>
            </div>,
            results: <section className="capper-profile-results" id="capper-results">
              <div className="profile-section-heading"><p className="eyebrow">Verified history</p><h2>{viewYear} settled plays.</h2><p>Net units are calculated from posted stake and American odds. Personal plays over 3u are excluded from the public capper record. Team plays are labeled as authored or tailed with a thumbs-up vote.</p></div>
              <div className="results-toolbar">
                <div className="filter-group" aria-label="Filter this capper's results by sport">
                  {capperSports.map((item) => <button className={sport === item ? 'active' : ''} type="button" key={item} onClick={() => setSport(item)}>{item}</button>)}
                </div>
                <span>{loadState === 'ready' ? `${capperResults.length} settled plays` : loadState === 'loading' ? 'Loading results' : 'Results unavailable'}</span>
              </div>
              <div className="results-table" role="table" aria-label={`${selectedCapperName} settled results`}>
                <div className="result-row result-head" role="row"><span>Date</span><span>Play</span><span>Record type</span><span>Risk</span><span>Result</span><span>Net</span></div>
                {visibleCapperResults.map((result, index) => (
                  <div className="result-row" role="row" key={`${result.settled_at}-${index}`}>
                    <span className="result-date">{formatDate(result.settled_at)}<small>{result.sport}</small></span>
                    <span className="result-selection">{result.selection}<small>{result.odds > 0 ? '+' : ''}{result.odds}</small>{!!result.analysis?.trim() && <details className="result-insight"><summary>Capper insight</summary><p>{result.analysis}</p></details>}</span>
                    <span>{result.record_type === 'tailed' ? 'Tailed · thumbs-up' : 'Authored'}</span><span>{formatUnits(result.units)}</span>
                    <span><mark className={`status status-${result.status}`}>{result.status}</mark></span>
                    <span className={capperNetUnits(result) > 0 ? 'net-positive' : capperNetUnits(result) < 0 ? 'net-negative' : ''}>{formatNetUnits(capperNetUnits(result))}</span>
                  </div>
                ))}
                {loadState === 'loading' && <div className="results-empty">Loading this capper's record…</div>}
                {loadState === 'error' && <div className="results-empty">The public record could not be loaded. Return to the homepage and retry.</div>}
                {loadState === 'ready' && visibleCapperResults.length === 0 && <div className="results-empty">No settled results{sport !== 'All' ? ` for ${sport}` : ''} yet.</div>}
              </div>
            </section>,
            }} />
          </section>
        ) : profileSlug ? (
          <section className="capper-not-found"><p className="eyebrow">Capper profile</p><h1>{loadState === 'loading' || directoryState === 'loading' ? 'Loading record' : loadState === 'error' || directoryState === 'error' ? 'Record unavailable' : 'Profile not found'}</h1>{directoryState === 'error' && <button className="account-secondary-button" onClick={() => { setDirectoryState('loading'); retryPublicData() }}>Retry capper directory</button>}<Link to="/cappers">Return to all cappers <ArrowRight size={16} /></Link></section>
        ) : routePath !== '/' ? (
          <section className="capper-not-found"><p className="eyebrow">Page not found</p><h1>This page isn't on the board.</h1><Link to="/">Return home <ArrowRight size={16} /></Link></section>
        ) : (
          <>
        <section className="hero-section hero-ledger-hero">
          <div className="hero-ledger-copy reveal">
            <p className="hero-logo-kicker"><span className="live-dot" /> Independent sports analysis · Public record</p>
            <h1>We post.<br />We track.<br /><span>We show.</span></h1>
            <p className="hero-copy">Official plays, posted before game time. Every result stays on the board—wins, losses, and everything in between.</p>
            <div className="hero-actions">
              <a className="button button-primary" href="#results">Explore the record <ArrowRight size={17} /></a>
              <Link className="button button-quiet" to="/cappers">Meet the cappers</Link>
            </div>
          </div>
          <div className="hero-ledger-board reveal reveal-delay">
            <div className="hero-ledger-art"><HeroArtwork /></div>
            <div className="hero-record-card">
              <div className="hero-record-heading"><span>Official team record</span><span className={`record-live${loadState === 'error' || loadState === 'configuration' ? ' is-unavailable' : ''}`}><i />{loadState === 'ready' ? 'Verified' : loadState === 'error' || loadState === 'configuration' ? 'Unavailable' : 'Loading'}</span></div>
              <strong>{loadState === 'ready' ? `${teamWins}-${teamLosses}${teamVoids ? `-${teamVoids}` : ''}` : loadState === 'error' ? 'Unavailable' : 'Loading'}</strong>
              <div className="hero-record-detail">
                <span>Net units <b className={teamNetUnits > 0 ? 'net-positive' : teamNetUnits < 0 ? 'net-negative' : ''}>{loadState === 'ready' ? formatNetUnits(teamNetUnits) : '—'}</b></span>
                <span>ROI <b className={teamRoi > 0 ? 'net-positive' : teamRoi < 0 ? 'net-negative' : ''}>{loadState === 'ready' && teamRisked > 0 ? `${teamRoi > 0 ? '+' : ''}${teamRoi.toFixed(1)}%` : '—'}</b></span>
              </div>
              <div className="hero-record-footer"><span>{loadState === 'ready' ? `${officialResults.length} settled plays` : loadState === 'error' || loadState === 'configuration' ? 'Results could not be loaded' : 'Transparent results tracking'}</span><span>{loadState === 'ready' ? `${formatUnits(teamRisked)} risked` : loadState === 'error' || loadState === 'configuration' ? 'Retry below' : 'No results hidden'}</span></div>
            </div>
          </div>
        </section>

        <Suspense fallback={null}>
          <OpenOfficialPlays />
        </Suspense>
        <Suspense fallback={<section className="personalized-feed"><p className="account-state">Loading your board…</p></section>}>
          <MemberHomeFeed results={publicResults} />
        </Suspense>
        <section className="membership-promo">
          <div><p className="eyebrow">The current board</p><h2>See the latest calls.</h2><p>HIGHROLLER members can browse published open picks by sport and capper. Settled records remain public.</p></div>
          <Link className="button membership-promo-link" to="/picks">Browse expert picks <ArrowRight size={17} /></Link>
        </section>

        <section className="results-section" id="results">
          <div className="section-heading">
            <div><p className="eyebrow">The settled ledger</p><h2>Built for receipts, not promises.</h2></div>
            <p>Review settled official team picks, with the posted odds, units risked, result, and net units. Open plays and private account details are not shown here.</p>
          </div>
          <div className="results-toolbar">
            <span aria-live="polite">{loadState === 'ready' ? officialResults.length > 0 ? `Showing ${homepagePage * 10 + 1}-${homepagePage * 10 + homepageResults.length} of ${officialResults.length} settled plays` : '0 settled plays' : loadState === 'loading' ? 'Loading results' : loadState === 'configuration' ? 'Supabase setup required' : 'Results unavailable'}</span>
            {loadState === 'error' && <button className="results-retry" type="button" onClick={() => { setLoadState('loading'); retryResults() }}>Retry</button>}
          </div>
          {loadState === 'configuration' && <p className="data-notice">Add the public Supabase URL and anon key to <code>web/.env.local</code>, then apply the public-results SQL migration.</p>}
          {loadState === 'error' && <p className="data-notice">Live results could not be loaded. Check the Supabase public-results migration and project settings, then retry.</p>}
          <div className="results-table" role="table" aria-label="Verified settled results">
            <div className="result-row result-head" role="row"><span>Date</span><span>Play</span><span>Capper</span><span>Risk</span><span>Result</span><span>Net</span></div>
            {homepageResults.map((result, index) => (
              <div className="result-row" role="row" key={`${result.settled_at}-${result.capper}-${index}`}>
                <span className="result-date">{formatDate(result.settled_at)}<small>{result.sport}</small></span>
                <span className="result-selection">{result.selection}<small>{result.odds > 0 ? '+' : ''}{result.odds}</small>{!!result.analysis?.trim() && <details className="result-insight"><summary>Capper insight</summary><p>{result.analysis}</p></details>}</span>
                <span>{result.capper === 'Official Playmaker Picks' ? <span className="team-record-owner">Team play</span> : <CapperName name={result.capper} />}</span><span>{formatUnits(result.units)}</span>
                <span><mark className={`status status-${result.status}`}>{result.status}</mark></span>
                <span className={result.net_units > 0 ? 'net-positive' : result.net_units < 0 ? 'net-negative' : ''}>{formatNetUnits(result.net_units)}</span>
              </div>
            ))}
            {loadState === 'ready' && officialResults.length === 0 && <div className="results-empty">No settled results yet.</div>}
            {loadState === 'loading' && <div className="results-empty">Loading the official record…</div>}
          </div>
          {loadState === 'ready' && officialResults.length > 0 && <nav className="results-pagination" aria-label="Settled results pages">
            <button className="account-secondary-button" type="button" disabled={homepagePage === 0} onClick={() => setResultsPage(homepagePage - 1)}>Previous</button>
            <span aria-live="polite">Page {homepagePage + 1} of {homepagePageCount}</span>
            <button className="account-secondary-button" type="button" disabled={homepagePage + 1 === homepagePageCount} onClick={() => setResultsPage(homepagePage + 1)}>Next</button>
          </nav>}
          <div className="results-view-all-wrap"><Link className="button results-view-all" to="/results">View all settled results <ArrowRight size={17} /></Link></div>
          <div className="proof-band">
            <div className="proof-copy">
              <p className="eyebrow">Built around the record</p><h3>One scoreboard.<br />Every angle.</h3>
              <p>Filter by capper, sport, date range, play type, and membership card. The same settled records power Discord recaps and the public site.</p>
              <a href="#method">Read our grading method <ArrowRight size={17} /></a>
            </div>
            <div className="proof-visual"><img src="/growth.png" alt="Playmaker Picks performance graphic" /></div>
          </div>
        </section>

        <Suspense fallback={<section className="nfl-preview"><p className="nfl-state">Loading sports schedules...</p></section>}>
          <SportsHomePreview />
        </Suspense>

        {capperDirectory}

        <section className="membership-promo" id="membership">
          <div><p className="eyebrow">Membership is live</p><h2>One membership. Your seat.</h2><p>Join the free ROOKIE community or try HIGHROLLER free for seven days if eligible. Choose $19.99/month, $49.99 every 3 months, or $199.99 every 12 months. The full selected price bills after the trial and automatically renews at that interval until canceled. Cancel before the trial ends to avoid the first charge.</p></div>
          <Link className="button membership-promo-link" to="/membership">See membership &amp; trial <ArrowRight size={17} /></Link>
        </section>

        <section className="method-section" id="method">
          <div className="method-intro"><p className="eyebrow">How the board works</p><h2>Clarity before confidence.</h2></div>
          <div className="method-steps">
            <article><span>01</span><div><h3>Post</h3><p>Every play records its author, odds, units, and publish time before the event begins.</p></div></article>
            <article><span>02</span><div><h3>Track</h3><p>The original position stays visible while open. Corrections leave an audit trail.</p></div></article>
            <article><span>03</span><div><h3>Settle</h3><p>Wins, losses, voids, and partial results use one published grading method.</p></div></article>
            <article><span>04</span><div><h3>Review</h3><p>Public records roll into capper, sport, weekly, monthly, and all-time views.</p></div></article>
          </div>
        </section>

        <section className="community-section" id="community">
          <div><p className="eyebrow">The clubhouse</p><h2>The card moves fast.<br />The record stays put.</h2></div>
          <div className="community-copy"><p>Discord carries live alerts and conversation. The website keeps the durable analysis, searchable discussion, and complete history.</p>
            <a className="button button-accent" href="https://discord.gg/mwxRsWUp5W" target="_blank" rel="noreferrer"><MessageCircle size={18} /> Join Discord</a>
          </div>
        </section>
          </>
        )}
      </main>

      <footer className="site-footer">
        <div className="footer-brand"><BrandLogo className="footer-logo" /><p><strong>Playmaker Picks</strong><small>Operated by Playmaker Sports Analytics, LLC.</small></p></div>
        <div className="footer-links"><Link to="/#method">Methodology</Link><Link to="/terms">Terms</Link><Link to="/privacy">Privacy</Link><Link to="/refunds">Refunds</Link><a href="mailto:support@playmakersportsanalytics.com">Support</a></div>
        <p className="disclaimer">Sports analysis and opinions for informational and entertainment purposes only. We do not accept or place wagers. No outcome or profit is guaranteed. Must be 21+.</p>
        <p className="copyright">© 2026 Playmaker Sports Analytics, LLC.</p>
      </footer>
    </div>
  )
}

export default App