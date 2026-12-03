export class ApiError extends Error {
  constructor(status, message, data = null, errorCode = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.data = data
    this.errorCode = errorCode
  }
}

let unauthorizedHandler = null

export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = handler
}

async function parseResponseBody(response) {
  const contentType = response.headers.get('content-type') || ''
  if (contentType.includes('application/json')) {
    try {
      return await response.json()
    } catch {
      return null
    }
  }
  try {
    const text = await response.text()
    return text ? { detail: text } : null
  } catch {
    return null
  }
}

function extractErrorDetails(status, data) {
  let errorCode = null
  let message = `请求失败 (${status})`
  if (data && typeof data === 'object') {
    const detail = data.detail
    if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
      errorCode = detail.error_code || detail.code || data.error_code || null
      message = detail.message || detail.msg || JSON.stringify(detail)
    } else if (Array.isArray(detail) && detail.length) {
      message = detail.map((d) => d?.msg || JSON.stringify(d)).join('；')
    } else if (typeof detail === 'string' && detail) {
      message = detail
      errorCode = data.error_code || null
    } else if (typeof data.message === 'string' && data.message) {
      message = data.message
      errorCode = data.error_code || null
    } else if (typeof data.error === 'string' && data.error) {
      message = data.error
      errorCode = data.error_code || null
    }
  }
  return { message, errorCode }
}

export async function apiRequest(path, options = {}) {
  const {
    method = 'GET',
    body,
    headers = {},
    skipUnauthorizedRedirect = false
  } = options

  const fetchOptions = {
    method,
    credentials: 'include',
    headers: {
      ...headers
    }
  }

  if (body !== undefined) {
    fetchOptions.headers['Content-Type'] = 'application/json'
    fetchOptions.body = JSON.stringify(body)
  }

  const response = await fetch(`/api/v1${path}`, fetchOptions)
  const data = await parseResponseBody(response)

  if (!response.ok) {
    const { message, errorCode } = extractErrorDetails(response.status, data)
    if (response.status === 401 && !skipUnauthorizedRedirect && unauthorizedHandler) {
      unauthorizedHandler()
    }
    throw new ApiError(response.status, message, data, errorCode)
  }

  return data
}

function parseDownloadFilename(headerValue, fallback) {
  if (!headerValue) return fallback
  const utf8Match = headerValue.match(/filename\*=UTF-8''([^;]+)/i)
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1].replace(/["']/g, ''))
    } catch {
      return utf8Match[1]
    }
  }
  const plainMatch = headerValue.match(/filename="?([^";]+)"?/i)
  return plainMatch?.[1] || fallback
}

export const api = {
  // Auth & Capabilities
  login(username, password) {
    return apiRequest('/auth/login', {
      method: 'POST',
      body: { username, password },
      skipUnauthorizedRedirect: true
    })
  },
  logout() {
    return apiRequest('/auth/logout', {
      method: 'POST',
      skipUnauthorizedRedirect: true
    })
  },
  me() {
    return apiRequest('/auth/me', {
      skipUnauthorizedRedirect: true
    })
  },
  getCapabilities() {
    return apiRequest('/capabilities', {
      skipUnauthorizedRedirect: true
    })
  },

  // Buildings
  listBuildings(q = '', track = '') {
    const params = new URLSearchParams()
    if (q) params.set('q', q)
    if (track) params.set('track', track)
    const qs = params.toString()
    return apiRequest(`/buildings${qs ? `?${qs}` : ''}`)
  },
  getBuildingTimeline(buildingId, track = '') {
    const query = track ? `?track=${encodeURIComponent(track)}` : ''
    return apiRequest(`/buildings/${encodeURIComponent(buildingId)}/timeline${query}`)
  },

  // Cases & Conversations
  createCase({
    building_id = null,
    tracks = ['repair_fund'],
    case_mode = 'new_case',
    initial_description = '',
    purpose_ambiguous = false,
    initial_purpose = null
  }) {
    const body = {
      building_id,
      tracks,
      case_mode,
      initial_description,
      edition_overrides: [],
      purpose_ambiguous: Boolean(purpose_ambiguous)
    }
    if (initial_purpose) {
      body.initial_purpose = initial_purpose
    }
    return apiRequest('/cases', {
      method: 'POST',
      body
    })
  },
  createConversation(caseId) {
    return apiRequest(`/cases/${encodeURIComponent(caseId)}/conversations`, {
      method: 'POST',
      body: {}
    })
  },
  getCase(caseId) {
    return apiRequest(`/cases/${encodeURIComponent(caseId)}`)
  },
  getCaseInference(caseId) {
    return apiRequest(`/cases/${encodeURIComponent(caseId)}/inference`)
  },
  getCaseEventsUrl(caseId) {
    return `/api/v1/cases/${encodeURIComponent(caseId)}/events`
  },
  sendMessage(
    conversationId,
    { client_msg_id, intent, text, expected_fact_version, clarification_choice }
  ) {
    const payload = {
      client_msg_id,
      intent: intent || 'auto',
      text,
      expected_fact_version
    }
    if (clarification_choice) {
      payload.clarification_choice = clarification_choice
    }
    return apiRequest(`/conversations/${encodeURIComponent(conversationId)}/messages`, {
      method: 'POST',
      body: payload
    })
  },
  confirmFact(caseId, { question_id, value, expected_fact_version, conversation_id }) {
    const payload = {
      question_id,
      value,
      expected_fact_version
    }
    if (conversation_id) payload.conversation_id = Number(conversation_id)
    return apiRequest(`/cases/${encodeURIComponent(caseId)}/facts/confirm`, {
      method: 'POST',
      body: payload
    })
  },

  // Standards Search
  searchStandards({ q = '', track = '', edition_id = '', include_unverified = false, limit = 20 } = {}) {
    const params = new URLSearchParams()
    if (q) params.set('q', q)
    if (track) params.set('track', track)
    if (edition_id) params.set('edition_id', edition_id)
    params.set('include_unverified', include_unverified ? 'true' : 'false')
    if (limit) params.set('limit', String(limit))
    const qs = params.toString()
    return apiRequest(`/search/standards${qs ? `?${qs}` : ''}`)
  },

  // Evidence
  getEvidence(evidenceId, caseId = null) {
    const query = caseId ? `?case_id=${encodeURIComponent(caseId)}` : ''
    return apiRequest(`/evidence/${encodeURIComponent(evidenceId)}${query}`)
  },
  getEvidencePdfUrl(evidenceId, page) {
    const base = `/api/v1/evidence/${encodeURIComponent(evidenceId)}/pdf`
    return page ? `${base}#page=${encodeURIComponent(page)}` : base
  },

  // Reports & Field Review
  createReportRevision(caseId, { turn_id, expected_fact_version, idempotency_key, claims }) {
    const body = {
      turn_id,
      expected_fact_version,
      idempotency_key
    }
    if (Array.isArray(claims)) {
      body.claims = claims
    }
    return apiRequest(`/cases/${encodeURIComponent(caseId)}/report-revisions`, {
      method: 'POST',
      body
    })
  },
  getReportRevision(revisionId) {
    return apiRequest(`/report-revisions/${encodeURIComponent(revisionId)}`)
  },
  retryReportRevision(revisionId) {
    return apiRequest(`/report-revisions/${encodeURIComponent(revisionId)}/retry`, {
      method: 'POST',
      body: {}
    })
  },
  getReportDownloadUrl(revisionId, format = 'pdf') {
    return `/api/v1/report-revisions/${encodeURIComponent(revisionId)}/download?format=${encodeURIComponent(format)}`
  },
  async downloadReportFile(revisionId, format = 'pdf', fallbackName = '') {
    const url = this.getReportDownloadUrl(revisionId, format)
    const response = await fetch(url, { credentials: 'include' })
    if (!response.ok) {
      const data = await parseResponseBody(response)
      const { message, errorCode } = extractErrorDetails(response.status, data)
      if (response.status === 401 && unauthorizedHandler) {
        unauthorizedHandler()
      }
      throw new ApiError(response.status, message, data, errorCode)
    }
    const blob = await response.blob()
    const filename = parseDownloadFilename(
      response.headers.get('content-disposition'),
      fallbackName || `report_rev_${revisionId}.${format}`
    )
    const objectUrl = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = objectUrl
    anchor.download = filename
    anchor.style.display = 'none'
    document.body.appendChild(anchor)
    anchor.click()
    document.body.removeChild(anchor)
    setTimeout(() => URL.revokeObjectURL(objectUrl), 10000)
    return filename
  },
  submitFieldReview(revisionId, { track, verdict, final_grade, reason }) {
    const body = {
      track,
      verdict
    }
    if (final_grade !== undefined && final_grade !== null && String(final_grade).trim() !== '') {
      body.final_grade = String(final_grade).trim()
    }
    if (reason !== undefined && reason !== null && String(reason).trim() !== '') {
      body.reason = String(reason).trim()
    }
    return apiRequest(`/report-revisions/${encodeURIComponent(revisionId)}/field-review`, {
      method: 'POST',
      body
    })
  }
}

export function newUuid() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0
    const v = c === 'x' ? r : (r & 0x3) | 0x8
    return v.toString(16)
  })
}
