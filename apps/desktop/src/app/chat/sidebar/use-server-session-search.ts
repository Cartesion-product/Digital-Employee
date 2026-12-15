import { useStore } from '@nanostores/react'
import { useEffect, useState } from 'react'

import { searchSessions, type SessionSearchResult } from '@/hermes'
import { $profiles, ALL_PROFILES, normalizeProfileKey } from '@/store/profile'
import { $saasProfileScope, saasProfileVisible, saasViewRevision } from '@/store/saas-profile-scope'

const SEARCH_DEBOUNCE_MS = 200

export interface ServerSessionSearch {
  serverMatches: SessionSearchResult[]
  searchPending: boolean
}

/**
 * Debounced full-text search across *all* sessions (not just the loaded page)
 * so old sessions stay findable. Hits come from the profile the sidebar shows:
 * an unscoped request searches the primary backend's launch profile, whatever
 * profile is on screen. "All profiles" asks the primary as before.
 */
export function useServerSessionSearch(query: string, profileScope: string): ServerSessionSearch {
  const space = useStore($saasProfileScope)
  const profiles = useStore($profiles)
  const [serverMatches, setServerMatches] = useState<SessionSearchResult[]>([])
  const [searchPending, setSearchPending] = useState(false)
  const selected = profileScope === ALL_PROFILES ? null : normalizeProfileKey(profileScope)
  const profile = space && !saasProfileVisible(selected)
    ? profiles.find(item => saasProfileVisible(item.name))?.name ?? null
    : selected

  useEffect(() => {
    if (!query || !saasProfileVisible(profile)) {
      setServerMatches([])
      setSearchPending(false)

      return
    }

    const revision = saasViewRevision()
    let cancelled = false

    setServerMatches([])
    setSearchPending(true)

    const id = window.setTimeout(() => {
      void searchSessions(query, profile)
        .then(res => {
          if (!cancelled && revision === saasViewRevision()) {
            setServerMatches(res.results)
          }
        })
        .catch(() => undefined)
        .finally(() => {
          if (!cancelled && revision === saasViewRevision()) {
            setSearchPending(false)
          }
        })
    }, SEARCH_DEBOUNCE_MS)

    return () => {
      cancelled = true
      window.clearTimeout(id)
    }
  }, [query, profile, space])

  return { searchPending, serverMatches: serverMatches.filter(hit => saasProfileVisible(hit.profile || profile)) }
}
