import { createApp } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'
import HomeSection from './HomeSection.vue'

const mounts = []
afterEach(() => {
  for (const { app, node } of mounts) { app.unmount(); node.remove() }
  mounts.length = 0
})

function mount(props) {
  const node = document.createElement('div')
  document.body.append(node)
  const app = createApp(HomeSection, {
    dataset: 'segments', samples: new Map(), question: '', intro: '', file: '', dimensions: '',
    examples: [], exampleValue: '', preview: null, previewKind: 'table',
    startDisabled: false, removeVisible: false, questionReadOnly: false,
    'onUpdate:dataset': () => {}, 'onUpdate:question': () => {},
    ...props,
  })
  app.mount(node)
  mounts.push({ app, node })
  return node
}

describe('HomeSection', () => {
  it('数据预览表头带类型与空值标记', () => {
    const node = mount({ previewKind: 'table', preview: {
      columns: [{ value: 'month', numeric: false, badge: '文本 · 空值 0', missing: false }],
      rows: [[{ value: '2026-06', numeric: false }]],
    } })
    const ths = node.querySelectorAll('table thead th')
    expect(ths.length).toBe(2)
    expect(ths[1].textContent).toContain('文本 · 空值 0')
    expect(node.querySelector('table tbody td + td').textContent).toBe('2026-06')
  })

  it('Olist 字典模式与业务问题下拉', () => {
    const node = mount({ previewKind: 'dictionary',
      examples: [{ index: 1, title: '销售额下降', value: '为什么下降' }], exampleValue: '为什么下降',
      preview: { columns: ['表名', '行数'], rows: [['orders', '99,441']] },
    })
    expect(node.querySelector('#example-picker').textContent).toContain('业务问题')
    expect(node.querySelectorAll('table thead th').length).toBe(2)
    expect(node.querySelector('table tbody td').textContent).toBe('orders')
  })

  it('上传按钮触发隐藏 file input', () => {
    const node = mount({})
    let clicked = false
    const input = node.querySelector('input[type=file]')
    input.addEventListener('click', () => { clicked = true })
    node.querySelector('button.secondary').click()
    expect(clicked).toBe(true)
  })

  it('移除原表按钮只在有上传表时显示', () => {
    expect(mount({ removeVisible: true }).querySelector('button[type=button]:last-of-type')?.textContent)
      .toBe('移除原表')
    const hidden = mount({ removeVisible: false }).querySelector('#home button[type=button]:last-of-type')
    expect(hidden.style.display).toBe('none')
  })
})
