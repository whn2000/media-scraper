<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { Plus, Trash2 } from 'lucide-vue-next'
import { api, type ArtistAlias, type ManualOverride } from '../api/client'
import { useAppStore } from '../stores/app'

const store = useAppStore()
const aliases = ref<ArtistAlias[]>([])
const overrides = ref<ManualOverride[]>([])
const showInvalid = ref(false)

const aliasForm = reactive({
  alias: '',
  canonical_name: '',
  note: '',
})

async function reloadAll() {
  const [a, o] = await Promise.all([api.listAliases(), api.listOverrides()])
  aliases.value = a
  overrides.value = o
}

async function addAlias(evt: Event) {
  const formEl = evt.target as HTMLFormElement
  if (!formEl.checkValidity()) {
    showInvalid.value = true
    return
  }
  await api.upsertAlias({
    alias: aliasForm.alias.trim(),
    canonical_name: aliasForm.canonical_name.trim(),
    note: aliasForm.note.trim() || undefined,
  })
  aliasForm.alias = ''
  aliasForm.canonical_name = ''
  aliasForm.note = ''
  showInvalid.value = false
  store.notify('success', '艺人别名已保存')
  await reloadAll()
}

async function removeAlias(id: number) {
  await api.deleteAlias(id)
  store.notify('success', '已删除艺人别名')
  await reloadAll()
}

async function removeOverride(sourceKey: string) {
  await api.deleteOverride(sourceKey)
  store.notify('success', '已清除人工覆写规则')
  await reloadAll()
}

onMounted(() => {
  void reloadAll()
})
</script>

<template>
  <div class="space-y-6">
    <section class="ms-card p-5 space-y-4">
      <h1 id="alias-heading" class="text-lg font-bold">艺人别名规范字典 (Artist Aliases)</h1>
      <form class="grid grid-cols-1 gap-3 sm:grid-cols-4 items-start" novalidate @submit.prevent="addAlias">
        <div>
          <label for="al-from" class="block text-xs font-semibold">原始/常见写法 *</label>
          <div class="text-[11px] text-[var(--text-secondary)]">例如 KAF、Rime</div>
          <input
            id="al-from"
            v-model="aliasForm.alias"
            type="text"
            required
            class="ms-input mt-1"
            :class="{ 'user-invalid-fallback': showInvalid && !aliasForm.alias.trim() }"
          />
          <div class="field-error">请输入别名</div>
        </div>
        <div>
          <label for="al-to" class="block text-xs font-semibold">规范艺人名称 *</label>
          <div class="text-[11px] text-[var(--text-secondary)]">例如 花譜、理芽</div>
          <input
            id="al-to"
            v-model="aliasForm.canonical_name"
            type="text"
            required
            class="ms-input mt-1"
            :class="{ 'user-invalid-fallback': showInvalid && !aliasForm.canonical_name.trim() }"
          />
          <div class="field-error">请输入规范名称</div>
        </div>
        <div>
          <label for="al-note" class="block text-xs font-semibold">备注 (可选)</label>
          <div class="text-[11px] text-[var(--text-secondary)]">所属社团或说明</div>
          <input id="al-note" v-model="aliasForm.note" type="text" class="ms-input mt-1" />
        </div>
        <div class="sm:pt-8">
          <button
            type="submit"
            class="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-sm font-semibold text-white hover:bg-indigo-500"
          >
            <Plus class="h-4 w-4" />
            <span>添加/更新映射</span>
          </button>
        </div>
      </form>

      <div tabindex="0" role="region" aria-labelledby="alias-heading" class="table-wrapper">
        <table class="responsive-table">
          <thead>
            <tr>
              <th>别名</th>
              <th>规范名称</th>
              <th>备注</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!aliases.length">
              <td colspan="4" class="text-center text-[var(--text-secondary)]">暂无别名规则</td>
            </tr>
            <tr v-for="al in aliases" :key="al.id">
              <td data-label="别名" class="font-semibold">{{ al.alias }}</td>
              <td data-label="规范名称">{{ al.canonical_name }}</td>
              <td data-label="备注" class="text-[var(--text-secondary)]">{{ al.note || '—' }}</td>
              <td data-label="操作">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded border border-rose-500/40 px-2 py-1 text-xs text-rose-500 hover:bg-rose-500/10"
                  @click="removeAlias(al.id)"
                >
                  <Trash2 class="h-3.5 w-3.5" />
                  <span>删除</span>
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="ms-card p-5 space-y-3">
      <h2 id="override-heading" class="text-lg font-bold">持久人工覆写与忽略规则 ({{ overrides.length }})</h2>
      <div tabindex="0" role="region" aria-labelledby="override-heading" class="table-wrapper">
        <table class="responsive-table">
          <thead>
            <tr>
              <th>Source Key</th>
              <th>动作</th>
              <th>分类</th>
              <th>覆写标题</th>
              <th>更新时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!overrides.length">
              <td colspan="6" class="text-center text-[var(--text-secondary)]">暂无覆写记录</td>
            </tr>
            <tr v-for="ov in overrides" :key="ov.source_key">
              <td data-label="Source Key" class="font-mono text-xs break-all">{{ ov.source_key }}</td>
              <td data-label="动作">{{ ov.action }}</td>
              <td data-label="分类" class="uppercase">{{ ov.category }}</td>
              <td data-label="覆写标题">{{ ov.title || '—' }}</td>
              <td data-label="更新时间" class="text-xs text-[var(--text-secondary)]">{{ ov.updated_at }}</td>
              <td data-label="操作">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded border border-rose-500/40 px-2 py-1 text-xs text-rose-500 hover:bg-rose-500/10"
                  @click="removeOverride(ov.source_key)"
                >
                  <Trash2 class="h-3.5 w-3.5" />
                  <span>删除</span>
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>
