<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import {
  Camera,
  Check,
  Code2,
  Search,
  Sparkles,
  Upload,
  XOctagon,
} from 'lucide-vue-next'
import {
  api,
  type MediaCategory,
  type MediaItemDetail,
  type MediaItemSummary,
  type MetadataCandidate,
} from '../api/client'
import NativeModal from '../components/NativeModal.vue'
import { useAppStore } from '../stores/app'

const store = useAppStore()
const route = useRoute()

type ChipKey = 'needs_review' | 'suspected_concert_in_mv' | 'low_confidence' | 'possible_duplicate' | 'no_match' | 'all'
const activeChip = ref<ChipKey>('needs_review')
const items = ref<MediaItemSummary[]>([])
const selectedIds = ref<number[]>([])
const activeDetail = ref<MediaItemDetail | null>(null)
const loadingList = ref(false)
const submitting = ref(false)
const showInvalidFeedback = ref(false)
const nfoModalOpen = ref(false)

const searchQuery = ref('')
const searchProvider = ref('')
const searchResults = ref<MetadataCandidate[]>([])
const searching = ref(false)

const previewArtUrl = ref<string | null>(null)
const frameSec = ref(15)
const uploadingPoster = ref(false)
const grabbingFrame = ref(false)

const form = reactive({
  category: 'mv' as MediaCategory,
  title: '',
  original_title: '',
  artistsText: '',
  year: '' as string | number,
  premiered: '',
  album: '',
  genresText: '',
  tagsText: '',
  tmdb_id: '',
  external_provider: '',
  external_id: '',
  version_tag: '',
  disc_number: '' as string | number,
  lockdata: true,
  poster_source: '' as string,
  poster_path: '' as string,
  frame_timestamp_sec: null as number | null,
  aliasKey: '',
  aliasTarget: '',
})

const chips: { key: ChipKey; label: string }[] = [
  { key: 'needs_review', label: '全部待审' },
  { key: 'suspected_concert_in_mv', label: 'MV 疑似演唱会' },
  { key: 'low_confidence', label: '低置信度' },
  { key: 'possible_duplicate', label: '疑似重复' },
  { key: 'no_match', label: '匹配失败' },
  { key: 'all', label: '全部记录' },
]

function splitCsv(text: string): string[] {
  return text
    .split(/[,，/]/)
    .map((s) => s.trim())
    .filter(Boolean)
}

function hydrateFormFromDetail(detail: MediaItemDetail) {
  showInvalidFeedback.value = false
  const ov = detail.override
  const parsed = detail.parsed || {}
  const sel = detail.selected
  form.category = ov?.category ?? detail.category
  form.title = String(ov?.title ?? sel?.title ?? parsed.title ?? '')
  form.original_title = String(ov?.original_title ?? sel?.original_title ?? '')
  const artists =
    ov?.artists_json ??
    (sel?.artists?.length ? sel.artists : (parsed.artists as string[] | undefined)) ??
    []
  form.artistsText = artists.join(', ')
  form.year = ov?.year ?? sel?.year ?? (parsed.year as number | null) ?? ''
  form.premiered = String(ov?.premiered ?? sel?.premiered ?? '')
  form.album = String(ov?.album ?? sel?.album ?? parsed.album ?? '')
  form.genresText = (ov?.genres_json ?? sel?.genres ?? []).join(', ')
  form.tagsText = (ov?.tags_json ?? []).join(', ')
  form.tmdb_id = String(ov?.tmdb_id ?? (sel?.provider === 'tmdb' ? sel.external_id : '') ?? '')
  form.external_provider = String(ov?.external_provider ?? sel?.provider ?? '')
  form.external_id = String(ov?.external_id ?? sel?.external_id ?? '')
  form.version_tag = String(ov?.version_tag ?? parsed.version_tag ?? '')
  form.disc_number = ov?.disc_number ?? (parsed.disc_number as number | null) ?? ''
  form.lockdata = ov?.lockdata ?? true
  form.poster_source = ov?.poster_source ?? ''
  form.poster_path = ov?.poster_path ?? ''
  form.frame_timestamp_sec = ov?.frame_timestamp_sec ?? null
  form.aliasKey = Array.isArray(parsed.artists) && parsed.artists[0] ? String(parsed.artists[0]) : ''
  form.aliasTarget = ''

  previewArtUrl.value = detail.artwork_url ?? sel?.poster_url ?? null
  searchQuery.value = String(parsed.clean_query ?? parsed.title ?? form.title)
  searchResults.value = detail.candidates ?? []
  const dur = detail.duration_sec ?? 60
  frameSec.value = Math.max(1, Math.round(Math.min(dur * 0.25, Math.max(dur - 1, 1))))
}

async function loadQueue(selectId?: number) {
  loadingList.value = true
  try {
    const params: { status?: string; review_reason?: string; page_size: number } = { page_size: 100 }
    if (activeChip.value === 'needs_review') {
      params.status = 'needs_review'
    } else if (activeChip.value !== 'all') {
      params.status = 'needs_review'
      params.review_reason = activeChip.value
    }
    const res = await api.listItems(params)
    items.value = res.items
    const targetId = selectId ?? (res.items[0]?.id || undefined)
    if (targetId) {
      await selectItem(targetId)
    } else {
      activeDetail.value = null
    }
  } finally {
    loadingList.value = false
  }
}

async function selectItem(id: number) {
  const detail = await api.getItemDetail(id)
  activeDetail.value = detail
  hydrateFormFromDetail(detail)
}

async function runLiveSearch() {
  if (!activeDetail.value || !searchQuery.value.trim()) return
  searching.value = true
  try {
    const res = await api.searchCandidates(activeDetail.value.id, {
      query: searchQuery.value.trim(),
      category: form.category,
      provider: searchProvider.value || undefined,
      bypass_cache: true,
    })
    searchResults.value = res.candidates
  } catch (err) {
    store.notify('error', (err as Error).message)
  } finally {
    searching.value = false
  }
}

function applyCandidate(c: MetadataCandidate) {
  form.title = c.title
  form.original_title = c.original_title ?? ''
  if (c.artists.length) form.artistsText = c.artists.join(', ')
  if (c.year) form.year = c.year
  if (c.premiered) form.premiered = c.premiered
  if (c.album) form.album = c.album
  if (c.genres.length) form.genresText = c.genres.join(', ')
  form.external_provider = c.provider
  form.external_id = c.external_id
  if (c.provider === 'tmdb') form.tmdb_id = c.external_id
  if (c.poster_url) {
    form.poster_source = 'online'
    form.poster_path = c.poster_url
    previewArtUrl.value = c.poster_url
  }
}

async function handleGrabFrame() {
  if (!activeDetail.value) return
  grabbingFrame.value = true
  try {
    const res = await api.grabFrame(activeDetail.value.id, frameSec.value)
    form.poster_source = 'ffmpeg'
    form.poster_path = res.preview_path
    form.frame_timestamp_sec = frameSec.value
    previewArtUrl.value = `${res.artwork_url}?t=${Date.now()}`
    store.notify('success', `已在 ${frameSec.value}s 抓取预览帧`)
  } catch (err) {
    store.notify('error', (err as Error).message)
  } finally {
    grabbingFrame.value = false
  }
}

async function handlePosterUpload(evt: Event) {
  if (!activeDetail.value) return
  const input = evt.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  uploadingPoster.value = true
  try {
    const res = await api.uploadPoster(activeDetail.value.id, file)
    form.poster_source = 'custom'
    form.poster_path = res.poster_path
    previewArtUrl.value = `${res.artwork_url}?t=${Date.now()}`
    store.notify('success', '自定义海报上传成功')
  } catch (err) {
    store.notify('error', (err as Error).message)
  } finally {
    uploadingPoster.value = false
    input.value = ''
  }
}

async function handleApprove(evt: Event) {
  const formEl = evt.target as HTMLFormElement
  if (!formEl.checkValidity()) {
    showInvalidFeedback.value = true
    return
  }
  if (!activeDetail.value) return
  submitting.value = true
  try {
    const aliases: Record<string, string> = {}
    if (form.aliasKey.trim() && form.aliasTarget.trim()) {
      aliases[form.aliasKey.trim()] = form.aliasTarget.trim()
    }
    await api.approveItem(activeDetail.value.id, {
      category: form.category,
      title: form.title.trim(),
      original_title: form.original_title.trim() || null,
      artists: splitCsv(form.artistsText),
      year: form.year !== '' ? Number(form.year) : null,
      premiered: form.premiered.trim() || null,
      album: form.album.trim() || null,
      genres: splitCsv(form.genresText),
      tags: splitCsv(form.tagsText),
      tmdb_id: form.tmdb_id.trim() || null,
      external_provider: form.external_provider.trim() || null,
      external_id: form.external_id.trim() || null,
      version_tag: form.version_tag.trim() || null,
      disc_number: form.disc_number !== '' ? Number(form.disc_number) : null,
      lockdata: form.lockdata,
      poster_source: form.poster_source || null,
      poster_path: form.poster_path || null,
      frame_timestamp_sec: form.frame_timestamp_sec,
      add_artist_aliases: aliases,
    })
    store.notify('success', '已确认并写入硬链接与 NFO')
    await Promise.all([loadQueue(), store.refreshOverview()])
  } catch (err) {
    store.notify('error', (err as Error).message)
  } finally {
    submitting.value = false
  }
}

async function handleIgnore() {
  if (!activeDetail.value) return
  submitting.value = true
  try {
    await api.ignoreItem(activeDetail.value.id)
    store.notify('success', '已标记忽略并清理托管目标链接')
    await Promise.all([loadQueue(), store.refreshOverview()])
  } catch (err) {
    store.notify('error', (err as Error).message)
  } finally {
    submitting.value = false
  }
}

async function handleBatchApprove() {
  if (!selectedIds.value.length) return
  submitting.value = true
  try {
    const res = await api.batchApprove(selectedIds.value, 0.7)
    store.notify('success', `批量通过 ${res.approved} 项（跳过 ${res.skipped} 项）`)
    selectedIds.value = []
    await Promise.all([loadQueue(), store.refreshOverview()])
  } catch (err) {
    store.notify('error', (err as Error).message)
  } finally {
    submitting.value = false
  }
}

const maxSliderDuration = computed(() => Math.max(Math.floor(activeDetail.value?.duration_sec ?? 120), 30))

watch(activeChip, () => {
  selectedIds.value = []
  void loadQueue()
})

onMounted(() => {
  const qId = route.query.id ? Number(route.query.id) : undefined
  if (qId && !Number.isNaN(qId)) {
    activeChip.value = 'all'
    void loadQueue(qId)
  } else {
    void loadQueue()
  }
})
</script>

<template>
  <div class="space-y-4">
    <section class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex flex-wrap gap-1.5">
        <button
          v-for="chip in chips"
          :key="chip.key"
          type="button"
          class="rounded-full border px-3 py-1 text-xs font-medium transition"
          :class="
            activeChip === chip.key
              ? 'border-indigo-500 bg-[var(--accent-soft)] text-[var(--accent)]'
              : 'border-[var(--border-subtle)] bg-[var(--surface-card)] hover:bg-[var(--surface-muted)]'
          "
          @click="activeChip = chip.key"
        >
          {{ chip.label }}
        </button>
      </div>

      <button
        v-if="selectedIds.length"
        type="button"
        class="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500"
        :disabled="submitting"
        @click="handleBatchApprove"
      >
        <Sparkles class="h-3.5 w-3.5" />
        <span>批量确认已选 {{ selectedIds.length }} 项 (置信度 ≥ 0.70)</span>
      </button>
    </section>

    <section class="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <!-- Left queue -->
      <aside class="ms-card max-h-[75vh] overflow-y-auto p-3 lg:col-span-4 space-y-2">
        <div v-if="loadingList" class="p-4 text-sm text-[var(--text-secondary)]">加载中...</div>
        <div v-else-if="!items.length" class="p-6 text-center text-sm text-[var(--text-secondary)]">
          当前筛选下没有待处理项目
        </div>

        <div
          v-for="item in items"
          :key="item.id"
          class="flex items-start gap-2.5 rounded-lg border p-2.5 text-left transition cursor-pointer"
          :class="
            activeDetail?.id === item.id
              ? 'border-indigo-500 bg-[var(--accent-soft)]'
              : 'border-[var(--border-subtle)] hover:bg-[var(--surface-muted)]'
          "
          @click="selectItem(item.id)"
        >
          <input
            v-model="selectedIds"
            type="checkbox"
            :value="item.id"
            class="mt-1"
            aria-label="选择用于批量确认"
            @click.stop
          />
          <div class="min-w-0 flex-1">
            <div class="flex items-center justify-between gap-2">
              <span class="rounded bg-[var(--surface-muted)] px-1.5 py-0.5 text-[11px] font-semibold uppercase">
                {{ item.category }}
              </span>
              <span v-if="item.confidence !== null" class="text-[11px] text-[var(--text-secondary)]">
                {{ Math.round((item.confidence || 0) * 100) }}%
              </span>
            </div>
            <div class="mt-1 truncate text-sm font-semibold">
              {{ (item.parsed_json?.title as string) || item.source_path.split(/[\\/]/).pop() }}
            </div>
            <div class="truncate text-xs text-[var(--text-secondary)]">
              {{ item.review_reason || item.status }}
              <span v-if="item.duration_sec"> · {{ Math.round(item.duration_sec / 60) }}m</span>
            </div>
          </div>
        </div>
      </aside>

      <!-- Right inspector -->
      <div class="ms-card p-5 lg:col-span-8">
        <div v-if="!activeDetail" class="py-16 text-center text-sm text-[var(--text-secondary)]">
          请在左侧选择一个媒体项目进行元数据核验与封面微调
        </div>

        <div v-else class="space-y-5">
          <div class="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
            <div class="min-w-0 flex-1 space-y-1">
              <div class="text-xs font-mono break-all text-[var(--text-secondary)]">
                {{ activeDetail.source_path }}
              </div>
              <div class="flex flex-wrap gap-2 text-xs text-[var(--text-secondary)]">
                <span>形态: {{ activeDetail.disc_role }}</span>
                <span v-if="activeDetail.probe_info?.video_codec">
                  编码: {{ activeDetail.probe_info.video_codec }}
                </span>
                <span v-if="activeDetail.probe_info?.width">
                  分辨率: {{ activeDetail.probe_info.width }}×{{ activeDetail.probe_info.height }}
                </span>
                <span v-if="activeDetail.duration_sec">
                  时长: {{ Math.round(activeDetail.duration_sec) }}s
                </span>
              </div>
            </div>

            <button
              type="button"
              class="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] px-3 py-1.5 text-xs font-medium hover:bg-[var(--surface-muted)]"
              @click="nfoModalOpen = true"
            >
              <Code2 class="h-3.5 w-3.5" />
              <span>预览 NFO XML</span>
            </button>
          </div>

          <!-- Artwork + FFmpeg grabber -->
          <div class="grid grid-cols-1 gap-4 md:grid-cols-12">
            <div class="md:col-span-4 space-y-2">
              <div
                class="flex aspect-[3/4] items-center justify-center overflow-hidden rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-muted)]"
              >
                <img
                  v-if="previewArtUrl"
                  :src="previewArtUrl"
                  alt="封面预览"
                  referrerpolicy="no-referrer"
                  class="h-full w-full object-cover"
                />
                <span v-else class="text-xs text-[var(--text-secondary)]">暂无海报预览</span>
              </div>
              <label
                class="flex cursor-pointer items-center justify-center gap-1.5 rounded-lg border border-[var(--border-subtle)] px-3 py-1.5 text-xs font-medium hover:bg-[var(--surface-muted)]"
              >
                <Upload class="h-3.5 w-3.5" />
                <span>{{ uploadingPoster ? '上传中...' : '上传本地海报 (≤10MB)' }}</span>
                <input
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  class="sr-only"
                  @change="handlePosterUpload"
                />
              </label>

              <div class="rounded-lg border border-[var(--border-subtle)] p-2.5 space-y-2">
                <div class="flex items-center justify-between text-xs font-medium">
                  <span>FFmpeg 视频抽帧</span>
                  <span>{{ frameSec }}s</span>
                </div>
                <input
                  v-model.number="frameSec"
                  type="range"
                  :min="0"
                  :max="maxSliderDuration"
                  class="w-full"
                  aria-label="抽帧时间轴秒数"
                />
                <button
                  type="button"
                  class="flex w-full items-center justify-center gap-1.5 rounded bg-[var(--surface-muted)] px-2.5 py-1.5 text-xs font-medium hover:opacity-90"
                  :disabled="grabbingFrame"
                  @click="handleGrabFrame"
                >
                  <Camera class="h-3.5 w-3.5" />
                  <span>{{ grabbingFrame ? '抽帧中...' : '按当前秒数抽帧' }}</span>
                </button>
              </div>
            </div>

            <!-- Live search & NFO form -->
            <div class="md:col-span-8 space-y-4">
              <div class="space-y-2 rounded-lg border border-[var(--border-subtle)] p-3">
                <div class="flex flex-wrap gap-2">
                  <input
                    v-model="searchQuery"
                    type="text"
                    placeholder="输入关键词在线检索..."
                    class="ms-input flex-1"
                    @keyup.enter="runLiveSearch"
                  />
                  <select
                    v-model="searchProvider"
                    aria-label="指定数据源"
                    class="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-bg)] px-2.5 py-1.5 text-xs"
                  >
                    <option value="">全部数据源</option>
                    <option value="tmdb">TMDB</option>
                    <option value="itunes">iTunes</option>
                    <option value="netease">NetEase 网易云</option>
                    <option value="musicbrainz">MusicBrainz</option>
                    <option value="vgmdb">VGMdb</option>
                    <option value="imvdb">IMVDb</option>
                  </select>
                  <button
                    type="button"
                    class="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500"
                    :disabled="searching"
                    @click="runLiveSearch"
                  >
                    <Search class="h-3.5 w-3.5" />
                    <span>{{ searching ? '搜索中' : '实时搜索' }}</span>
                  </button>
                </div>

                <div v-if="searchResults.length" class="max-h-40 space-y-1.5 overflow-y-auto pt-1">
                  <div
                    v-for="cand in searchResults"
                    :key="`${cand.provider}-${cand.external_id}`"
                    class="flex items-center justify-between gap-2 rounded border border-[var(--border-subtle)] px-2.5 py-1.5 text-xs"
                  >
                    <div class="min-w-0 flex-1">
                      <span class="mr-1.5 rounded bg-indigo-500/15 px-1.5 py-0.5 font-semibold text-indigo-400">
                        {{ cand.provider }}
                      </span>
                      <span class="font-semibold">{{ cand.title }}</span>
                      <span v-if="cand.artists.length" class="text-[var(--text-secondary)]">
                        — {{ cand.artists.join(', ') }}
                      </span>
                      <span v-if="cand.year" class="text-[var(--text-secondary)]"> ({{ cand.year }})</span>
                    </div>
                    <span class="text-[var(--text-secondary)]">{{ Math.round(cand.score * 100) }}%</span>
                    <button
                      type="button"
                      class="rounded bg-[var(--surface-muted)] px-2 py-1 font-medium hover:opacity-80"
                      @click="applyCandidate(cand)"
                    >
                      套用
                    </button>
                  </div>
                </div>
              </div>

              <form class="space-y-3" novalidate @submit.prevent="handleApprove">
                <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label for="rev-cat" class="block text-xs font-semibold">目标库分类</label>
                    <select id="rev-cat" v-model="form.category" class="ms-input mt-1">
                      <option value="bd">bd (BD 原盘)</option>
                      <option value="concerts">concerts (演唱会)</option>
                      <option value="mv">mv (音乐录影带)</option>
                      <option value="music">music (音乐专辑)</option>
                    </select>
                  </div>

                  <div>
                    <label for="rev-year" class="block text-xs font-semibold">发行年份</label>
                    <div class="text-[11px] text-[var(--text-secondary)]">4 位年份 (1950–2099，可选)</div>
                    <input
                      id="rev-year"
                      v-model="form.year"
                      type="number"
                      min="1950"
                      max="2099"
                      class="ms-input mt-1"
                      :class="{ 'user-invalid-fallback': showInvalidFeedback }"
                    />
                    <div class="field-error">年份范围需在 1950 到 2099 之间</div>
                  </div>
                </div>

                <div>
                  <label for="rev-title" class="block text-xs font-semibold">正式标题 *</label>
                  <div class="text-[11px] text-[var(--text-secondary)]">用于生成目标目录名与 NFO &lt;title&gt;</div>
                  <input
                    id="rev-title"
                    v-model="form.title"
                    type="text"
                    required
                    class="ms-input mt-1"
                    :class="{ 'user-invalid-fallback': showInvalidFeedback && !form.title.trim() }"
                  />
                  <div class="field-error">请填写媒体正式标题</div>
                </div>

                <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label for="rev-artists" class="block text-xs font-semibold">艺人 / 出演者</label>
                    <div class="text-[11px] text-[var(--text-secondary)]">多个艺人用英文逗号分隔</div>
                    <input id="rev-artists" v-model="form.artistsText" type="text" class="ms-input mt-1" />
                  </div>
                  <div>
                    <label for="rev-album" class="block text-xs font-semibold">专辑 / 发行日</label>
                    <input
                      id="rev-album"
                      v-model="form.album"
                      type="text"
                      placeholder="专辑名 (MV)"
                      class="ms-input mt-1"
                    />
                  </div>
                </div>

                <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <div>
                    <label for="rev-tmdb" class="block text-xs font-semibold">TMDB ID</label>
                    <input id="rev-tmdb" v-model="form.tmdb_id" type="text" class="ms-input mt-1" />
                  </div>
                  <div>
                    <label for="rev-ver" class="block text-xs font-semibold">版本标签</label>
                    <input id="rev-ver" v-model="form.version_tag" type="text" class="ms-input mt-1" />
                  </div>
                  <div>
                    <label for="rev-disc" class="block text-xs font-semibold">碟号 (Disc)</label>
                    <input id="rev-disc" v-model="form.disc_number" type="number" min="1" class="ms-input mt-1" />
                  </div>
                </div>

                <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label for="rev-alias-from" class="block text-xs font-semibold">快捷添加艺人别名 (可选)</label>
                    <input
                      id="rev-alias-from"
                      v-model="form.aliasKey"
                      type="text"
                      placeholder="文件名艺人写法 (如 KAF)"
                      class="ms-input mt-1"
                    />
                  </div>
                  <div>
                    <label for="rev-alias-to" class="block text-xs font-semibold">规范艺人名</label>
                    <input
                      id="rev-alias-to"
                      v-model="form.aliasTarget"
                      type="text"
                      placeholder="规范名称 (如 花譜)"
                      class="ms-input mt-1"
                    />
                  </div>
                </div>

                <label class="flex items-center gap-2 text-xs">
                  <input v-model="form.lockdata" type="checkbox" />
                  <span>写入 &lt;lockdata&gt;true&lt;/lockdata&gt; 防止 Jellyfin 覆盖手动结果</span>
                </label>

                <div class="flex flex-wrap items-center justify-end gap-2 pt-2">
                  <button
                    type="button"
                    class="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 px-3.5 py-2 text-sm font-medium text-rose-500 hover:bg-rose-500/10"
                    :disabled="submitting"
                    @click="handleIgnore"
                  >
                    <XOctagon class="h-4 w-4" />
                    <span>忽略此项</span>
                  </button>
                  <button
                    type="submit"
                    class="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
                    :disabled="submitting"
                  >
                    <Check class="h-4 w-4" />
                    <span>确认并入库</span>
                  </button>
                </div>
              </form>
            </div>
          </div>
        </div>
      </div>
    </section>

    <NativeModal :open="nfoModalOpen" title="NFO XML 预览" @close="nfoModalOpen = false">
      <pre class="overflow-x-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-200">{{
        activeDetail?.nfo_preview
      }}</pre>
    </NativeModal>
  </div>
</template>
