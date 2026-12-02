// A scope generation also rejects A -> B -> A responses and unmounted views.
export function createRequestScope(getKey) {
  let generation = 0
  const sequences = new Map()
  function capture() {
    return { key: String(getKey()), generation }
  }
  function matches(token) {
    return token.generation === generation && token.key === String(getKey())
  }
  return {
    capture,
    matches,
    begin(channel) {
      const sequence = (sequences.get(channel) || 0) + 1
      sequences.set(channel, sequence)
      return { ...capture(), channel, sequence }
    },
    current(token) {
      return matches(token) && sequences.get(token.channel) === token.sequence
    },
    invalidate() {
      generation += 1
      sequences.clear()
    }
  }
}

export function matchesCase(data, caseId) {
  return data?.case_id != null && String(data.case_id) === String(caseId)
}

export function validFactVersion(value) {
  return Number.isInteger(value) && value >= 1
}

export function currentResults(items, caseId, factVersion) {
  if (!validFactVersion(factVersion) || !Array.isArray(items)) return []
  return items.filter((item) =>
    item.fact_version === factVersion && item.is_current !== false &&
    (item.case_id == null || matchesCase(item, caseId))
  )
}
