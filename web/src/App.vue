<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { RouterLink, RouterView } from 'vue-router'
import {
  BookOpen,
  ClipboardCheck,
  LayoutDashboard,
  Moon,
  Settings,
  SlidersHorizontal,
  Sun,
  Monitor,
} from 'lucide-vue-next'
import { useAppStore, type ThemeMode } from './stores/app'

const store = useAppStore()

onMounted(() => {
  void store.refreshOverview()
})

const pendingReviewCount = computed(() => store.stats?.by_status?.needs_review ?? 0)

function cycleTheme() {
  const order: ThemeMode[] = ['auto', 'light', 'dark']
  const next = order[(order.indexOf(store.themeMode) + 1) % order.length]
  store.applyTheme(next)
}

const themeLabel = computed(() =>
  store.themeMode === 'auto' ? '跟随系统' : store.themeMode === 'dark' ? '深色' : '浅色',
)
</script>

<template>
  <div class="min-h-screen flex flex-col">
    <header
      class="sticky top-0 z-20 border-b border-[var(--border-subtle)] bg-[var(--surface-card)]/90 backdrop-blur"
    >
      <div class="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3">
        <div class="flex items-center gap-2.5">
          <img
            src="/icon.png"
            alt="Media Scraper"
            width="32"
            height="32"
            class="h-8 w-8 rounded-lg shadow-sm"
          />
          <div>
            <div class="text-sm font-bold tracking-tight">Media Scraper</div>
            <div class="text-xs text-[var(--text-secondary)]">BD原盘 · 演唱会 · MV · 音乐 刮削工作台</div>
          </div>
        </div>

        <nav class="flex flex-wrap items-center gap-1.5 text-sm">
          <RouterLink
            to="/"
            class="flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition hover:bg-[var(--surface-muted)]"
            active-class="bg-[var(--accent-soft)] text-[var(--accent)]"
          >
            <LayoutDashboard class="h-4 w-4" />
            <span>总览</span>
          </RouterLink>
          <RouterLink
            to="/review"
            class="flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition hover:bg-[var(--surface-muted)]"
            active-class="bg-[var(--accent-soft)] text-[var(--accent)]"
          >
            <ClipboardCheck class="h-4 w-4" />
            <span>待审核</span>
            <span
              v-if="pendingReviewCount > 0"
              class="rounded-full bg-amber-500 px-1.5 py-0.5 text-[11px] font-bold text-slate-950"
            >
              {{ pendingReviewCount }}
            </span>
          </RouterLink>
          <RouterLink
            to="/library"
            class="flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition hover:bg-[var(--surface-muted)]"
            active-class="bg-[var(--accent-soft)] text-[var(--accent)]"
          >
            <BookOpen class="h-4 w-4" />
            <span>媒体库</span>
          </RouterLink>
          <RouterLink
            to="/rules"
            class="flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition hover:bg-[var(--surface-muted)]"
            active-class="bg-[var(--accent-soft)] text-[var(--accent)]"
          >
            <SlidersHorizontal class="h-4 w-4" />
            <span>艺人别名与规则</span>
          </RouterLink>
          <RouterLink
            to="/settings"
            class="flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition hover:bg-[var(--surface-muted)]"
            active-class="bg-[var(--accent-soft)] text-[var(--accent)]"
          >
            <Settings class="h-4 w-4" />
            <span>设置与迁移</span>
          </RouterLink>
        </nav>

        <div class="flex items-center gap-2">
          <button
            type="button"
            class="flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] px-2.5 py-1.5 text-xs font-medium hover:bg-[var(--surface-muted)]"
            @click="cycleTheme"
          >
            <Monitor v-if="store.themeMode === 'auto'" class="h-3.5 w-3.5" />
            <Sun v-else-if="store.themeMode === 'light'" class="h-3.5 w-3.5" />
            <Moon v-else class="h-3.5 w-3.5" />
            <span>{{ themeLabel }}</span>
          </button>
        </div>
      </div>
    </header>

    <main class="mx-auto w-full max-w-7xl flex-1 px-4 py-5">
      <div
        v-if="store.toast"
        class="mb-4 rounded-lg border px-4 py-2.5 text-sm font-medium"
        :class="
          store.toast.kind === 'error'
            ? 'border-rose-500/40 bg-rose-500/10 text-rose-500'
            : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-500'
        "
      >
        {{ store.toast.message }}
      </div>
      <RouterView />
    </main>
  </div>
</template>
