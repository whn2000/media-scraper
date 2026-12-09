export type MediaCategory = 'bd' | 'concerts' | 'mv' | 'music'
export type ItemStatus =
  | 'discovered'
  | 'parsed'
  | 'matched'
  | 'needs_review'
  | 'approved'
  | 'synced'
  | 'ignored'
  | 'error'

export interface HealthStatus {
  status: string
  version: string
  ffmpeg_available: boolean
  jellyfin_ok: boolean | null
  jellyfin_version: string | null
  jellyfin_server: string | null
  jellyfin_error: string | null
  navidrome_ok: boolean | null
  navidrome_version: string | null
  navidrome_error: string | null
  job_running: boolean
}

export interface JobRecord {
  id: number
  job_type: string
  status: 'pending' | 'running' | 'completed' | 'failed'
  dry_run: boolean
  summary_json: Record<string, unknown> | null
  started_at: string
  finished_at: string | null
}

export interface JobLogEntry {
  id?: number
  level: string
  message: string
}

export interface StatsSummary {
  total: number
  by_category: Record<string, number>
  by_status: Record<string, number>
  by_review_reason: Record<string, number>
  bad_nlink: {
    total_files: number
    bad_nlink: number
    bad_paths: string[]
  }
  last_job: JobRecord | null
}

export interface MetadataCandidate {
  provider: string
  external_id: string
  title: string
  original_title: string | null
  artists: string[]
  year: number | null
  premiered: string | null
  album: string | null
  genres: string[]
  score: number
  poster_url: string | null
  backdrop_url: string | null
  overview: string | null
}

export interface ManualOverride {
  id: number | null
  source_key: string
  category: MediaCategory
  action: 'override' | 'ignore'
  title: string | null
  original_title: string | null
  year: number | null
  premiered: string | null
  artists_json: string[] | null
  genres_json: string[] | null
  tags_json: string[] | null
  album: string | null
  tmdb_id: string | null
  external_id: string | null
  external_provider: string | null
  lockdata: boolean
  version_tag: string | null
  disc_number: number | null
  poster_source: string | null
  poster_path: string | null
  fanart_path: string | null
  frame_timestamp_sec: number | null
  updated_at: string
}

export interface MediaItemSummary {
  id: number
  source_key: string
  drive_root: string
  source_path: string
  category: MediaCategory
  disc_role: string
  status: ItemStatus
  source_inode: string | null
  file_size: number | null
  duration_sec: number | null
  parsed_json: Record<string, unknown> | null
  matched_provider: string | null
  matched_external_id: string | null
  matched_json: Record<string, unknown> | null
  confidence: number | null
  review_reason: string | null
  target_dir: string | null
  target_files_json: string[] | null
  artwork_url: string | null
  created_at: string
  updated_at: string
}

export interface MediaItemDetail extends MediaItemSummary {
  parsed: Record<string, unknown>
  probe_info: Record<string, unknown>
  candidates: MetadataCandidate[]
  selected: MetadataCandidate | null
  override: ManualOverride | null
  nfo_preview: string
}

export interface ApprovePayload {
  category: MediaCategory
  title: string
  original_title?: string | null
  artists: string[]
  year?: number | null
  premiered?: string | null
  album?: string | null
  genres: string[]
  tags: string[]
  tmdb_id?: string | null
  external_provider?: string | null
  external_id?: string | null
  version_tag?: string | null
  disc_number?: number | null
  lockdata: boolean
  poster_source?: string | null
  poster_path?: string | null
  fanart_path?: string | null
  frame_timestamp_sec?: number | null
  add_artist_aliases: Record<string, string>
}

export interface ArtistAlias {
  id: number
  alias: string
  canonical_name: string
  note: string | null
}

export interface LibrarySettings {
  source_rel: string
  target_rel: string
  jellyfin_library_name: string
}

export interface SettingsData {
  drives: string[]
  libraries: Record<string, LibrarySettings>
  proxy_url: string | null
  providers: {
    tmdb_read_token: string
    tmdb_api_key: string
    imvdb_api_key: string
    tmdb_languages: string[]
    cache_ttl_days: number
  }
  jellyfin: {
    url: string
    api_key: string
    refresh_after_sync: boolean
  }
  navidrome: {
    url: string
    username: string
    password: string
    refresh_after_sync: boolean
  }
  music: {
    enabled: boolean
    space_saving: boolean
    force_dirty_rewrite: boolean
    max_dirty_rewrite_gb: number
    min_free_gb: number
    fetch_lyrics: boolean
    bilingual_artists: boolean
    write_tags: boolean
    require_reflink: boolean
    fetch_artist_art: boolean
    resolve_artist_mbid: boolean
    split_multi_artists: boolean
    max_cover_bytes: number
    max_cover_px: number
    artist_art_max_px: number
  }
  llm: {
    enabled: boolean
    provider: 'openai_compatible' | 'gemini'
    base_url: string
    api_key: string
    model: string
  }
  thresholds: {
    auto_approve_score: number
    concert_duration_min_sec: number
  }
  port: number
  scan_interval_minutes: number
  cleanup_orphans_on_sync: boolean
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  if (!res.ok) {
    let msg = `HTTP ${res.status}`
    try {
      const data = (await res.json()) as { detail?: unknown }
      if (typeof data.detail === 'string') {
        msg = data.detail
      } else if (data.detail) {
        msg = JSON.stringify(data.detail)
      }
    } catch {
      msg = res.statusText || msg
    }
    throw new Error(msg)
  }
  return (await res.json()) as T
}

export const api = {
  getHealth: () => requestJson<HealthStatus>('/api/health'),
  getStats: () => requestJson<StatsSummary>('/api/stats'),

  listItems: (params: {
    category?: string
    status?: string
    review_reason?: string
    q?: string
    page?: number
    page_size?: number
  }) => {
    const qs = new URLSearchParams()
    if (params.category) qs.set('category', params.category)
    if (params.status) qs.set('status', params.status)
    if (params.review_reason) qs.set('review_reason', params.review_reason)
    if (params.q) qs.set('q', params.q)
    qs.set('page', String(params.page ?? 1))
    qs.set('page_size', String(params.page_size ?? 50))
    return requestJson<{
      items: MediaItemSummary[]
      total: number
      page: number
      page_size: number
    }>(`/api/items?${qs.toString()}`)
  },

  getItemDetail: (id: number) => requestJson<MediaItemDetail>(`/api/items/${id}`),

  searchCandidates: (
    id: number,
    payload: { query: string; category?: MediaCategory; provider?: string; bypass_cache?: boolean },
  ) =>
    requestJson<{ candidates: MetadataCandidate[] }>(`/api/items/${id}/search`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  approveItem: (id: number, payload: ApprovePayload) =>
    requestJson<MediaItemSummary>(`/api/items/${id}/approve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  ignoreItem: (id: number) =>
    requestJson<MediaItemSummary>(`/api/items/${id}/ignore`, { method: 'POST' }),

  batchApprove: (item_ids: number[], min_confidence = 0.7) =>
    requestJson<{ approved: number; skipped: number; synced: number }>('/api/items/batch-approve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ item_ids, min_confidence }),
    }),

  grabFrame: (id: number, timestamp_sec?: number) =>
    requestJson<{ preview_key: string; preview_path: string; artwork_url: string }>(
      `/api/items/${id}/grab-frame`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(timestamp_sec === undefined ? {} : { timestamp_sec }),
      },
    ),

  uploadPoster: async (id: number, file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return requestJson<{ preview_key: string; poster_path: string; artwork_url: string }>(
      `/api/items/${id}/upload-poster`,
      { method: 'POST', body: fd },
    )
  },

  listJobs: (limit = 20) => requestJson<JobRecord[]>(`/api/jobs?limit=${limit}`),

  triggerScan: (categories?: MediaCategory[], autoSync = true) =>
    requestJson<JobRecord>('/api/jobs/scan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        categories: categories?.length ? categories : null,
        auto_sync: autoSync,
      }),
    }),

  triggerSync: (payload: { dry_run: boolean; categories?: MediaCategory[] }) =>
    requestJson<JobRecord>('/api/jobs/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  triggerImportNas: (payload: { cache_json_path?: string | null; dry_run: boolean }) =>
    requestJson<JobRecord>('/api/jobs/import-nas', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  listAliases: () => requestJson<ArtistAlias[]>('/api/aliases'),

  upsertAlias: (payload: { alias: string; canonical_name: string; note?: string }) =>
    requestJson<ArtistAlias>('/api/aliases', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  deleteAlias: (id: number) =>
    requestJson<{ deleted: boolean }>(`/api/aliases/${id}`, { method: 'DELETE' }),

  listOverrides: () => requestJson<ManualOverride[]>('/api/overrides'),

  deleteOverride: (sourceKey: string) =>
    requestJson<{ deleted: boolean }>(`/api/overrides/${encodeURIComponent(sourceKey)}`, {
      method: 'DELETE',
    }),

  getSettings: () => requestJson<SettingsData>('/api/settings'),

  updateSettings: (payload: SettingsData) =>
    requestJson<SettingsData>('/api/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  testSettings: (target: 'jellyfin' | 'navidrome' | 'tmdb' | 'proxy' | 'llm') =>
    requestJson<{ target: string; ok: boolean; detail: string }>('/api/settings/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ target }),
    }),
}

export function subscribeJobEvents(
  jobId: number,
  onLog: (entry: JobLogEntry) => void,
  onDone: (payload: { status: string; summary: Record<string, unknown> | null }) => void,
  onError?: () => void,
): EventSource {
  const es = new EventSource(`/api/jobs/${jobId}/events`)
  es.addEventListener('log', (evt) => {
    try {
      const parsed = JSON.parse((evt as MessageEvent<string>).data) as JobLogEntry
      onLog(parsed)
    } catch {
      // ignore malformed log chunk
    }
  })
  es.addEventListener('done', (evt) => {
    try {
      const parsed = JSON.parse((evt as MessageEvent<string>).data) as {
        status: string
        summary: Record<string, unknown> | null
      }
      onDone(parsed)
    } finally {
      es.close()
    }
  })
  es.onerror = () => {
    es.close()
    onError?.()
  }
  return es
}
