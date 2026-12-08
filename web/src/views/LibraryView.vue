<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Code2, Edit3, Lock, Search } from 'lucide-vue-next'
import { api, type MediaItemDetail, type MediaItemSummary } from '../api/client'
import NativeModal from '../components/NativeModal.vue'

const router = useRouter()
const category = ref('')
const query = ref('')
const page = ref(1)
const pageSize = 30
const total = ref(0)
const rows = ref<MediaItemSummary[]>([])
const loading = ref(false)
const nfoDetail = ref<MediaItemDetail | null>(null)
const modalOpen = ref(false)

async function loadLibrary() {
  loading.value = true
  try {
    const res = await api.listItems({
      status: 'synced',
      category: category.value || undefined,
      q: query.value.trim() || undefined,
      page: page.value,
      page_size: pageSize,
    })
    rows.value = res.items
    total.value = res.total
  } finally {
    loading.value = false
  }
}

async function openNfo(id: number) {
  nfoDetail.value = await api.getItemDetail(id)
  modalOpen.value = true
}

function goEdit(id: number) {
  void router.push({ path: '/review', query: { id: String(id) } })
}

onMounted(() => {
  void loadLibrary()
})
</script>

<template>
  <div class="space-y-4">
    <section class="flex flex-wrap items-center justify-between gap-3">
      <h1 id="library-heading" class="text-xl font-bold">已入库媒体库 ({{ total }})</h1>
      <div class="flex flex-wrap items-center gap-2">
        <select
          v-model="category"
          aria-label="筛选分类"
          class="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3 py-2 text-sm"
          @change="page = 1; loadLibrary()"
        >
          <option value="">全部分类</option>
          <option value="bd">BD 原盘</option>
          <option value="concerts">演唱会</option>
          <option value="mv">MV</option>
          <option value="music">音乐</option>
        </select>
        <div class="flex items-center gap-1.5">
          <input
            v-model="query"
            type="search"
            placeholder="搜索标题、艺人或路径..."
            class="ms-input w-64"
            @keyup.enter="page = 1; loadLibrary()"
          />
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-2 text-sm font-medium text-white hover:bg-indigo-500"
            @click="page = 1; loadLibrary()"
          >
            <Search class="h-4 w-4" />
            <span>查询</span>
          </button>
        </div>
      </div>
    </section>

    <div tabindex="0" role="region" aria-labelledby="library-heading" class="table-wrapper">
      <table class="responsive-table">
        <thead>
          <tr>
            <th>ID</th>
            <th>分类</th>
            <th>标题 / 来源</th>
            <th>目标目录</th>
            <th>匹配源</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="loading">
            <td colspan="6" class="text-center text-[var(--text-secondary)]">加载中...</td>
          </tr>
          <tr v-else-if="!rows.length">
            <td colspan="6" class="text-center text-[var(--text-secondary)]">暂无已同步媒体</td>
          </tr>
          <tr v-for="item in rows" :key="item.id">
            <td data-label="ID">#{{ item.id }}</td>
            <td data-label="分类" class="uppercase font-semibold">{{ item.category }}</td>
            <td data-label="标题 / 来源">
              <div class="flex items-center gap-2.5">
                <img
                  v-if="item.artwork_url"
                  :src="item.artwork_url"
                  alt=""
                  class="h-10 w-8 rounded object-cover"
                />
                <div class="min-w-0">
                  <div class="font-semibold">
                    {{ (item.parsed_json?.title as string) || item.source_path.split(/[\\/]/).pop() }}
                  </div>
                  <div class="truncate text-xs text-[var(--text-secondary)]">
                    {{ ((item.parsed_json?.artists as string[]) || []).join(', ') || '—' }}
                  </div>
                </div>
              </div>
            </td>
            <td data-label="目标目录" class="font-mono text-xs break-all">{{ item.target_dir || '—' }}</td>
            <td data-label="匹配源">
              <span class="inline-flex items-center gap-1 rounded bg-[var(--surface-muted)] px-2 py-0.5 text-xs">
                <Lock class="h-3 w-3 text-emerald-400" />
                {{ item.matched_provider || 'manual' }}
              </span>
            </td>
            <td data-label="操作">
              <div class="flex items-center gap-1.5">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded border border-[var(--border-subtle)] px-2 py-1 text-xs hover:bg-[var(--surface-muted)]"
                  @click="openNfo(item.id)"
                >
                  <Code2 class="h-3.5 w-3.5" />
                  <span>NFO</span>
                </button>
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded border border-[var(--border-subtle)] px-2 py-1 text-xs hover:bg-[var(--surface-muted)]"
                  @click="goEdit(item.id)"
                >
                  <Edit3 class="h-3.5 w-3.5" />
                  <span>编辑</span>
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="flex items-center justify-end gap-2 text-sm">
      <button
        type="button"
        class="rounded border border-[var(--border-subtle)] px-3 py-1 disabled:opacity-40"
        :disabled="page <= 1"
        @click="page--; loadLibrary()"
      >
        上一页
      </button>
      <span>第 {{ page }} 页</span>
      <button
        type="button"
        class="rounded border border-[var(--border-subtle)] px-3 py-1 disabled:opacity-40"
        :disabled="page * pageSize >= total"
        @click="page++; loadLibrary()"
      >
        下一页
      </button>
    </div>

    <NativeModal :open="modalOpen" title="媒体 NFO XML 内容" @close="modalOpen = false">
      <pre class="overflow-x-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-200">{{
        nfoDetail?.nfo_preview
      }}</pre>
    </NativeModal>
  </div>
</template>
