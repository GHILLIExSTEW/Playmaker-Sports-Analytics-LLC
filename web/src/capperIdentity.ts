export function capperDisplayName(name: string): string {
  return /^(chief|showtime)$/i.test(name) ? 'showtime' : name
}

export function capperSlug(name: string): string {
  return capperDisplayName(name.trim()).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'capper'
}
