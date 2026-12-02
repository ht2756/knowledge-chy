export function validateCreatedRevision({ status, request, revision, caseId, previous = null, detail = null }) {
  if (status !== 202) throw new Error(`Freeze must return 202, received ${status}`)
  if (!Number.isInteger(revision.revision_id) || revision.revision_id <= 0) {
    throw new Error('Freeze did not return a revision_id')
  }
  if (revision.revision_id === previous?.revision_id) throw new Error('Freeze reused a previous revision')
  if (revision.revision_no !== (previous?.revision_no || 0) + 1) throw new Error('Freeze did not create the next revision')
  if (String(revision.report_json?.case_id) !== String(caseId)) throw new Error('Frozen report belongs to another case')
  let version = revision.report_json?.fact_version
  if (version == null && revision.template_version === 's3_repair_fund_v1' &&
      revision.report_json?.schema_version === 's3-report-v1' &&
      detail?.revision_id === revision.revision_id && String(detail?.case_id) === String(caseId)) {
    version = detail.fact_version
  }
  if (!Number.isInteger(request.expected_fact_version) || request.expected_fact_version < 1 ||
      version !== request.expected_fact_version) {
    throw new Error('Frozen report version differs from the POST request')
  }
}

// This function runs unchanged in Playwright's page context and in Node tests.
export function isCreatedRevisionReady({ revisionId, revisionNo }) {
  const el = document.querySelector('[data-testid="render-status-tag"]')
  const pdf = document.querySelector('[data-testid="download-pdf-btn"]')
  const docx = document.querySelector('[data-testid="download-docx-btn"]')
  return Boolean(el?.textContent?.includes('ready') &&
    el.dataset.revisionId === String(revisionId) && el.dataset.revisionNo === String(revisionNo) &&
    pdf && !pdf.disabled && docx && !docx.disabled)
}
