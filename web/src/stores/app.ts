import { defineStore } from 'pinia'
import { ref } from 'vue'
import {
  api,
  subscribeJobEvents,
  type HealthStatus,
  type JobLogEntry,
  type JobRecord,
  type MediaCategory,
  type StatsSummary,
} from '../api/client'

export type ThemeMode = 'auto' | 'light' | 'dark'

export const useAppStore = defineStore('app', () => {
  const health = ref<HealthStatus | null>(null)
  const stats = ref<StatsSummary | null>(null)
  const recentJobs = ref<JobRecord[]>([])
  const activeJob = ref<JobRecord | null>(null)
  const jobLogs = ref<JobLogEntry[]>([])
  const consoleOpen = ref(false)
  const busyAction = ref<string | null>(null)
  const toast = ref<{ kind: 'success' | 'error'; message: string } | null>(null)
  const themeMode = ref<ThemeMode>(
    (typeof localStorage !== 'undefined' && (localStorage.getItem('ms-theme') as ThemeMode)) || 'auto',
  )

  let activeSource: EventSource | null = null

  function notify(kind: 'success' | 'error', message: string) {
    toast.value = { kind, message }
    setTimeout(() => {
      if (toast.value?.message === message) {
        toast.value = null
      }
    }, 4500)
  }

  function applyTheme(mode: ThemeMode) {
    themeMode.value = mode
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem('ms-theme', mode)
    }
    if (typeof document !== 'undefined') {
      if (mode === 'auto') {
        document.documentElement.removeAttribute('data-theme')
      } else {
        document.documentElement.setAttribute('data-theme', mode)
      }
    }
  }

  async function refreshOverview() {
    const [h, s, jobs] = await Promise.all([api.getHealth(), api.getStats(), api.listJobs(15)])
    health.value = h
    stats.value = s
    recentJobs.value = jobs
  }

  function attachJobStream(job: JobRecord) {
    activeSource?.close()
    activeJob.value = job
    jobLogs.value = []
    consoleOpen.value = true
    activeSource = subscribeJobEvents(
      job.id,
      (entry) => {
        jobLogs.value.push(entry)
      },
      async (done) => {
        if (activeJob.value && activeJob.value.id === job.id) {
          activeJob.value = {
            ...activeJob.value,
            status: done.status as JobRecord['status'],
            summary_json: done.summary,
          }
        }
        await refreshOverview()
      },
    )
  }

  async function runScan(categories?: MediaCategory[]) {
    busyAction.value = 'scan'
    try {
      const job = await api.triggerScan(categories)
      attachJobStream(job)
      notify('success', '扫描与匹配已完成')
      return job
    } catch (err) {
      notify('error', (err as Error).message)
      throw err
    } finally {
      busyAction.value = null
    }
  }

  async function runSync(dryRun: boolean, categories?: MediaCategory[]) {
    busyAction.value = dryRun ? 'dry_run' : 'sync'
    try {
      const job = await api.triggerSync({ dry_run: dryRun, categories })
      attachJobStream(job)
      notify('success', dryRun ? '试跑预览生成完成' : '硬链接与 NFO 同步完成')
      return job
    } catch (err) {
      notify('error', (err as Error).message)
      throw err
    } finally {
      busyAction.value = null
    }
  }

  async function runImportNas(payload: { cache_json_path?: string | null; dry_run: boolean }) {
    busyAction.value = 'import_nas'
    try {
      const job = await api.triggerImportNas(payload)
      attachJobStream(job)
      notify('success', payload.dry_run ? 'NAS 迁移试跑完成' : 'NAS 迁移导入完成')
      return job
    } catch (err) {
      notify('error', (err as Error).message)
      throw err
    } finally {
      busyAction.value = null
    }
  }

  return {
    health,
    stats,
    recentJobs,
    activeJob,
    jobLogs,
    consoleOpen,
    busyAction,
    toast,
    themeMode,
    notify,
    applyTheme,
    refreshOverview,
    attachJobStream,
    runScan,
    runSync,
    runImportNas,
  }
})
