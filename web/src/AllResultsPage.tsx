import { ArrowRight } from 'lucide-react'
import { Link } from 'react-router-dom'
import CapperName from './CapperName'

type Result = {
  settled_at: string
  sport: string
  capper: string
  selection: string
  odds: number
  units: number
  status: 'win' | 'loss' | 'void' | 'partial'
  net_units: number
  analysis?: string
}

type LoadState = 'loading' | 'ready' | 'error' | 'configuration'

function formatDate(value: string): string {
  return new Intl.DateTimeFormat('en-US', {
    month: 'short', day: 'numeric', year: 'numeric', timeZone: 'America/New_York',
  }).format(new Date(value))
}

function formatUnits(value: number): string {
  return `${new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 }).format(Number(value))}u`
}

function formatNetUnits(value: number): string {
  const amount = Number(value)
  const sign = amount > 0 ? '+' : amount < 0 ? '-' : ''
  return `${sign}${new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 }).format(Math.abs(amount))}u`
}

export default function AllResultsPage({
  results,
  totalResults,
  sports,
  sport,
  loadState,
  onSportChange,
  onRetry,
}: {
  results: Result[]
  totalResults: number
  sports: string[]
  sport: string
  loadState: LoadState
  onSportChange: (sport: string) => void
  onRetry: () => void
}) {
  const wins = results.filter((result) => result.status === 'win').length
  const losses = results.filter((result) => result.status === 'loss').length
  const voids = results.filter((result) => result.status === 'void').length
  const netUnits = results.reduce((total, result) => total + result.net_units, 0)
  const unitsRisked = results.reduce((total, result) => total + result.units, 0)
  const roi = unitsRisked > 0 ? netUnits / unitsRisked * 100 : 0
  const chronological = [...results].sort((first, second) => Date.parse(first.settled_at) - Date.parse(second.settled_at))
  const unitHistory = chronological.reduce<number[]>((history, result) => [
    ...history,
    (history[history.length - 1] ?? 0) + result.net_units,
  ], [])
  const chartWidth = 720
  const chartHeight = 150
  const chartPadding = 12
  const minUnits = Math.min(0, ...unitHistory)
  const maxUnits = Math.max(0, ...unitHistory)
  const unitRange = maxUnits - minUnits || 1
  const points = unitHistory.map((value, index) => {
    const x = chartPadding + (index / Math.max(unitHistory.length - 1, 1)) * (chartWidth - chartPadding * 2)
    const y = chartPadding + ((maxUnits - value) / unitRange) * (chartHeight - chartPadding * 2)
    return `${x},${y}`
  })
  const chartPath = points.length > 0 ? `M ${points.join(' L ')}` : ''
  const zeroY = chartPadding + ((maxUnits - 0) / unitRange) * (chartHeight - chartPadding * 2)

  return (
    <section className="results-page results-section">
      <div className="section-heading">
        <div><Link to="/#results" className="capper-back-link"><ArrowRight size={16} /> Home</Link><p className="eyebrow">The complete public ledger</p><h1>Settled results.</h1></div>
        <p>Review settled team and capper picks, including posted odds, units risked, results, and net units. Filter the ledger by sport.</p>
      </div>
      {loadState === 'ready' && (
        <section className="results-performance" aria-label="Settled results performance">
          <div className="results-performance-heading">
            <div><p className="eyebrow">The record at a glance</p><h2>{sport === 'All' ? 'Team performance' : `${sport} performance`}</h2></div>
            <span>{results.length} graded plays</span>
          </div>
          <div className="results-performance-metrics">
            <article><span>Record</span><strong>{wins}-{losses}{voids ? `-${voids}` : ''}</strong></article>
            <article><span>Net units</span><strong className={netUnits > 0 ? 'net-positive' : netUnits < 0 ? 'net-negative' : ''}>{formatNetUnits(netUnits)}</strong></article>
            <article><span>Units risked</span><strong>{formatUnits(unitsRisked)}</strong></article>
            <article><span>ROI</span><strong className={roi > 0 ? 'net-positive' : roi < 0 ? 'net-negative' : ''}>{unitsRisked > 0 ? `${roi > 0 ? '+' : ''}${roi.toFixed(1)}%` : '—'}</strong></article>
          </div>
          <div className="results-equity-chart">
            <div><span>Cumulative units</span><strong className={netUnits > 0 ? 'net-positive' : netUnits < 0 ? 'net-negative' : ''}>{formatNetUnits(netUnits)}</strong></div>
            {chartPath
              ? <svg viewBox={`0 0 ${chartWidth} ${chartHeight}`} role="img" aria-label={`Cumulative units over ${results.length} settled plays, ending at ${formatNetUnits(netUnits)}`} preserveAspectRatio="none">
                <line x1={chartPadding} x2={chartWidth - chartPadding} y1={zeroY} y2={zeroY} className="equity-zero-line" />
                <path d={chartPath} className="equity-line" />
              </svg>
              : <p>No settled plays to chart yet.</p>}
          </div>
        </section>
      )}
      <div className="results-toolbar">
        <div className="filter-group" aria-label="Filter all settled results by sport">
          {sports.map((item) => <button className={sport === item ? 'active' : ''} type="button" key={item} onClick={() => onSportChange(item)}>{item}</button>)}
        </div>
        <span aria-live="polite">{loadState === 'ready' ? `${results.length} of ${totalResults} settled plays` : loadState === 'loading' ? 'Loading results' : loadState === 'configuration' ? 'Supabase setup required' : 'Results unavailable'}</span>
        {loadState === 'error' && <button className="results-retry" type="button" onClick={onRetry}>Retry</button>}
      </div>
      {loadState === 'configuration' && <p className="data-notice">Supabase is not configured for this deployment.</p>}
      {loadState === 'error' && <p className="data-notice">The public results could not be loaded. Check the Supabase project and try again.</p>}
      <div className="results-table" role="table" aria-label="All settled results">
        <div className="result-row result-head" role="row"><span>Date</span><span>Play</span><span>Capper</span><span>Risk</span><span>Result</span><span>Net</span></div>
        {results.map((result, index) => (
          <div className="result-row" role="row" key={`${result.settled_at}-${result.capper}-${index}`}>
            <span className="result-date">{formatDate(result.settled_at)}<small>{result.sport}</small></span>
            <span className="result-selection">{result.selection}<small>{result.odds > 0 ? '+' : ''}{result.odds}</small>{!!result.analysis?.trim() && <details className="result-insight"><summary>Capper insight</summary><p>{result.analysis}</p></details>}</span>
            <span>{result.capper === 'Official Playmaker Picks' ? <span className="team-record-owner">Team play</span> : <CapperName name={result.capper} />}</span><span>{formatUnits(result.units)}</span>
            <span><mark className={`status status-${result.status}`}>{result.status}</mark></span>
            <span className={result.net_units > 0 ? 'net-positive' : result.net_units < 0 ? 'net-negative' : ''}>{formatNetUnits(result.net_units)}</span>
          </div>
        ))}
        {loadState === 'loading' && <div className="results-empty">Loading the official record…</div>}
        {loadState === 'ready' && results.length === 0 && <div className="results-empty">No settled results{sport !== 'All' ? ` for ${sport}` : ''} yet.</div>}
      </div>
    </section>
  )
}