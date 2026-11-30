import { beforeEach, expect, it } from 'vitest'
import { portalPrincipal } from './portalSession'
import {
  hiddenConversations,
  removeBrowserConversations,
  restoreHiddenConversations,
} from './conversationHistory'

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  portalPrincipal.value = undefined
})

it('isolates hidden history by account and preserves unrelated cached conversations', () => {
  sessionStorage.setItem('scat-hermes-conversation-v1', JSON.stringify({ threadId: 'other' }))
  removeBrowserConversations(['hidden'])
  expect(hiddenConversations()).toEqual(['hidden'])
  expect(sessionStorage.getItem('scat-hermes-conversation-v1')).not.toBeNull()
  portalPrincipal.value = { username: 'other', owner_id: 'other', role: 'user' }
  expect(hiddenConversations()).toEqual([])
  restoreHiddenConversations()
  portalPrincipal.value = undefined
  expect(hiddenConversations()).toEqual(['hidden'])
})

it('protects a pending browser request unless the server has confirmed deletion', () => {
  sessionStorage.setItem(
    'scat-hermes-conversation-v1',
    JSON.stringify({ threadId: 'pending', pending: { runId: 'run_active' } }),
  )
  expect(() => removeBrowserConversations(['pending'])).toThrow('恢复或停止')
  expect(hiddenConversations()).toEqual([])
  removeBrowserConversations(['pending'], true)
  expect(sessionStorage.getItem('scat-hermes-conversation-v1')).toBeNull()
  restoreHiddenConversations()
  expect(hiddenConversations()).toEqual(['pending'])
})
