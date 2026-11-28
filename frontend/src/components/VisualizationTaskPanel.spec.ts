import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { readMemoryVersion } from '@/api/memory'
import { listVisualizations, readVisualization } from '@/api/visualizations'
import VisualizationTaskPanel from './VisualizationTaskPanel.vue'
import VisualizationArtifactView from './VisualizationArtifactView.vue'

vi.mock('@/api/visualizations', () => ({
  listVisualizations: vi.fn(),
  readVisualization: vi.fn(),
  reviseVisualization: vi.fn(),
  visualizationSources: vi.fn(),
  createVisualization: vi.fn(),
  cancelVisualization: vi.fn(),
  visualizationFile: (t: string, a: string, f: string) => `/files/${t}/${a}/${f}`,
}))
vi.mock('@/api/memory', () => ({ readMemoryVersion: vi.fn() }))
const artifact = {
  artifact_id: 'a'.repeat(32),
  task_id: 'b'.repeat(32),
  version: 1,
  intent: '原始图表',
  viewports: ['desktop', 'mobile'],
  data_refs: [],
  files: {},
}
const task = {
  task_id: artifact.task_id,
  artifact_id: artifact.artifact_id,
  state: 'succeeded',
  phase: 'publishing',
  version: 1,
  intent: artifact.intent,
  created_at: 1,
}
beforeEach(() => {
  sessionStorage.clear()
  vi.resetAllMocks()
  vi.mocked(listVisualizations).mockResolvedValue({ enabled: true, items: [task] } as never)
  vi.mocked(readVisualization).mockResolvedValue(artifact as never)
})
describe('autonomous chart delivery', () => {
  it('explains render failure without describing it as a review rejection', async () => {
    vi.mocked(listVisualizations).mockResolvedValue({
      enabled: true,
      items: [
        {
          ...task,
          state: 'failed',
          artifact_id: undefined,
          error_code: 'render_not_passed',
          error_message: '绘图脚本在渲染阶段执行失败，自动修订次数已用尽，未进入本候选的视觉审核。',
        },
      ],
    } as never)
    const wrapper = mount(VisualizationTaskPanel, { props: { threadId: 'thread' } })
    await flushPromises()
    expect(wrapper.text()).toContain('未进入本候选的视觉审核')
    expect(wrapper.text()).toContain('render_not_passed')
    wrapper.unmount()
  })
  it('emits exact feedback and target to the unified conversation without reading memory', async () => {
    const wrapper = mount(VisualizationTaskPanel, { props: { threadId: 'thread' } })
    await flushPromises()
    await wrapper.get('textarea').setValue('后续高度默认使用米')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.emitted('request')).toEqual([
      ['后续高度默认使用米', { target_artifact_id: artifact.artifact_id }],
    ])
    expect(readMemoryVersion).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('distinguishes chart delivery from an unconfirmed memory result', async () => {
    vi.mocked(listVisualizations).mockResolvedValue({
      enabled: true,
      items: [{ ...task, memory_outcome: 'unconfirmed' }],
    } as never)
    const wrapper = mount(VisualizationTaskPanel, { props: { threadId: 'thread' } })
    await flushPromises()
    expect(wrapper.text()).toContain('未收到完整的偏好确认，未保存新的长期偏好')
    expect(wrapper.text()).toContain('原始图表')
    expect(wrapper.text()).not.toContain('本次明确的长期偏好已保存')
    wrapper.unmount()
  })
  it('blocks feedback while the main conversation has an unresolved request', async () => {
    const wrapper = mount(VisualizationTaskPanel, { props: { threadId: 'thread', readOnly: true } })
    await flushPromises()
    expect(wrapper.find('form').exists()).toBe(false)
    expect(wrapper.emitted('request')).toBeUndefined()
    wrapper.unmount()
  })
  it('keeps history readable while creation and feedback are disabled', async () => {
    vi.mocked(listVisualizations).mockResolvedValue({ enabled: false, items: [task] } as never)
    const wrapper = mount(VisualizationTaskPanel, { props: { threadId: 'thread' } })
    await flushPromises()
    expect(wrapper.text()).toContain('原始图表')
    expect(wrapper.find('form').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('根据会话数据绘图')
    expect(wrapper.emitted('request')).toBeUndefined()
    wrapper.unmount()
  })
  it('discards an old artifact response after the thread changes', async () => {
    let resolveOld!: (value: never) => void
    vi.mocked(readVisualization).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveOld = resolve
        }),
    )
    const wrapper = mount(VisualizationArtifactView, {
      props: { threadId: 'old', artifactId: 'a'.repeat(32) },
    })
    await wrapper.setProps({ threadId: 'new', artifactId: 'c'.repeat(32) })
    await flushPromises()
    resolveOld({ ...artifact, intent: '禁止显示的旧会话图表' } as never)
    await flushPromises()
    expect(wrapper.text()).not.toContain('禁止显示的旧会话图表')
    wrapper.unmount()
  })
})
