export type SportCatalogItem = { slug: string; name: string; feed: 'events' | 'nfl' | 'unavailable' }

export const sportsCatalog: SportCatalogItem[] = [
  { slug: 'football', name: 'Soccer', feed: 'events' },
  { slug: 'basketball', name: 'Basketball', feed: 'events' },
  { slug: 'baseball', name: 'Baseball', feed: 'events' },
  { slug: 'american-football', name: 'NFL', feed: 'nfl' },
  { slug: 'ncaa', name: 'College Football', feed: 'events' },
  { slug: 'hockey', name: 'Hockey', feed: 'events' },
  { slug: 'rugby', name: 'Rugby', feed: 'events' },
  { slug: 'handball', name: 'Handball', feed: 'events' },
  { slug: 'volleyball', name: 'Volleyball', feed: 'events' },
  { slug: 'cricket', name: 'Cricket', feed: 'unavailable' },
  { slug: 'formula-1', name: 'Formula 1', feed: 'events' },
  { slug: 'cycling', name: 'Cycling', feed: 'unavailable' },
  { slug: 'mma', name: 'MMA', feed: 'events' },
]

const resultNameAliases: Record<string, string[]> = {
  football: ['Soccer', 'Football'],
  ncaa: ['College Football', 'NCAA'],
  'american-football': ['NFL', 'American Football', 'American-Football'],
}

export function getSportResultNames(sport: SportCatalogItem): string[] {
  return resultNameAliases[sport.slug] ?? [sport.name]
}