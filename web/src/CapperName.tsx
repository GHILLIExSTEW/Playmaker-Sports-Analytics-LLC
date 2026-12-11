import { capperDisplayName } from './capperIdentity'

export default function CapperName({ name, heading = false }: { name: string; heading?: boolean }) {
  const label = capperDisplayName(name)
  if (label === 'showtime') return <>
    <span className="visually-hidden">{label}</span>
    <svg className="showtime-wordmark" aria-hidden="true" focusable="false" viewBox="7.5 6 115.8 19" fill="currentColor">
      <path d="M10 10h6.7q2.4 0 2.4 2.5V15h-4.3v-2h-3v3h4.9q2.4 0 2.4 2.5v4q0 2.5-2.4 2.5H10q-2.3 0-2.3-2.5v-2.1H12V22h2.8v-3H10q-2.3 0-2.3-2.4v-4.1Q7.7 10 10 10Z" />
      <path d="M21.5 6h4v4h5q2.5 0 2.5 2.5V25h-4.3V13h-3.2v12h-4Z" />
      <path fillRule="evenodd" d="M37.4 10H44q2.4 0 2.4 2.5v10Q46.4 25 44 25h-6.6Q35 25 35 22.5v-10q0-2.5 2.4-2.5Zm1.8 3v9h3.2v-9Z" />
      <path d="M48.5 10h4.3l1.5 9.2L56.4 10h4.2l2 9.2 1.5-9.2h4.2l-3 15H60l-1.6-8.3-1.7 8.3h-5.3Z" />
      <path d="M71.4 10h4v1h7v3h-7v8h3v-6.6h4v7.1q0 2.5-2.4 2.5h-6.2q-2.4 0-2.4-2.5V14h-1.7v-3h1.7Z" />
      <path d="M84.9 10h4.2v15h-4.2Z" />
      <path d="M91.7 10H96v.9q.9-.9 2.1-.9h2.1q1.6 0 2.2 1.1.9-1.1 2.3-1.1h2q2.5 0 2.5 2.5V25H105V13h-2.5v12h-4V13H96v12h-4.3Z" />
      <path fillRule="evenodd" d="M114 10h6.7q2.4 0 2.4 2.5V19H116v3h2.8v-1.8h4.3v2.3q0 2.5-2.4 2.5H114q-2.3 0-2.3-2.5v-10Q111.7 10 114 10Zm2 3v3.3h2.8V13Z" />
    </svg>
  </>
  if (!heading || !name.includes('\u20de')) return label
  const parts = name.split(/([^\s\u20de]\u20de)/u)
  return <span aria-hidden="true">{parts.map((part, index) =>
    /^[^\s\u20de]\u20de$/u.test(part)
      ? <span className="capper-name-square" key={index}>{part.slice(0, -1)}</span>
      : <span key={index}>{part}</span>,
  )}</span>
}
