import { conversationStorageKey } from './portalSession'

export const historyRemovedEvent = 'hermes-history-removed'
const key = () => conversationStorageKey().replace('conversation-v1', 'hidden-history-v1')

const deletedKey = () => key().replace('hidden-history', 'deleted-history')

function storedIds(storageKey: string): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(storageKey) ?? '[]')
    return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string') : []
  } catch {
    return []
  }
}

export function hiddenConversations(): string[] {
  return [...new Set([...storedIds(key()), ...storedIds(deletedKey())])]
}

export function hasRestorableConversations() {
  return storedIds(key()).length > 0
}

export function removeBrowserConversations(ids: string[], serverDeleted = false) {
  const saved = sessionStorage.getItem(conversationStorageKey())
  let current: { threadId?: string; pending?: unknown } | undefined
  try {
    current = saved ? JSON.parse(saved) : undefined
  } catch {
    sessionStorage.removeItem(conversationStorageKey())
  }
  if (!serverDeleted && current?.threadId && ids.includes(current.threadId) && current.pending)
    throw new Error('当前浏览器仍有待恢复的请求，请先恢复或停止后再移除。')
  const targetKey = serverDeleted ? deletedKey() : key()
  const hidden = [...new Set([...storedIds(targetKey), ...ids])]
  // A storage failure must be reported rather than claiming the browser was cleared.
  localStorage.setItem(targetKey, JSON.stringify(hidden))
  if (serverDeleted)
    localStorage.setItem(key(), JSON.stringify(storedIds(key()).filter((id) => !ids.includes(id))))
  if (current?.threadId && ids.includes(current.threadId))
    sessionStorage.removeItem(conversationStorageKey())
  window.dispatchEvent(new Event(historyRemovedEvent))
}

export function restoreHiddenConversations() {
  localStorage.removeItem(key())
  window.dispatchEvent(new Event(historyRemovedEvent))
}

export function historyStorageChanged(event: StorageEvent) {
  return event.key === key() || event.key === deletedKey() || event.key === null
}
