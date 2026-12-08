<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { CheckCircle2, DatabaseZap, Save, Wifi } from 'lucide-vue-next'
import { api, type SettingsData } from '../api/client'
import LogConsole from '../components/LogConsole.vue'
import { useAppStore } from '../stores/app'

const store = useAppStore()
const settings = ref<SettingsData | null>(null)
const drivesText = ref('')
const languagesText = ref('')
const showInvalid = ref(false)
const saving = ref(false)
const nasCachePath = ref('')

const testResults = reactive<Record<string, { ok: boolean; detail: string } | null>>({
  jellyfin: null,
  navidrome: null,
  tmdb: null,
  proxy: null,
  llm: null,
})

async function loadSettings() {
  const data = await api.getSettings()
  settings.value = data
  drivesText.value = data.drives.join(', ')
  languagesText.value = data.providers.tmdb_languages.join(', ')
}

async function saveSettings(evt: Event) {
  if (!settings.value) return
  const formEl = evt.target as HTMLFormElement
  if (!formEl.checkValidity()) {
    showInvalid.value = true
    return
  }
  saving.value = true
  try {
    const payload: SettingsData = {
      ...settings.value,
      drives: drivesText.value
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean),
      providers: {
        ...settings.value.providers,
        tmdb_languages: languagesText.value
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean),
      },
    }
    const updated = await api.updateSettings(payload)
    settings.value = updated
    showInvalid.value = false
    store.notify('success', '配置已保存并热重载（未修改的脱敏凭据已自动保留）')
    await store.refreshOverview()
  } catch (err) {
    store.notify('error', (err as Error).message)
  } finally {
    saving.value = false
  }
}

async function testTarget(target: 'jellyfin' | 'navidrome' | 'tmdb' | 'proxy' | 'llm') {
  testResults[target] = await api.testSettings(target)
}

function onLlmProviderChange() {
  if (!settings.value) return
  const llm = settings.value.llm
  if (llm.provider === 'gemini') {
    if (!llm.base_url || llm.base_url === 'https://api.openai.com/v1') {
      llm.base_url = 'https://generativelanguage.googleapis.com/v1beta'
    }
    if (!llm.model || llm.model === 'gpt-4o-mini') {
      llm.model = 'gemini-2.5-flash'
    }
  } else {
    if (!llm.base_url || llm.base_url === 'https://generativelanguage.googleapis.com/v1beta') {
      llm.base_url = 'https://api.openai.com/v1'
    }
    if (!llm.model || llm.model === 'gemini-2.5-flash') {
      llm.model = 'gpt-4o-mini'
    }
  }
}

onMounted(() => {
  void loadSettings()
})
</script>

<template>
  <div v-if="settings" class="space-y-6">
    <form class="space-y-5" novalidate @submit.prevent="saveSettings">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 class="text-xl font-bold">系统设置与 NAS 迁移</h1>
          <p class="text-sm text-[var(--text-secondary)]">
            敏感凭据返回时仅展示末 4 位掩码；保留掩码提交将自动沿用已保存的原密钥
          </p>
        </div>
        <button
          type="submit"
          class="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
          :disabled="saving"
        >
          <Save class="h-4 w-4" />
          <span>{{ saving ? '保存中...' : '保存配置' }}</span>
        </button>
      </div>

      <section class="ms-card p-5 space-y-4">
        <h2 class="text-base font-bold">物理盘路径与代理设置</h2>
        <div class="grid grid-cols-1 gap-4 md:grid-cols-2">
          <div>
            <label for="st-drives" class="block text-xs font-semibold">物理盘根目录 *</label>
            <div class="text-[11px] text-[var(--text-secondary)]">逗号分隔各独立硬盘挂载点（保障同盘硬链接）</div>
            <input
              id="st-drives"
              v-model="drivesText"
              type="text"
              required
              class="ms-input mt-1"
              :class="{ 'user-invalid-fallback': showInvalid && !drivesText.trim() }"
            />
            <div class="field-error">请至少填写一个物理盘根目录</div>
          </div>

          <div>
            <label for="st-proxy" class="block text-xs font-semibold">HTTP/SOCKS 代理地址 (可选)</label>
            <div class="text-[11px] text-[var(--text-secondary)]">例如 http://127.0.0.1:20171</div>
            <div class="mt-1 flex gap-2">
              <input
                id="st-proxy"
                v-model="settings.proxy_url"
                type="url"
                placeholder="http://127.0.0.1:20171"
                class="ms-input flex-1"
              />
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] px-3 text-xs hover:bg-[var(--surface-muted)]"
                @click="testTarget('proxy')"
              >
                <Wifi class="h-3.5 w-3.5" />
                <span>测试</span>
              </button>
            </div>
            <div v-if="testResults.proxy" class="mt-1 text-xs" :class="testResults.proxy.ok ? 'text-emerald-500' : 'text-rose-500'">
              {{ testResults.proxy.detail }}
            </div>
          </div>

          <div>
            <label for="st-interval" class="block text-xs font-semibold">定时扫描间隔 (分钟)</label>
            <div class="text-[11px] text-[var(--text-secondary)]">填 0 关闭定时巡检</div>
            <input
              id="st-interval"
              v-model.number="settings.scan_interval_minutes"
              type="number"
              min="0"
              class="ms-input mt-1"
            />
            <div class="field-error">间隔需大于等于 0</div>
          </div>

          <div class="flex items-end pb-2">
            <label class="flex items-center gap-2 text-sm">
              <input v-model="settings.cleanup_orphans_on_sync" type="checkbox" />
              <span>同步时清理已移除源文件对应的托管硬链接孤儿</span>
            </label>
          </div>
        </div>
      </section>

      <section class="ms-card p-5 space-y-4">
        <div class="flex items-center justify-between">
          <h2 class="text-base font-bold">在线刮削源凭据 (TMDB / IMVDb)</h2>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] px-3 py-1.5 text-xs hover:bg-[var(--surface-muted)]"
            @click="testTarget('tmdb')"
          >
            <CheckCircle2 class="h-3.5 w-3.5" />
            <span>测试 TMDB 连通性</span>
          </button>
        </div>
        <div v-if="testResults.tmdb" class="text-xs" :class="testResults.tmdb.ok ? 'text-emerald-500' : 'text-rose-500'">
          {{ testResults.tmdb.detail }}
        </div>
        <div class="grid grid-cols-1 gap-4 md:grid-cols-3">
          <div>
            <label for="st-tmdb-tok" class="block text-xs font-semibold">TMDB Read Access Token</label>
            <input id="st-tmdb-tok" v-model="settings.providers.tmdb_read_token" type="text" class="ms-input mt-1" />
          </div>
          <div>
            <label for="st-tmdb-key" class="block text-xs font-semibold">TMDB API Key</label>
            <input id="st-tmdb-key" v-model="settings.providers.tmdb_api_key" type="text" class="ms-input mt-1" />
          </div>
          <div>
            <label for="st-imvdb" class="block text-xs font-semibold">IMVDb API Key (可选)</label>
            <input id="st-imvdb" v-model="settings.providers.imvdb_api_key" type="text" class="ms-input mt-1" />
          </div>
        </div>
        <div class="grid grid-cols-1 gap-4 md:grid-cols-3">
          <div class="md:col-span-2">
            <label for="st-langs" class="block text-xs font-semibold">TMDB 首选语言回退链</label>
            <input id="st-langs" v-model="languagesText" type="text" class="ms-input mt-1" />
          </div>
          <div>
            <label for="st-ttl" class="block text-xs font-semibold">缓存有效期 (天)</label>
            <input
              id="st-ttl"
              v-model.number="settings.providers.cache_ttl_days"
              type="number"
              min="1"
              max="365"
              class="ms-input mt-1"
            />
          </div>
        </div>
      </section>

      <section class="ms-card p-5 space-y-4">
        <div class="flex items-center justify-between">
          <h2 class="text-base font-bold">Jellyfin 12.4+ 媒体服务器联动</h2>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] px-3 py-1.5 text-xs hover:bg-[var(--surface-muted)]"
            @click="testTarget('jellyfin')"
          >
            <CheckCircle2 class="h-3.5 w-3.5" />
            <span>测试 Jellyfin</span>
          </button>
        </div>
        <div v-if="testResults.jellyfin" class="text-xs" :class="testResults.jellyfin.ok ? 'text-emerald-500' : 'text-rose-500'">
          {{ testResults.jellyfin.detail }}
        </div>
        <div class="grid grid-cols-1 gap-4 md:grid-cols-2">
          <div>
            <label for="st-jf-url" class="block text-xs font-semibold">Jellyfin 服务地址</label>
            <div class="text-[11px] text-[var(--text-secondary)]">例如 http://192.168.1.100:8097</div>
            <input id="st-jf-url" v-model="settings.jellyfin.url" type="url" class="ms-input mt-1" />
            <div class="field-error">请输入合法的 URL (以 http:// 或 https:// 开头)</div>
          </div>
          <div>
            <label for="st-jf-key" class="block text-xs font-semibold">Jellyfin API Key</label>
            <div class="text-[11px] text-[var(--text-secondary)]">自动通过 MediaBrowser Token 鉴权</div>
            <input id="st-jf-key" v-model="settings.jellyfin.api_key" type="text" class="ms-input mt-1" />
          </div>
        </div>
      </section>

      <section class="ms-card p-5 space-y-4">
        <div class="flex items-center justify-between">
          <h2 class="text-base font-bold">Navidrome 音乐服务器联动</h2>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] px-3 py-1.5 text-xs hover:bg-[var(--surface-muted)]"
            @click="testTarget('navidrome')"
          >
            <CheckCircle2 class="h-3.5 w-3.5" />
            <span>测试 Navidrome</span>
          </button>
        </div>
        <div
          v-if="testResults.navidrome"
          class="text-xs"
          :class="testResults.navidrome.ok ? 'text-emerald-500' : 'text-rose-500'"
        >
          {{ testResults.navidrome.detail }}
        </div>
        <div class="grid grid-cols-1 gap-4 md:grid-cols-3">
          <div>
            <label for="st-nv-url" class="block text-xs font-semibold">Navidrome 服务地址</label>
            <div class="text-[11px] text-[var(--text-secondary)]">例如 http://192.168.1.100:4533</div>
            <input id="st-nv-url" v-model="settings.navidrome.url" type="url" class="ms-input mt-1" />
          </div>
          <div>
            <label for="st-nv-user" class="block text-xs font-semibold">Navidrome 用户名</label>
            <input id="st-nv-user" v-model="settings.navidrome.username" type="text" class="ms-input mt-1" />
          </div>
          <div>
            <label for="st-nv-pass" class="block text-xs font-semibold">Navidrome 密码</label>
            <div class="text-[11px] text-[var(--text-secondary)]">采用 Subsonic 加盐 MD5 认证</div>
            <input id="st-nv-pass" v-model="settings.navidrome.password" type="text" class="ms-input mt-1" />
          </div>
        </div>
        <label class="inline-flex items-center gap-2 text-xs font-medium">
          <input v-model="settings.navidrome.refresh_after_sync" type="checkbox" />
          <span>音乐入库后自动触发 Navidrome /rest/startScan 增量扫描</span>
        </label>
      </section>

      <section class="ms-card p-5 space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 class="text-base font-bold">音乐刮削与省空间安全模式 (Music)</h2>
            <div class="text-[11px] text-[var(--text-secondary)]">
              仅操作 link/music/，开启省空间模式后跳过无 Padding 的 FLAC 重写并强制 Btrfs reflink 隔离 PT 硬链接
            </div>
          </div>
        </div>
        <div class="grid grid-cols-2 gap-3 text-xs sm:grid-cols-3 md:grid-cols-4">
          <label class="flex items-center gap-2">
            <input v-model="settings.music.enabled" type="checkbox" />
            <span>启用音乐库发现</span>
          </label>
          <label class="flex items-center gap-2">
            <input v-model="settings.music.space_saving" type="checkbox" />
            <span>省空间安全模式</span>
          </label>
          <label class="flex items-center gap-2">
            <input v-model="settings.music.write_tags" type="checkbox" />
            <span>写入音频内嵌标签</span>
          </label>
          <label class="flex items-center gap-2">
            <input v-model="settings.music.bilingual_artists" type="checkbox" />
            <span>双语歌手名 (原语+中文)</span>
          </label>
          <label class="flex items-center gap-2">
            <input v-model="settings.music.fetch_lyrics" type="checkbox" />
            <span>自动获取双语 .lrc 歌词</span>
          </label>
          <label class="flex items-center gap-2">
            <input v-model="settings.music.require_reflink" type="checkbox" />
            <span>强制 Btrfs CoW Reflink</span>
          </label>
          <label class="flex items-center gap-2">
            <input v-model="settings.music.force_dirty_rewrite" type="checkbox" />
            <span>允许有限修复 Dirty 专辑</span>
          </label>
          <label class="flex items-center gap-2">
            <input v-model="settings.music.fetch_artist_art" type="checkbox" />
            <span>自动获取艺人头像 (artist.jpg)</span>
          </label>
          <label class="flex items-center gap-2">
            <input v-model="settings.music.resolve_artist_mbid" type="checkbox" />
            <span>按 MusicBrainz ID 统一防分裂</span>
          </label>
          <label class="flex items-center gap-2">
            <input v-model="settings.music.split_multi_artists" type="checkbox" />
            <span>自动拆分合唱/feat. 多艺人</span>
          </label>
        </div>
        <div class="grid grid-cols-1 gap-4 md:grid-cols-2">
          <div>
            <label for="st-music-free" class="block text-xs font-semibold">单盘最小剩余空间阈值 (GiB)</label>
            <input
              id="st-music-free"
              v-model.number="settings.music.min_free_gb"
              type="number"
              min="0"
              step="10"
              class="ms-input mt-1"
            />
          </div>
          <div>
            <label for="st-music-budget" class="block text-xs font-semibold">Dirty 专辑重写配额上限 (GiB)</label>
            <input
              id="st-music-budget"
              v-model.number="settings.music.max_dirty_rewrite_gb"
              type="number"
              min="0"
              step="1"
              class="ms-input mt-1"
            />
          </div>
        </div>
      </section>

      <section class="ms-card p-5 space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <label class="flex items-center gap-2 text-base font-bold">
            <input v-model="settings.llm.enabled" type="checkbox" />
            <span>可选 LLM 疑难文件名兜底解析</span>
          </label>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] px-3 py-1.5 text-xs hover:bg-[var(--surface-muted)]"
            @click="testTarget('llm')"
          >
            <CheckCircle2 class="h-3.5 w-3.5" />
            <span>测试 LLM 接口</span>
          </button>
        </div>
        <div v-if="testResults.llm" class="text-xs" :class="testResults.llm.ok ? 'text-emerald-500' : 'text-rose-500'">
          {{ testResults.llm.detail }}
        </div>
        <div class="grid grid-cols-1 gap-4 md:grid-cols-4">
          <div>
            <label for="st-llm-provider" class="block text-xs font-semibold">接口协议</label>
            <div class="text-[11px] text-[var(--text-secondary)]">Gemini 原生自动使用 x-goog-api-key</div>
            <select
              id="st-llm-provider"
              v-model="settings.llm.provider"
              class="ms-input mt-1"
              @change="onLlmProviderChange"
            >
              <option value="openai_compatible">OpenAI 兼容接口</option>
              <option value="gemini">Google Gemini 原生</option>
            </select>
          </div>
          <div>
            <label for="st-llm-url" class="block text-xs font-semibold">API Base URL</label>
            <div class="text-[11px] text-[var(--text-secondary)]">Gemini 原生填 .../v1beta</div>
            <input id="st-llm-url" v-model="settings.llm.base_url" type="url" class="ms-input mt-1" />
          </div>
          <div>
            <label for="st-llm-model" class="block text-xs font-semibold">模型名称</label>
            <div class="text-[11px] text-[var(--text-secondary)]">如 gemini-2.5-flash 或 gpt-4o-mini</div>
            <input id="st-llm-model" v-model="settings.llm.model" type="text" class="ms-input mt-1" />
          </div>
          <div>
            <label for="st-llm-key" class="block text-xs font-semibold">LLM API Key</label>
            <div class="text-[11px] text-[var(--text-secondary)]">保留 *** 掩码将沿用原密钥</div>
            <input id="st-llm-key" v-model="settings.llm.api_key" type="text" class="ms-input mt-1" />
          </div>
        </div>
      </section>
    </form>

    <section class="ms-card p-5 space-y-4">
      <div class="flex items-center gap-2">
        <DatabaseZap class="h-5 w-5 text-indigo-400" />
        <h2 class="text-base font-bold">NAS 存量硬链接与缓存零重刮迁移向导</h2>
      </div>
      <p class="text-sm text-[var(--text-secondary)]">
        通过比对源目录与 /mnt/hc620*/link/{bd,concerts,mv} 的物理 inode (st_dev, st_ino) 及旧 NFO，直接接管已有媒体记录，无需重新下载或刮削。
      </p>
      <div class="flex flex-wrap items-end gap-3">
        <div class="min-w-72 flex-1">
          <label for="nas-cache" class="block text-xs font-semibold">旧版 mv_metadata_cache.json 路径 (可选)</label>
          <input
            id="nas-cache"
            v-model="nasCachePath"
            type="text"
            placeholder="/mnt/hc620/mv_metadata_cache.json"
            class="ms-input mt-1"
          />
        </div>
        <button
          type="button"
          class="rounded-lg border border-[var(--border-subtle)] px-3.5 py-2 text-sm font-medium hover:bg-[var(--surface-muted)]"
          @click="store.runImportNas({ cache_json_path: nasCachePath || null, dry_run: true })"
        >
          试跑检测 (Dry-Run)
        </button>
        <button
          type="button"
          class="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-500"
          @click="store.runImportNas({ cache_json_path: nasCachePath || null, dry_run: false })"
        >
          执行 Inode 迁移导入
        </button>
      </div>
    </section>

    <LogConsole />
  </div>
</template>
