// Supabase Auth reports a failed OAuth callback by redirecting back with error fields in the
// query string and/or the fragment; supabase-js consumes them silently, so the page must read
// them itself to tell the member what happened.
export function signInRedirectError(location: Pick<Location, 'search' | 'hash'>): string | null {
  for (const raw of [location.search, location.hash]) {
    const params = new URLSearchParams(raw.replace(/^[?#]/, ''))
    if (!params.get('error') && !params.get('error_code') && !params.get('error_description')) continue
    let description = params.get('error_description') || params.get('error_code') || params.get('error') || 'unknown error'
    try {
      description = decodeURIComponent(description)
    } catch {
      // Already decoded once by URLSearchParams.
    }
    description = description.trim()
    return `Discord sign-in did not complete: ${description.replace(/\.?$/, '.')} Try again and continue in this browser ` +
      'rather than the Discord app. If it keeps failing, contact support@playmakersportsanalytics.com.'
  }
  return null
}

export function clearSignInRedirectError(): void {
  if (!signInRedirectError(window.location)) return
  window.history.replaceState(window.history.state, '', `${window.location.origin}${window.location.pathname}`)
}
