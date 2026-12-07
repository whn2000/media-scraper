<script setup lang="ts">
import { ChevronDown, ChevronUp, Terminal } from 'lucide-vue-next'
import { useAppStore } from '../stores/app'

const store = useAppStore()
</script>

<template>
  <section class="ms-card overflow-hidden">
    <header
      class="flex cursor-pointer items-center justify-between px-4 py-3 hover:bg-[var(--surface-muted)]"
      @click="store.consoleOpen = !store.consoleOpen"
    >
      <div class="flex items-center gap-2 text-sm font-semibold">
        <Terminal class="h-4 w-4 text-[var(--accent)]" />
        <span>实时任务日志控制台</span>
        <span
          v-if="store.activeJob"
          class="rounded-full px-2 py-0.5 text-xs font-medium"
          :class="
            store.activeJob.status === 'completed'
              ? 'bg-emerald-500/15 text-emerald-500'
              : store.activeJob.status === 'failed'
                ? 'bg-rose-500/15 text-rose-500'
                : 'bg-indigo-500/15 text-indigo-400'
          "
        >
          #{{ store.activeJob.id }} · {{ store.activeJob.job_type }} · {{ store.activeJob.status }}
        </span>
      </div>
      <div class="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
        <span>{{ store.jobLogs.length }} 条日志</span>
        <ChevronUp v-if="store.consoleOpen" class="h-4 w-4" />
        <ChevronDown v-else class="h-4 w-4" />
      </div>
    </header>
    <div
      v-if="store.consoleOpen"
      class="max-h-72 overflow-y-auto border-t border-[var(--border-subtle)] bg-slate-950 p-3 font-mono text-xs text-slate-200"
    >
      <div v-if="!store.jobLogs.length" class="text-slate-400">
        等待任务执行输出...
      </div>
      <div
        v-for="(line, idx) in store.jobLogs"
        :key="idx"
        class="leading-relaxed whitespace-pre-wrap"
        :class="{
          'text-rose-400': line.level === 'ERROR',
          'text-amber-300': line.level === 'WARN' || line.level === 'WARNING',
          'text-slate-200': line.level === 'INFO',
        }"
      >
        <span class="mr-2 opacity-60">[{{ line.level }}]</span>{{ line.message }}
      </div>
    </div>
  </section>
</template>
