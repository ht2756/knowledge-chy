// Named SSE events do not reach EventSource.onmessage. Include the server's
// explicit event types as well as its case_<to_status> fallback names.
export const CASE_EVENT_NAMES = [
  'case_created', 'conversation_created', 'case_extracting',
  'turn_completed', 'building_clarification_required',
  'fact_confirmed', 'crosscheck_completed', 'crosscheck_completed_stale_version',
  'case_draft', 'case_confirming_facts', 'case_asking', 'case_inferring',
  'case_report_ready', 'case_exported', 'case_field_reviewed', 'case_emergency',
  'message_created', 'fact_updated', 'inference_updated', 'crosscheck_updated',
  'building_clarification', 'report_ready', 'report_exported', 'field_reviewed',
  'status_changed'
]
