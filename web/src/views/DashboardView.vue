<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import {
  AlertTriangle,
  CheckCircle2,
  Disc3,
  Film,
  Headphones,
  Music,
  Play,
  RefreshCw,
  ShieldCheck,
  Sparkles,
} from 'lucide-vue-next'
import LogConsole from '../components/LogConsole.vue'
import { useAppStore } from '../stores/app'

const store = useAppStore()
const selectedCategory = ref<'' | 'bd' | 'concerts' | 'mv' | 'music'>('')

const pendingReview = computed(() => store.stats?.by_status?.needs_review ?? 0)
const syncedCount = computed(() => store.stats?.by_status?.synced ?? 0)
const badNlinkCount = computed(() => store.stats?.bad_nlink?.bad_nlink ?? 0)
const totalHardlinks = computed(() => store.stats?.bad_nlink?.total_files ?? 0)

interface SyncPlanRow {
  item_id: number
  category: string
  target_dir: string
  links_to_create: number
  nfo_changed: boolean
  artwork_action: string
}

const dryRunPlans = computed<SyncPlanRow[]>(() => {
  const summary = store.activeJob?.summary_json
  if (!summary || !Array.isArray(summary.plans)) return []
  return summary.plans as SyncPlanRow[]
})

function catsArg() {
  return selectedCategory.value ? [selectedCategory.value] : undefined
}
</script>

<template>
  <div class="space-y-5">
    <section class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 class="text-xl font-bold">工作台总览</h1>
          <p class="text-sm text-[var(--text-secondary)]">
            管理多物理盘同盘硬链接、元信息匹配与 Jellyfin / Navidrome 媒体库刷新
          </p>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <select
            v-model="selectedCategory"
            aria-label="筛选分类范围"
            class="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3 py-2 text-sm"
          >
            <option value="">全部分类</option>
            <option value="bd">仅 BD 原盘</option>
            <option value="concerts">仅 演唱会</option>
            <option value="mv">仅 MV</option>
            <option value="music">仅 音乐</option>
          </select>

        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3.5 py-2 text-sm font-medium hover:bg-[var(--surface-muted)] disabled:opacity-50"
          :disabled="Boolean(store.busyAction)"
          @click="store.runScan(catsArg())"
        >
          <RefreshCw class="h-4 w-4" :class="{ 'animate-spin': store.busyAction === 'scan' }" />
          <span>扫描</span>
        </button>

        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3.5 py-2 text-sm font-medium hover:bg-[var(--surface-muted)] disabled:opacity-50"
          :disabled="Boolean(store.busyAction)"
          @click="store.runSync(true, catsArg())"
        >
          <Sparkles class="h-4 w-4" />
          <span>试跑预览 (Dry-Run)</span>
        </button>

        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
          :disabled="Boolean(store.busyAction)"
          @click="store.runSync(false, catsArg())"
        >
          <Play class="h-4 w-4" />
          <span>立即同步入库</span>
        </button>
      </div>
    </section>

    <section class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-6">
      <div class="ms-card p-4">
        <div class="flex items-center justify-between text-xs text-[var(--text-secondary)]">
          <span>BD 原盘</span>
          <Disc3 class="h-4 w-4 text-indigo-400" />
        </div>
        <div class="mt-2 text-2xl font-bold">{{ store.stats?.by_category?.bd ?? 0 }}</div>
      </div>

      <div class="ms-card p-4">
        <div class="flex items-center justify-between text-xs text-[var(--text-secondary)]">
          <span>演唱会</span>
          <Film class="h-4 w-4 text-sky-400" />
        </div>
        <div class="mt-2 text-2xl font-bold">{{ store.stats?.by_category?.concerts ?? 0 }}</div>
      </div>

      <div class="ms-card p-4">
        <div class="flex items-center justify-between text-xs text-[var(--text-secondary)]">
          <span>MV 单曲</span>
          <Music class="h-4 w-4 text-emerald-400" />
        </div>
        <div class="mt-2 text-2xl font-bold">{{ store.stats?.by_category?.mv ?? 0 }}</div>
      </div>

      <div class="ms-card p-4">
        <div class="flex items-center justify-between text-xs text-[var(--text-secondary)]">
          <span>音乐专辑</span>
          <Headphones class="h-4 w-4 text-violet-400" />
        </div>
        <div class="mt-2 text-2xl font-bold">{{ store.stats?.by_category?.music ?? 0 }}</div>
      </div>

      <RouterLink
        to="/review"
        class="ms-card p-4 transition hover:border-amber-500/60"
      >
        <div class="flex items-center justify-between text-xs text-[var(--text-secondary)]">
          <span>待人工审核</span>
          <AlertTriangle
            class="h-4 w-4"
            :class="pendingReview > 0 ? 'text-amber-400' : 'text-[var(--text-secondary)]'"
          />
        </div>
        <div class="mt-2 text-2xl font-bold">{{ pendingReview }}</div>
        <div class="mt-1 text-xs text-[var(--text-secondary)]">已同步: {{ syncedCount }}</div>
      </RouterLink>

      <div class="ms-card p-4">
        <div class="flex items-center justify-between text-xs text-[var(--text-secondary)]">
          <span>PT 做种硬链接安全</span>
          <ShieldCheck
            class="h-4 w-4"
            :class="badNlinkCount === 0 ? 'text-emerald-400' : 'text-rose-500'"
          />
        </div>
        <div
          class="mt-2 text-lg font-bold"
          :class="badNlinkCount === 0 ? 'text-emerald-500' : 'text-rose-500'"
        >
          {{ badNlinkCount === 0 ? 'bad_nlink == 0' : `异常 ${badNlinkCount} 个` }}
        </div>
        <div class="mt-1 text-xs text-[var(--text-secondary)]">已审计文件: {{ totalHardlinks }}</div>
      </div>
    </section>

    <section class="ms-card flex flex-wrap items-center gap-4 px-4 py-3 text-sm">
      <div class="flex items-center gap-1.5">
        <CheckCircle2
          class="h-4 w-4"
          :class="store.health?.ffmpeg_available ? 'text-emerald-500' : 'text-amber-500'"
        />
        <span>FFmpeg: {{ store.health?.ffmpeg_available ? '可用' : '不可用' }}</span>
      </div>
      <div class="flex items-center gap-1.5">
        <CheckCircle2
          class="h-4 w-4"
          :class="
            store.health?.jellyfin_ok === true
              ? 'text-emerald-500'
              : store.health?.jellyfin_ok === false
                ? 'text-rose-500'
                : 'text-[var(--text-secondary)]'
          "
        />
        <span>
          Jellyfin:
          {{
            store.health?.jellyfin_ok === true
              ? `已连接 (${store.health.jellyfin_version ?? '12.4+'})`
              : store.health?.jellyfin_ok === false
                ? `异常 (${store.health.jellyfin_error ?? '连接失败'})`
                : '未配置'
          }}
        </span>
      </div>
      <div class="flex items-center gap-1.5">
        <CheckCircle2
          class="h-4 w-4"
          :class="
            store.health?.navidrome_ok === true
              ? 'text-emerald-500'
              : store.health?.navidrome_ok === false
                ? 'text-rose-500'
                : 'text-[var(--text-secondary)]'
          "
        />
        <span>
          Navidrome:
          {{
            store.health?.navidrome_ok === true
              ? `已连接 (${store.health.navidrome_version ?? 'OK'})`
              : store.health?.navidrome_ok === false
                ? `异常 (${store.health.navidrome_error ?? '连接失败'})`
                : '未配置'
          }}
        </span>
      </div>
    </section>

    <section v-if="dryRunPlans.length" class="space-y-2">
      <h2 id="dry-run-heading" class="text-sm font-semibold">
        同步变更计划明细 ({{ store.activeJob?.dry_run ? 'Dry-Run 预览' : '已执行' }})
      </h2>
      <div tabindex="0" role="region" aria-labelledby="dry-run-heading" class="table-wrapper">
        <table class="responsive-table">
          <thead>
            <tr>
              <th>Item ID</th>
              <th>分类</th>
              <th>目标目录</th>
              <th>新增硬链接数</th>
              <th>NFO 变更</th>
              <th>海报策略</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="plan in dryRunPlans" :key="plan.item_id">
              <td data-label="Item ID">#{{ plan.item_id }}</td>
              <td data-label="分类">{{ plan.category }}</td>
              <td data-label="目标目录" class="font-mono text-xs break-all">{{ plan.target_dir }}</td>
              <td data-label="新增硬链接数">{{ plan.links_to_create }}</td>
              <td data-label="NFO 变更">{{ plan.nfo_changed ? '写入/更新' : '保持不变' }}</td>
              <td data-label="海报策略">{{ plan.artwork_action }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="space-y-2">
      <h2 id="recent-jobs-heading" class="text-sm font-semibold">最近任务历史</h2>
      <div tabindex="0" role="region" aria-labelledby="recent-jobs-heading" class="table-wrapper">
        <table class="responsive-table">
          <thead>
            <tr>
              <th>任务 ID</th>
              <th>类型</th>
              <th>模式</th>
              <th>状态</th>
              <th>开始时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!store.recentJobs.length">
              <td colspan="6" class="text-center text-[var(--text-secondary)]">暂无执行记录</td>
            </tr>
            <tr v-for="job in store.recentJobs" :key="job.id">
              <td data-label="任务 ID">#{{ job.id }}</td>
              <td data-label="类型">{{ job.job_type }}</td>
              <td data-label="模式">{{ job.dry_run ? 'Dry-Run' : '正式写入' }}</td>
              <td data-label="状态">{{ job.status }}</td>
              <td data-label="开始时间" class="text-xs text-[var(--text-secondary)]">{{ job.started_at }}</td>
              <td data-label="操作">
                <button
                  type="button"
                  class="rounded border border-[var(--border-subtle)] px-2.5 py-1 text-xs hover:bg-[var(--surface-muted)]"
                  @click="store.attachJobStream(job)"
                >
                  查看日志
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <LogConsole />
  </div>
</template>
