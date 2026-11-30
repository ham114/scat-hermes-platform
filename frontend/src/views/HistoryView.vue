<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import {
  listConversationThreads,
  loadConversationPage,
  renameHistoryThread,
  deleteHistoryThreads,
  type HistoryThread,
  type HistoryTurn,
} from '@/api/workspace'
import WorkspaceIcon from '@/components/WorkspaceIcon.vue'
import { memoryRequest } from '@/api/memory'
import {
  hiddenConversations,
  hasRestorableConversations,
  removeBrowserConversations,
  restoreHiddenConversations,
  historyRemovedEvent,
  historyStorageChanged,
} from '@/lib/conversationHistory'
const hidden = ref(hiddenConversations())
const canRestore = ref(hasRestorableConversations())
const checked = ref<string[]>([])
const removing = ref(false)
const deleteIds = ref<string[]>([])
const deleteScope = ref('browser')
const clearMemory = ref(false)
const notice = ref('')
const visibleThreads = computed(() =>
  threads.value.filter((t) => !hidden.value.includes(t.thread_id)),
)
const threads = ref<HistoryThread[]>([]),
  turns = ref<HistoryTurn[]>([])
const selected = ref(''),
  threadCursor = ref<string | null>(null),
  turnCursor = ref<string | null>(null)
const loading = ref(false),
  reading = ref(false),
  error = ref(''),
  editing = ref(false),
  title = ref(''),
  saving = ref(false)
const readonly = import.meta.env.VITE_WORKSPACE_READONLY === '1'
let generation = 0,
  listGeneration = 0,
  alive = true
let controller: AbortController | undefined
const date = (time: number) =>
  new Date(time * 1000).toLocaleString('zh-CN', {
    month: 'long',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
const labels: Record<string, string> = {
  completed: '已完成',
  failed: '执行失败',
  cancelled: '已停止',
  interrupted: '已中断',
  unavailable: '旧记录',
  admitting: '准入待确认',
  running: '运行中',
  queued: '排队中',
  started: '运行中',
}
async function refresh(more = false) {
  if (loading.value || removing.value) return
  const token = ++listGeneration
  loading.value = true
  error.value = ''
  try {
    const page = await listConversationThreads(more ? (threadCursor.value ?? undefined) : undefined)
    if (!alive || token !== listGeneration) return
    threads.value = more
      ? [
          ...threads.value,
          ...page.items.filter((x) => !threads.value.some((y) => y.thread_id === x.thread_id)),
        ]
      : page.items
    threadCursor.value = page.next_cursor
  } catch {
    if (alive && token === listGeneration) error.value = '历史会话暂时不可用。'
  } finally {
    if (alive && token === listGeneration) loading.value = false
  }
}
async function select(thread: string, more = false) {
  if (removing.value) return
  if (more && reading.value) return
  const token = ++generation
  controller?.abort()
  controller = new AbortController()
  if (!more) {
    selected.value = thread
    turns.value = []
    turnCursor.value = null
    editing.value = false
  }
  reading.value = true
  error.value = ''
  try {
    const page = await loadConversationPage(
      thread,
      more ? (turnCursor.value ?? undefined) : undefined,
      controller.signal,
    )
    if (!alive || token !== generation) return
    turns.value = more
      ? [...page.items.filter((x) => !turns.value.some((y) => y.id === x.id)), ...turns.value]
      : page.items
    turnCursor.value = page.next_cursor
  } catch {
    if (alive && token === generation) error.value = '会话暂时不可用，请重试读取。'
  } finally {
    if (alive && token === generation) reading.value = false
  }
}
function edit() {
  title.value = threads.value.find((x) => x.thread_id === selected.value)?.title ?? ''
  editing.value = true
}
async function rename() {
  if (readonly || saving.value || !title.value.trim()) return
  const thread = threads.value.find((x) => x.thread_id === selected.value)
  if (!thread) return
  const token = generation
  saving.value = true
  error.value = ''
  try {
    const updated = await renameHistoryThread(
      thread.thread_id,
      title.value,
      thread.title_revision ?? 0,
    )
    if (!alive || token !== generation) return
    Object.assign(thread, updated)
    editing.value = false
  } catch {
    if (alive && token === generation) error.value = '标题保存未确认，请刷新列表核对后重试。'
  } finally {
    if (alive) saving.value = false
  }
}
function syncHidden() {
  hidden.value = hiddenConversations()
  canRestore.value = hasRestorableConversations()
  checked.value = checked.value.filter((id) => !hidden.value.includes(id))
  if (hidden.value.includes(selected.value)) {
    generation++
    controller?.abort()
    selected.value = ''
    turns.value = []
    reading.value = false
    editing.value = false
  }
}
function onHistoryStorage(event: StorageEvent) {
  if (historyStorageChanged(event)) syncHidden()
}
function beginRemove(ids: string[]) {
  deleteIds.value = [...ids]
  deleteScope.value = 'browser'
  clearMemory.value = false
  notice.value = ''
}
async function removeSelected() {
  if (removing.value || !deleteIds.value.length) return
  removing.value = true
  error.value = ''
  const ids = [...deleteIds.value]
  let serverDeleted = false
  try {
    if (deleteScope.value === 'server') {
      await deleteHistoryThreads(ids)
      serverDeleted = true
      threads.value = threads.value.filter((t) => !ids.includes(t.thread_id))
      checked.value = checked.value.filter((id) => !ids.includes(id))
      if (ids.includes(selected.value)) {
        generation++
        controller?.abort()
        selected.value = ''
        turns.value = []
        reading.value = false
        editing.value = false
      }
    }
    removeBrowserConversations(ids, serverDeleted)
    syncHidden()
    notice.value = serverDeleted
      ? `已删除 ${ids.length} 个会话的浏览器缓存和服务端历史记录。`
      : `已在此浏览器隐藏 ${ids.length} 个会话，服务端记录仍保留。`
    deleteIds.value = []
    if (serverDeleted && clearMemory.value) {
      try {
        await memoryRequest('', 'DELETE')
        notice.value += ' 全部长期记忆清空已提交，后台确认前仍显示待处理；记忆已暂停。'
      } catch {
        error.value = '会话已删除，但长期记忆清空未确认，请在记忆页核对。'
      }
    }
  } catch (e) {
    error.value = serverDeleted
      ? '服务端记录已删除，但浏览器缓存清理失败，请刷新页面并检查浏览器存储设置。'
      : e instanceof Error
        ? e.message
        : '移除失败，请重试。'
  } finally {
    removing.value = false
  }
}
function restoreHidden() {
  restoreHiddenConversations()
  syncHidden()
  void refresh()
}
onMounted(() => {
  void refresh()
  window.addEventListener(historyRemovedEvent, syncHidden)
  window.addEventListener('storage', onHistoryStorage)
})
onUnmounted(() => {
  window.removeEventListener(historyRemovedEvent, syncHidden)
  window.removeEventListener('storage', onHistoryStorage)
  alive = false
  generation++
  listGeneration++
  controller?.abort()
})
</script>
<template>
  <section class="workspace-page history-page">
    <header class="workspace-page-heading">
      <div>
        <span class="workspace-kicker">记录</span>
        <h1>历史会话</h1>
      </div>
      <button class="secondary-link" :disabled="loading || removing" @click="refresh()">
        刷新
      </button>
    </header>
    <p v-if="error" class="assistant-error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <div v-if="!readonly" class="history-bulk-actions">
      <label v-if="visibleThreads.length"
        ><input
          type="checkbox"
          :checked="visibleThreads.every((t) => checked.includes(t.thread_id))"
          :disabled="removing"
          @change="
            checked = ($event.target as HTMLInputElement).checked
              ? visibleThreads.map((t) => t.thread_id)
              : []
          "
        />选择本页</label
      >
      <button
        class="secondary-link"
        :disabled="!checked.length || removing || loading"
        @click="beginRemove(checked)"
      >
        移除所选（{{ checked.length }}）
      </button>
      <button v-if="canRestore" class="secondary-link" :disabled="removing" @click="restoreHidden">
        恢复本浏览器隐藏的会话
      </button>
    </div>
    <section
      v-if="deleteIds.length"
      class="history-delete-panel"
      role="dialog"
      aria-labelledby="history-delete-title"
    >
      <h2 id="history-delete-title">移除 {{ deleteIds.length }} 个会话</h2>
      <label
        ><input
          v-model="deleteScope"
          type="radio"
          value="browser"
          :disabled="removing"
        />仅在当前浏览器隐藏</label
      >
      <p>清除当前浏览器中的会话缓存，服务端仍保留，可恢复显示。</p>
      <label
        ><input
          v-model="deleteScope"
          type="radio"
          value="server"
          :disabled="removing"
        />同时永久删除服务端历史记录（SQLite）</label
      >
      <p>
        删除提问、回复、事件和上下文快照；其他设备也无法再读取。生成产物和任务记录保留。正在运行的会话或任务无法删除。
      </p>
      <template v-if="deleteScope === 'server'">
        <label
          ><input
            v-model="clearMemory"
            type="checkbox"
            :disabled="removing"
          />同时清空当前账号的全部长期记忆</label
        >
        <p>
          长期记忆可能跨会话归纳，此项会影响其他会话，并暂停记忆；不勾选则保留。远端清理进度可在记忆页查看。
        </p>
        <p>永久删除后不能在页面中撤销。</p>
      </template>
      <div class="task-buttons">
        <button class="secondary-link" :disabled="removing" @click="deleteIds = []">取消</button>
        <button class="primary-link" :disabled="removing" @click="removeSelected">
          {{ removing ? '正在处理…' : deleteScope === 'server' ? '确认永久删除' : '确认隐藏' }}
        </button>
      </div>
    </section>
    <div v-if="!loading && !visibleThreads.length && !error" class="workspace-empty">
      <WorkspaceIcon name="clock" :size="32" />
      <h2>还没有会话</h2>
      <router-link class="secondary-link" to="/">开始对话</router-link>
    </div>
    <div class="history-layout">
      <nav class="history-list" aria-label="历史会话列表">
        <div v-for="thread in visibleThreads" :key="thread.thread_id" class="history-select-row">
          <input
            v-if="!readonly"
            v-model="checked"
            type="checkbox"
            :value="thread.thread_id"
            :aria-label="'选择会话：' + (thread.title || thread.thread_id)"
            :disabled="removing"
          />
          <button
            :key="thread.thread_id"
            class="history-item"
            :class="{ selected: selected === thread.thread_id }"
            :aria-pressed="selected === thread.thread_id"
            :disabled="removing"
            @click="select(thread.thread_id)"
          >
            <WorkspaceIcon name="chat" :size="18" /><span
              ><strong>{{ thread.title || '会话 · ' + date(thread.created_at) }}</strong
              ><small>{{ date(thread.created_at) }}</small></span
            ><WorkspaceIcon name="chevron" :size="16" />
          </button>
        </div>
        <button
          v-if="threadCursor"
          class="secondary-link"
          :disabled="loading || removing"
          @click="refresh(true)"
        >
          更多会话
        </button>
        <p v-if="loading" role="status">正在读取…</p>
      </nav>
      <section class="history-detail" aria-label="完整会话记录">
        <p v-if="!selected" class="history-placeholder">选择一个会话</p>
        <template v-else>
          <div class="history-detail-heading">
            <h2>{{ threads.find((x) => x.thread_id === selected)?.title || '会话记录' }}</h2>
            <div class="task-buttons">
              <button v-if="!readonly" class="secondary-link" :disabled="saving" @click="edit">
                修改标题</button
              ><button
                v-if="!readonly"
                class="secondary-link"
                :disabled="removing || saving || reading"
                @click="beginRemove([selected])"
              >
                移除此会话</button
              ><router-link
                v-if="!reading && !error"
                class="primary-link"
                :to="{ path: '/assistant', query: { thread_id: selected } }"
                >继续对话</router-link
              >
            </div>
          </div>
          <form v-if="editing" class="result-entry-form" @submit.prevent="rename">
            <label class="sr-only" for="history-title">会话标题</label
            ><input id="history-title" v-model="title" maxlength="100" :disabled="saving" /><button
              class="primary-link"
              :disabled="saving || !title.trim()"
            >
              保存标题</button
            ><button type="button" class="secondary-link" @click="editing = false">取消</button>
          </form>
          <button
            v-if="turnCursor"
            class="secondary-link"
            :disabled="reading"
            @click="select(selected, true)"
          >
            加载更早记录
          </button>
          <p v-if="reading" role="status">正在读取…</p>
          <p v-else-if="!turns.length && !error" class="history-placeholder">暂无消息</p>
          <article v-for="turn in turns" :key="turn.id" class="history-reply">
            <small>你</small>
            <p :class="{ 'history-placeholder': !turn.input_available }">
              {{ turn.input_available ? turn.input : '提问原文未保存' }}
            </p>
            <small>Hermes · {{ labels[turn.status] ?? turn.status }}</small>
            <p>{{ turn.output ?? '回复未保存或暂不可用' }}</p>
            <p v-if="turn.error_message" role="status">
              {{ turn.error_message
              }}<small v-if="turn.error_code">（{{ turn.error_code }}）</small>
            </p>
          </article>
        </template>
      </section>
    </div>
  </section>
</template>
<style scoped>
.history-bulk-actions,
.history-select-row {
  display: flex;
  gap: 10px;
  align-items: center;
}
.history-bulk-actions {
  flex-wrap: wrap;
  margin-bottom: 20px;
}
.history-select-row .history-item {
  min-width: 0;
  flex: 1;
}
.history-delete-panel {
  margin-bottom: 24px;
  padding: 20px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
}
.history-delete-panel h2 {
  font-size: 18px;
}
.history-delete-panel p {
  color: var(--text-muted);
  line-height: 1.7;
}
.history-item strong {
  overflow-wrap: anywhere;
  white-space: normal;
}
.history-detail-heading {
  flex-wrap: wrap;
}
.history-detail-heading h2 {
  overflow-wrap: anywhere;
}
.result-entry-form {
  margin: 16px 0;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.result-entry-form input {
  min-width: 0;
  flex: 1;
  border: 1px solid var(--line);
  border-radius: 7px;
  padding: 10px;
  color: var(--text);
  background: var(--surface);
}
</style>
