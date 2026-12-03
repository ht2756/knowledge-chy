const BOUNDARY_PATTERNS = [
  /紧急避险提示/,
  /紧急避险警示/,
  /停止取证型追问/,
  /边界提示\s*[:：]/,
  /免责边界\s*[:：]/,
  /参考边界说明/,
  /复核状态\s*[:：]\s*unreviewed/i
]

const SKIP_SECTION_PATTERN = /风险与边界说明|建议与免责边界|本次自述|待补材料与核实清单|规则核查与缺证判断/

export function isBoundaryLine(value) {
  const line = String(value || '')
  return BOUNDARY_PATTERNS.some((pattern) => pattern.test(line))
}

export function trackLabel(track) {
  if (track === 'repair_fund') return '维修资金'
  if (track === 'safety') return '结构安全'
  return track || '评估'
}

export function trackFullLabel(track) {
  if (track === 'repair_fund') return '专项维修资金'
  if (track === 'safety') return '房屋结构安全'
  return track || '评估'
}

export function statusLabel(status) {
  const map = {
    draft: '待开始',
    extracting: '解析中',
    asking: '问答中',
    confirming_facts: '确认中',
    inferring: '生成结论',
    answered: '已答复',
    report_ready: '可出报告',
    exported: '已导出',
    field_reviewed: '已复核',
    emergency: '应急优先'
  }
  return map[status] || status || '进行中'
}

export function statusTone(status) {
  if (status === 'emergency') return 'danger'
  if (status === 'asking' || status === 'confirming_facts') return 'active'
  if (status === 'inferring' || status === 'extracting') return 'pending'
  if (status === 'report_ready' || status === 'field_reviewed') return 'done'
  return 'muted'
}

export function modeLabel(mode) {
  if (mode === 'formal_backtest') return '回测分布'
  if (mode === 'rule_only') return '规则核查'
  if (mode === 'rejected_unverified') return '缺证待核'
  return '待计算'
}

export function gradeLabel(value) {
  const map = {
    eligible: '符合维修条件',
    ineligible: '不符合维修条件',
    Asu: 'Asu（安全）',
    Bsu: 'Bsu（基本安全）',
    Csu: 'Csu（局部危房）',
    Dsu: 'Dsu（整幢危房）'
  }
  return map[value] || value
}

export function formatFactValue(fact) {
  if (!fact) return '—'
  if (fact.verify_status === 'unknown') {
    const raw = fact.value ?? fact.fact_value
    if (raw === '无法现场测得' || raw === '不适用') return raw
    return '不知道'
  }
  const value = fact.value ?? fact.fact_value
  if (value === true || value === 'true' || value === 'yes') return '是'
  if (value === false || value === 'false' || value === 'no') return '否'
  if (value && typeof value === 'object') {
    return value.label || value.value || JSON.stringify(value)
  }
  return value ?? '—'
}

export function formatTime(value, { withDate = false } = {}) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  const now = new Date()
  const sameDay = date.toDateString() === now.toDateString()
  const time = date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })
  if (!withDate && sameDay) return time
  return `${date.getMonth() + 1}月${date.getDate()}日 ${time}`
}

export function formatDay(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' })
}

export function isUnknownOption(option) {
  if (!option) return false
  const values = [option.value, option.label].map((item) => String(item ?? ''))
  return values.some((item) =>
    ['不知道', 'unknown', '无法现场测得', '不适用'].includes(item)
  )
}

export function questionOptions(question) {
  const base = Array.isArray(question?.options) ? question.options : []
  const extra = Array.isArray(question?.unknown_options) ? question.unknown_options : []
  const merged = []
  const seen = new Set()
  for (const option of [...base, ...extra]) {
    const normalized = typeof option === 'string'
      ? { label: option, value: option }
      : { label: option?.label || option?.value || '', value: option?.value ?? option?.label ?? '' }
    const key = String(normalized.value)
    if (!normalized.label || seen.has(key)) continue
    seen.add(key)
    merged.push(normalized)
  }
  return merged
}

export function cleanConclusionLines(lines) {
  const seen = new Set()
  const result = []
  for (const raw of Array.isArray(lines) ? lines : []) {
    const line = String(raw || '').trim()
    if (!line || isBoundaryLine(line) || seen.has(line)) continue
    seen.add(line)
    result.push(line)
  }
  return result
}

/**
 * 将后端 answer 的纯文本结构（【小节】、- 列表、1. 列表）解析成可渲染块。
 * 边界提示与免责声明行会被过滤，不在对话中显示为警示框。
 */
export function parseAnswer(text) {
  const blocks = []
  let currentList = null
  let skipSection = false
  let archiveSection = false
  let archiveNote = null
  let archiveCount = 0

  const flush = () => {
    if (currentList && currentList.items.length) blocks.push(currentList)
    currentList = null
  }

  const normalized = String(text || '')
    .replace(/\[repair_fund\]/g, '[维修资金]')
    .replace(/\[safety\]/g, '[结构安全]')
    .replace(/\r\n/g, '\n')
  const lines = normalized.split('\n')
  for (const raw of lines) {
    const trimmed = raw.trim()
    if (!trimmed) {
      flush()
      continue
    }

    // 紧急避险提示与边界说明不渲染成对话气泡或警示框。
    if (isBoundaryLine(trimmed)) continue

    const heading = trimmed.match(/^【([^】]+)】(.*)$/)
    if (heading) {
      flush()
      const title = heading[1].trim()
      if (/档案记载|历史事实回放/.test(title)) {
        // 历史 Excel 原格移到右侧规则面板，聊天区只保留一条索引提示。
        skipSection = true
        archiveSection = true
        if (!archiveNote) {
          archiveNote = { type: 'note', text: '' }
          blocks.push(archiveNote)
        }
        continue
      }
      archiveSection = false
      skipSection = SKIP_SECTION_PATTERN.test(title)
      if (skipSection) continue
      blocks.push({ type: 'heading', text: title })
      const rest = heading[2].trim()
      if (rest) blocks.push({ type: 'paragraph', text: rest })
      continue
    }

    if (skipSection) {
      if (archiveSection &&
          (trimmed.startsWith('- ') || trimmed.startsWith('• ')) &&
          !/暂无|未检索到/.test(trimmed)) {
        archiveCount += 1
      }
      continue
    }

    const bullet = trimmed.match(/^[-•]\s+(.*)$/)
    if (bullet) {
      if (!currentList || currentList.ordered) {
        flush()
        currentList = { type: 'list', ordered: false, items: [] }
      }
      currentList.items.push(bullet[1])
      continue
    }

    const ordered = trimmed.match(/^(\d+)\.\s+(.*)$/)
    if (ordered) {
      if (!currentList || !currentList.ordered) {
        flush()
        currentList = { type: 'list', ordered: true, items: [] }
      }
      currentList.items.push(ordered[2])
      continue
    }

    // 历史档案原格内容里常带换行与「2、……」中文序号，作为上一条列表项的续行。
    const continuation = currentList && currentList.items.length > 0 &&
      (/^\d+、/.test(trimmed) || /^[（(]/.test(trimmed) || /^\s/.test(raw))
    if (continuation) {
      const index = currentList.items.length - 1
      currentList.items[index] += `\n${trimmed}`
      continue
    }

    flush()
    blocks.push({ type: 'paragraph', text: trimmed })
  }

  flush()
  if (archiveNote) {
    archiveNote.text = archiveCount > 0
      ? `已调取 ${archiveCount} 条历史档案记载，详见「历史判断规则」面板。`
      : '本次未检索到已发布的历史档案记载。'
  }
  return blocks
}

export function dedupeStrings(values) {
  const seen = new Set()
  const result = []
  for (const raw of Array.isArray(values) ? values : []) {
    const value = String(raw || '').trim()
    if (!value || seen.has(value)) continue
    seen.add(value)
    result.push(value)
  }
  return result
}
