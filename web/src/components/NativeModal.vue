<script setup lang="ts">
import { computed, useId, watch } from 'vue'
import { X } from 'lucide-vue-next'
import { ref } from 'vue'

const props = defineProps<{
  open: boolean
  title: string
}>()

const emit = defineEmits<{
  close: []
}>()

const dlgRef = ref<HTMLDialogElement | null>(null)
const titleId = useId()
const dialogAttrs: Record<string, string> = { closedby: 'any' }

watch(
  () => props.open,
  (isOpen) => {
    const dlg = dlgRef.value
    if (!dlg) return
    if (isOpen && !dlg.open) {
      dlg.showModal()
    } else if (!isOpen && dlg.open) {
      dlg.close()
    }
  },
  { flush: 'post', immediate: true },
)

function onNativeClose() {
  if (dlgRef.value) {
    dlgRef.value.returnValue = ''
  }
  emit('close')
}

function onBackdropClick(evt: MouseEvent) {
  const dlg = dlgRef.value
  if (!dlg || 'closedBy' in HTMLDialogElement.prototype) return
  if (evt.target !== dlg || (evt.clientX === 0 && evt.clientY === 0)) return
  const rect = dlg.getBoundingClientRect()
  const outside =
    evt.clientX < rect.left ||
    evt.clientX > rect.right ||
    evt.clientY < rect.top ||
    evt.clientY > rect.bottom
  if (outside) {
    dlg.close()
  }
}

const bodyHasContent = computed(() => Boolean(props.title))
</script>

<template>
  <dialog
    ref="dlgRef"
    v-bind="dialogAttrs"
    class="ms-dialog"
    :aria-labelledby="bodyHasContent ? titleId : undefined"
    @click="onBackdropClick"
    @close="onNativeClose"
  >
    <header
      class="flex items-center justify-between gap-4 border-b border-[var(--border-subtle)] px-5 py-3.5"
    >
      <h3 :id="titleId" class="text-base font-semibold text-[var(--text-primary)]">
        {{ title }}
      </h3>
      <button
        type="button"
        class="rounded-md p-1.5 text-[var(--text-secondary)] hover:bg-[var(--surface-muted)]"
        aria-label="关闭"
        @click="dlgRef?.close()"
      >
        <X class="h-4 w-4" />
      </button>
    </header>
    <div class="overflow-y-auto px-5 py-4">
      <slot />
    </div>
  </dialog>
</template>
