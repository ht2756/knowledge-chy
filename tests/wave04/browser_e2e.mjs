import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { isCreatedRevisionReady, validateCreatedRevision } from '../../web/tests/revisionAssertions.mjs';
import { createSseFaultProxy } from '../../web/tests/sseFaultProxy.mjs';

const require = createRequire(import.meta.url);
const { chromium } = require('/Users/huangtao/.npm-global/lib/node_modules/@playwright/cli/node_modules/playwright');

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173';
const ARTIFACT_DIR = process.env.E2E_ARTIFACT_DIR;
if (!ARTIFACT_DIR) {
  throw new Error('E2E_ARTIFACT_DIR must be set to a run-unique artifact directory');
}
const E2E_USERNAME = process.env.E2E_USERNAME || 'org01029';
const E2E_PASSWORD = process.env.E2E_PASSWORD || 'Pilot01029!';
const BUILDING_A_SEARCH = process.env.E2E_BUILDING_A_QUERY || '试点 A';
const BUILDING_A_LABEL = process.env.E2E_BUILDING_A_LABEL || '试点 A 楼';
const BUILDING_B_UNIQUE_MARKER = process.env.E2E_BUILDING_B_UNIQUE || 'B_ONLY_SECRET_DESC';
const FORBIDDEN_ORG_CODE = process.env.E2E_FORBIDDEN_ORG || '01029';

const CHROMIUM_EXEC =
  process.env.PLAYWRIGHT_EXECUTABLE_PATH ||
  '/Users/huangtao/Library/Caches/ms-playwright/chromium-1248/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing';

fs.mkdirSync(ARTIFACT_DIR, { recursive: true });

function assert(cond, msg) {
  if (!cond) {
    throw new Error(`Wave04 Browser E2E Assertion failed: ${msg}`);
  }
}

async function shot(page, name) {
  const outPath = path.join(ARTIFACT_DIR, name);
  await page.screenshot({ path: outPath, fullPage: true });
  return outPath;
}

async function downloadReportViaButton(page, testId, destPath, expectedPrefix = null) {
  const [download] = await Promise.all([
    page.waitForEvent('download', { timeout: 25000 }),
    page.locator(`[data-testid="${testId}"]`).click(),
  ]);
  await download.saveAs(destPath);
  const buf = fs.readFileSync(destPath);
  assert(buf.length > 0, `Downloaded file ${destPath} must not be empty`);
  if (expectedPrefix) {
    assert(
      buf.slice(0, expectedPrefix.length).toString('latin1') === expectedPrefix,
      `Downloaded file ${destPath} must start with ${expectedPrefix}`
    );
  }
  return {
    path: destPath,
    bytes: buf.length,
    sha256: crypto.createHash('sha256').update(buf).digest('hex'),
  };
}

async function answerTierQuestionIfPresent(page, qid, optionLabel) {
  await page.locator('[data-testid="case-workspace"][data-state-ready="true"]').waitFor({ state: 'visible' });
  const btn = page.locator(`[data-testid="answer-${qid}-${optionLabel}"]`);
  if ((await btn.count()) > 0) {
    const beforeTxt = await page.locator('[data-testid="fact-version-tag"]').innerText();
    await btn.first().click();
    await page.waitForFunction(
      (prev) => {
        const el = document.querySelector('[data-testid="fact-version-tag"]');
        return el && el.textContent && el.textContent.trim() !== prev.trim();
      },
      beforeTxt,
      { timeout: 10000 }
    );
    await page.locator('[data-testid="case-workspace"][data-state-ready="true"]').waitFor({ state: 'visible' });
    return true;
  }
  return false;
}

async function waitForRevisionReady(page, revision, timeoutMs = 45000) {
  await page.locator('[data-testid="render-status-tag"]').waitFor({ state: 'visible', timeout: 15000 });
  await page.waitForFunction(
    isCreatedRevisionReady,
    { revisionId: revision.revision_id, revisionNo: revision.revision_no },
    { timeout: timeoutMs }
  );
}

async function freezeAndWaitForNewRevision(page, caseId, previous = null) {
  const diagnostic = { case_id: caseId, previous_revision_id: previous?.revision_id ?? null };
  try {
    const [response] = await Promise.all([
      page.waitForResponse((res) => res.request().method() === 'POST' &&
        new URL(res.url()).pathname === `/api/v1/cases/${caseId}/report-revisions`),
      page.locator('[data-testid="freeze-revision-btn"]').click(),
    ]);
    diagnostic.request = response.request().postDataJSON();
    diagnostic.response_status = response.status();
    diagnostic.response = await response.json();
    const revision = diagnostic.response;
    validateCreatedRevision({ status: response.status(), request: diagnostic.request, revision, caseId, previous });
    await waitForRevisionReady(page, revision);
    return revision;
  } catch (error) {
    diagnostic.error = String(error);
    diagnostic.selected_revision_id = await page.locator('[data-testid="render-status-tag"]')
      .getAttribute('data-revision-id', { timeout: 1000 }).catch(() => null);
    diagnostic.screenshot = await shot(page, `freeze_failed_case_${caseId}.png`).catch(() => null);
    fs.writeFileSync(path.join(ARTIFACT_DIR, `freeze_failed_case_${caseId}.json`), JSON.stringify(diagnostic, null, 2));
    throw error;
  }
}

async function main() {
  const consoleErrors = [];
  const pageErrors = [];
  const unexpectedHttpErrors = [];
  const intentionalOffline = new WeakSet();
  let loggedIn = false;

  const browser = await chromium.launch({
    headless: true,
    executablePath: fs.existsSync(CHROMIUM_EXEC) ? CHROMIUM_EXEC : undefined,
  });

  const context = await browser.newContext({
    viewport: { width: 1440, height: 960 },
    acceptDownloads: true,
  });
  const page = await context.newPage();
  const sseProxy = await createSseFaultProxy(BASE_URL);

  const attachListeners = (p) => {
    p.on('console', (msg) => {
      if (msg.type() === 'error') {
        const txt = msg.text();
        if (intentionalOffline.has(p) && msg.location().url.startsWith(sseProxy.origin) &&
          (txt.includes('net::ERR_') || txt.includes('503'))) return;
        if (!txt.startsWith('Failed to load resource: the server responded with a status of')) {
          consoleErrors.push(txt);
        }
      }
    });
    p.on('pageerror', (err) => {
      pageErrors.push(String(err));
    });
    p.on('response', (res) => {
      const status = res.status();
      const url = res.url();
      if (intentionalOffline.has(p) && url.startsWith(sseProxy.origin) && status === 503) return;
      if (status >= 500) {
        unexpectedHttpErrors.push(`${status} ${url}`);
      } else if (status >= 400) {
        const isExpectedPreLoginAuth = !loggedIn && status === 401 && url.includes('/api/v1/auth/me');
        const isFavicon = status === 404 && url.endsWith('/favicon.ico');
        const isIntentionalPdf404 = status === 404 && url.includes('/api/v1/evidence/') && url.endsWith('/pdf');
        if (!isExpectedPreLoginAuth && !isFavicon && !isIntentionalPdf404) {
          unexpectedHttpErrors.push(`${status} ${url}`);
        }
      }
    });
  };
  attachListeners(page);

  const screenshots = [];

  try {
    // 1. Login and verify capabilities
    await page.goto(`${BASE_URL}/login`, { waitUntil: 'networkidle' });
    await page.locator('input[data-testid="login-username"], [data-testid="login-username"] input').first().fill(E2E_USERNAME);
    await page.locator('input[data-testid="login-password"], [data-testid="login-password"] input').first().fill(E2E_PASSWORD);
    await Promise.all([
      page.waitForURL('**/buildings'),
      page.locator('[data-testid="login-submit"]').click(),
    ]);
    loggedIn = true;

    await page.locator('[data-testid="current-user-pill"]').waitFor({ state: 'visible' });
    const userPillText = await page.locator('[data-testid="current-user-pill"]').innerText();
    assert(userPillText.includes(E2E_USERNAME), `Expected ${E2E_USERNAME} in user pill, got: ${userPillText}`);
    const orgScopeText = await page.locator('[data-testid="current-user-pill"] .org-scope').innerText();
    assert(!orgScopeText.includes(FORBIDDEN_ORG_CODE), `org_code leaked in org-scope: ${orgScopeText}`);

    await page.locator('[data-testid="mode-capability-tag"]').waitFor({ state: 'visible' });
    const capTagText = await page.locator('[data-testid="mode-capability-tag"]').innerText();
    assert(capTagText.includes('多轨原型模式'), `Expected prototype mode tag, got: ${capTagText}`);

    // 2. Page 1: Search & select Building A, check applicable editions, abolished warning, unknown-date section
    await page.locator('input[data-testid="building-search-input"], [data-testid="building-search-input"] input').first().fill(BUILDING_A_SEARCH);
    await page.locator('[data-testid="building-search-btn"]').click();
    await page.waitForTimeout(400);
    const bAItem = page.locator('[data-testid^="building-item-"]').filter({ hasText: BUILDING_A_LABEL }).first();
    await bAItem.waitFor({ state: 'visible' });
    await bAItem.click();

    await page.locator('[data-testid="timeline-track-filter"]').getByText('全部轨道').click();
    await page.locator('[data-testid="applicable-editions-box"]').waitFor({ state: 'visible' });
    const appEdsTxt = await page.locator('[data-testid="applicable-editions-box"]').innerText();
    assert(appEdsTxt.includes('272') && appEdsTxt.includes('637-2024'), `Missing active editions: ${appEdsTxt}`);

    await page.locator('[data-testid="abolished-edition-notice"]').waitFor({ state: 'visible' });
    const abolTxt = await page.locator('[data-testid="abolished-edition-notice"]').innerText();
    assert(
      abolTxt.includes('已废止，仅作历史说明') && abolTxt.includes('DB11/T 637-2024'),
      `Missing abolished notice or current successor: ${abolTxt}`
    );

    if ((await page.locator('[data-testid="unknown-date-section"]').count()) > 0) {
      const unkTxt = await page.locator('[data-testid="unknown-date-section"]').innerText();
      assert(unkTxt.includes('日期未知（不伪造日期）'), 'Missing unknown-date label');
    }

    // Select both repair_fund and safety tracks
    const trackCheckboxes = page.locator('[data-testid="case-tracks-selector"] .el-checkbox');
    const cbCount = await trackCheckboxes.count();
    assert(cbCount >= 2, `Expected at least 2 track checkboxes, got ${cbCount}`);
    for (let i = 0; i < cbCount; i++) {
      const cb = trackCheckboxes.nth(i);
      const isChecked = await cb.evaluate((el) => el.classList.contains('is-checked'));
      if (!isChecked) {
        await cb.click();
      }
    }
    await page.locator('input[data-testid="building-case-desc-input"], [data-testid="building-case-desc-input"] input').first().fill('A楼外墙又脱落，是否维修后复发？');
    screenshots.push(await shot(page, '01_buildings_multitrack_abolished.png'));

    await Promise.all([
      page.waitForURL(/\/cases\/\d+$/),
      page.locator('[data-testid="start-case-btn"]').click(),
    ]);
    const caseAUrl = page.url();
    const caseAId = caseAUrl.match(/\/cases\/(\d+)$/)?.[1];
    assert(caseAId, `Could not parse caseAId from ${caseAUrl}`);

    // 3. Multi-window SSE connection: open Window 2 on the same Case A
    const page2 = await context.newPage();
    attachListeners(page2);
    await page2.addInitScript((origin) => {
      const NativeEventSource = window.EventSource;
      window.EventSource = class extends NativeEventSource {
        constructor(url, options) {
          const parsed = new URL(url, location.href);
          super(/^\/api\/v1\/cases\/\d+\/events$/.test(parsed.pathname)
            ? `${origin}${parsed.pathname}${parsed.search}` : url, options);
        }
      };
    }, sseProxy.origin);
    await page2.goto(caseAUrl, { waitUntil: 'networkidle' });
    await page.locator('[data-testid="sse-status-tag"]').waitFor({ state: 'visible' });
    await page2.locator('[data-testid="sse-status-tag"]').waitFor({ state: 'visible' });
    await page.waitForFunction(
      () => document.querySelector('[data-testid="sse-status-tag"]')?.textContent?.includes('SSE 实时同步'),
      null,
      { timeout: 15000 }
    );
    await page2.waitForFunction(
      () => document.querySelector('[data-testid="sse-status-tag"]')?.textContent?.includes('SSE 实时同步'),
      null,
      { timeout: 15000 }
    );

    // 4. Question 1: Ask recurrence without completion evidence
    await page.locator('[data-testid="quick-recurrence-btn"]').click();
    await page.locator('[data-testid="structured-separation"]').waitFor({ state: 'visible' });
    assert((await page.locator('[data-testid="emergency-alert"]').count()) === 0, 'Q1 initial must NOT trigger emergency alert');
    const streamTxt1 = await page.locator('[data-testid="message-stream"]').innerText();
    assert(streamTxt1.includes('无法确认'), `Expected 无法确认 in Q1 answer, got: ${streamTxt1}`);
    const sepTxt1 = await page.locator('[data-testid="structured-separation"]').innerText();
    assert(sepTxt1.includes('完工') && sepTxt1.includes('复查'), `Expected missing completion/review materials in Q1: ${sepTxt1}`);
    assert(!sepTxt1.includes(BUILDING_B_UNIQUE_MARKER), 'Building B unique record leaked into Case A!');

    // Answer Tier-1 questions sequentially across rounds so we hit q_completion_or_review_record="有相关记录（待线下核验原件）"
    await answerTierQuestionIfPresent(page, 'q_active_falling_risk', '否（无即时险情）');
    await answerTierQuestionIfPresent(page, 'q_building_subject_confirmed', '是（仅针对本楼幢）');
    await answerTierQuestionIfPresent(page, 'q_damage_part', '外墙/饰面砖/抹灰层');
    await answerTierQuestionIfPresent(page, 'q_within_warranty', '否（已过保修期）');
    await answerTierQuestionIfPresent(page, 'q_is_common_part', '是（属于共用部位）');
    await answerTierQuestionIfPresent(page, 'q_improper_use', '否（自然老化/非人为）');
    await answerTierQuestionIfPresent(page, 'q_completion_or_review_record', '有相关记录（待线下核验原件）');
    await answerTierQuestionIfPresent(page, 'q_same_part_confirmed', '是（确认同一部位）');
    await answerTierQuestionIfPresent(page, 'q_involves_load_bearing', '否（仅非承重/围护饰面）');

    const fvBeforeCorrection = (await page.locator('[data-testid="fact-version-tag"]').innerText()).trim();

    // Verify Window 2 automatically synced to same fact_version via SSE!
    await page2.waitForFunction(
      (expected) => document.querySelector('[data-testid="fact-version-tag"]')?.textContent?.trim() === expected,
      fvBeforeCorrection,
      { timeout: 15000 }
    );

    // Check Right Tab 2: Inference & separated AI crosscheck
    await page.locator('.el-tabs__item', { hasText: '推断与历史分布' }).click();
    await page.locator('[data-testid="inference-track-repair_fund"]').waitFor({ state: 'visible' });
    await page.locator('[data-testid="inference-track-safety"]').waitFor({ state: 'visible' });
    await page.locator('[data-testid="ai-crosscheck-section"]').waitFor({ state: 'visible' });
    const infPanelTxt = await page.locator('[data-testid="inference-panel"]').innerText();
    assert(infPanelTxt.includes('AI 初判，待核验'), 'Missing AI 初判，待核验 label');
    assert(
      !infPanelTxt.includes('一致准确率') && !infPanelTxt.includes('模型准确率'),
      'Inference/AI panel must NOT label agreement as 准确率'
    );
    assert(!infPanelTxt.includes(BUILDING_B_UNIQUE_MARKER), 'Building B unique record leaked into Case A inference');

    // Check Right Tab 4: Standards search & unverified clause PDF disabled
    await page.locator('.el-tabs__item', { hasText: '证据溯源' }).click();
    await page.locator('input[data-testid="standards-search-input"], [data-testid="standards-search-input"] input').first().fill('4.9.9');
    await page.locator('[data-testid="standards-search-btn"]').click();
    await page.waitForTimeout(400);
    const stdDefaultTxt = await page.locator('[data-testid="standards-search-results"]').innerText();
    assert(stdDefaultTxt.includes('未检索到'), `Unverified 4.9.9 should be excluded by default, got: ${stdDefaultTxt}`);

    // Toggle "含未核条文" and verify 4.9.9 shows up WITHOUT clickable PDF link
    await page.locator('.std-search-filters .el-checkbox', { hasText: '含未核条文' }).click();
    await page.locator('[data-testid="standards-search-btn"]').click();
    await page.waitForTimeout(400);
    const stdResTxt = await page.locator('[data-testid="standards-search-results"]').innerText();
    assert(stdResTxt.includes('4.9.9') && stdResTxt.includes('禁用 PDF 链接'), `Expected unverified 4.9.9 disabled PDF notice, got: ${stdResTxt}`);
    assert((await page.locator('[data-testid="standards-search-results"] a').count()) === 0, 'Unverified clause must not render clickable PDF link');

    // Search verified clause 4.5.1
    await page.locator('input[data-testid="standards-search-input"], [data-testid="standards-search-input"] input').first().fill('4.5.1');
    await page.locator('[data-testid="standards-search-btn"]').click();
    await page.waitForTimeout(500);
    const std451Txt = await page.locator('[data-testid="standards-search-results"]').innerText();
    assert(std451Txt.includes('4.5.1') && std451Txt.includes('PDF 第 4 页'), `Expected verified 4.5.1 PDF link, got: ${std451Txt}`);

    await page.locator('.el-tabs__item', { hasText: '已确认事实与缺口' }).click();
    screenshots.push(await shot(page, '02_case_qa_recurrence_and_tabs.png'));

    // 5. Page 3: Freeze Rev #1 (before correction) & download PDF + DOCX
    await Promise.all([
      page.waitForURL(new RegExp(`/cases/${caseAId}/report`)),
      page.locator('[data-testid="go-report-btn"]').click(),
    ]);
    await page.locator('[data-testid="report-disclaimer-bar"]').waitFor({ state: 'visible' });
    const revStatusTxt = await page.locator('[data-testid="review-status-tag"]').innerText();
    assert(revStatusTxt.includes('unreviewed'), `Expected unreviewed tag, got ${revStatusTxt}`);

    const revision1 = await freezeAndWaitForNewRevision(page, caseAId);

    const rev1ShaText = await page.locator('[data-testid="pdf-sha256"]').innerText();
    const rev1Sha = rev1ShaText.replace('PDF SHA-256:', '').trim();
    assert(rev1Sha.length === 64, `Expected 64-char SHA-256 for Rev 1, got: ${rev1ShaText}`);
    await page.locator('[data-testid="report-abolished-warnings"]').waitFor({ state: 'visible' });
    await page.locator('[data-testid="section-track-sections"]').waitFor({ state: 'visible' });
    await page.locator('[data-testid="report-track-repair_fund"]').waitFor({ state: 'visible' });
    await page.locator('[data-testid="report-track-safety"]').waitFor({ state: 'visible' });
    assert((await page.locator('[data-testid="report-emergency-banner"]').count()) === 0, 'Rev 1 must NOT show emergency banner');

    const rev1PdfInfo = await downloadReportViaButton(page, 'download-pdf-btn', path.join(ARTIFACT_DIR, 'case_a_rev1.pdf'), '%PDF-');
    assert(rev1PdfInfo.sha256 === rev1Sha, `Rev 1 downloaded PDF SHA mismatch: ${rev1PdfInfo.sha256} vs ${rev1Sha}`);
    const rev1DocxInfo = await downloadReportViaButton(page, 'download-docx-btn', path.join(ARTIFACT_DIR, 'case_a_rev1.docx'), 'PK');
    screenshots.push(await shot(page, '03_report_rev1_ready.png'));

    // 6. Question 2: Next-day reload recovery + correct "修过" -> "只报修" (无完工/复查记录) + SSE offline reconnect on Window 2
    await page.getByRole('button', { name: '返回问答工作台' }).click();
    await page.waitForURL(`**/cases/${caseAId}`);
    await page.reload({ waitUntil: 'networkidle' });
    await page.locator('[data-testid="fact-version-tag"]').waitFor({ state: 'visible' });
    const fvAfterReload = (await page.locator('[data-testid="fact-version-tag"]').innerText()).trim();
    assert(fvAfterReload === fvBeforeCorrection, `Expected ${fvBeforeCorrection} after reload, got ${fvAfterReload}`);

    // Close Window 2's actual SSE transport; offline emulation alone leaves
    // established Chromium SSE sockets alive and does not test reconnection.
    assert(sseProxy.connections > 0, 'Window 2 must have a live SSE transport before disconnect');
    const attemptsBeforeDisconnect = sseProxy.attempts.length;
    intentionalOffline.add(page2);
    sseProxy.disconnect();
    await page2.waitForFunction(
      () => document.querySelector('[data-testid="sse-status-tag"]')?.textContent?.includes('重连中'),
      null, { timeout: 15000 }
    );
    const editBtn = page.locator('[data-testid="edit-fact-q_completion_or_review_record-无完工/复查记录"]');
    await editBtn.waitFor({ state: 'visible' });
    await editBtn.click();
    await page.waitForFunction(
      (prev) => {
        const el = document.querySelector('[data-testid="fact-version-tag"]');
        return el && el.textContent && el.textContent.trim() !== prev.trim();
      },
      fvAfterReload,
      { timeout: 10000 }
    );
    const fvAfterCorrection = (await page.locator('[data-testid="fact-version-tag"]').innerText()).trim();
    await page.locator('[data-testid="case-workspace"][data-state-ready="true"]').waitFor({ state: 'visible' });
    sseProxy.resume();
    await page2.waitForFunction(
      (expected) => document.querySelector('[data-testid="fact-version-tag"]')?.textContent?.trim() === expected,
      fvAfterCorrection,
      { timeout: 15000 }
    );
    assert(sseProxy.attempts.slice(attemptsBeforeDisconnect).some((attempt) => !attempt.blocked && attempt.cursor),
      'SSE reconnect must establish a new transport with its last event cursor');
    intentionalOffline.delete(page2);
    // Test Window 2 reload (reconnecting EventSource with fresh snapshot) retains exact state
    await page2.reload({ waitUntil: 'networkidle' });
    await page2.waitForFunction(
      (expected) => document.querySelector('[data-testid="fact-version-tag"]')?.textContent?.trim() === expected,
      fvAfterCorrection,
      { timeout: 15000 }
    );
    screenshots.push(await shot(page, '04_case_qa_corrected_fact.png'));

    // 7. Question 3: Mention neighbor Building B -> Clarification card -> Compare Reference
    const factsCountBeforeB = await page.locator('[data-testid="facts-list"] .fact-item').count();
    await page.locator('input[data-testid="message-input"], [data-testid="message-input"] input').first().fill('隔壁B楼也有裂缝');
    await page.locator('[data-testid="send-message-btn"]').click();
    await page.locator('[data-testid="building-clarification-card"]').waitFor({ state: 'visible', timeout: 10000 });
    const factsCountDuringClar = await page.locator('[data-testid="facts-list"] .fact-item').count();
    assert(factsCountDuringClar === factsCountBeforeB, 'Facts must NOT be polluted before clarification choice');

    await page.locator('[data-testid="clarify-compare-btn"]').click();
    await page.waitForTimeout(600);
    assert((await page.locator('[data-testid="building-clarification-card"]').count()) === 0, 'Clarification card should resolve');
    const factsCountAfterClar = await page.locator('[data-testid="facts-list"] .fact-item').count();
    assert(factsCountAfterClar === factsCountBeforeB, 'Compare reference must NOT pollute A facts');

    await page.locator('.el-tabs__item', { hasText: '邻楼参考' }).click();
    await page.locator('[data-testid="neighbor-references-list"]').waitFor({ state: 'visible' });
    await page.locator('[data-testid="open-neighbor-0"]').click();
    await page.locator('[data-testid="evidence-neighbor-alias"]').waitFor({ state: 'visible' });
    const nbAlias = await page.locator('[data-testid="evidence-neighbor-alias"]').innerText();
    const nbSum = await page.locator('[data-testid="evidence-neighbor-summary"]').innerText();
    assert(nbAlias.includes('邻楼参考') && nbSum.length > 0, `Invalid neighbor drawer: ${nbAlias} / ${nbSum}`);
    screenshots.push(await shot(page, '05_case_qa_neighbor_clarified.png'));
    await page.keyboard.press('Escape');
    await page.waitForTimeout(250);

    // 7b. Freeze Rev #2 (Corrected "无" + Neighbor Reference)
    await Promise.all([
      page.waitForURL(new RegExp(`/cases/${caseAId}/report`)),
      page.locator('[data-testid="go-report-btn"]').click(),
    ]);
    const revision2 = await freezeAndWaitForNewRevision(page, caseAId, revision1);
    await page.locator('[data-testid="section-neighbor-references"]').waitFor({ state: 'visible' });
    assert((await page.locator('[data-testid="report-emergency-banner"]').count()) === 0, 'Rev 2 must NOT show emergency banner');
    const rev2ShaText = await page.locator('[data-testid="pdf-sha256"]').innerText();
    const rev2Sha = rev2ShaText.replace('PDF SHA-256:', '').trim();
    assert(rev2Sha.length === 64 && rev2Sha !== rev1Sha, 'Rev 2 PDF SHA must differ from Rev 1');

    const rev2PdfInfo = await downloadReportViaButton(page, 'download-pdf-btn', path.join(ARTIFACT_DIR, 'case_a_rev2.pdf'), '%PDF-');
    assert(rev2PdfInfo.sha256 === rev2Sha, 'Rev 2 PDF SHA mismatch');
    const rev2DocxInfo = await downloadReportViaButton(page, 'download-docx-btn', path.join(ARTIFACT_DIR, 'case_a_rev2.docx'), 'PK');
    screenshots.push(await shot(page, '06_report_rev2_corrected_neighbor.png'));

    // 8. Return to Q&A and trigger active emergency danger -> Alert at top & no photo/measure questions
    await page.getByRole('button', { name: '返回问答工作台' }).click();
    await page.waitForURL(`**/cases/${caseAId}`);
    await page.locator('input[data-testid="message-input"], [data-testid="message-input"] input').first().fill('外墙墙皮正在往下掉块，且楼体明显倾斜');
    await page.locator('[data-testid="send-message-btn"]').click();
    await page.locator('[data-testid="emergency-alert"]').waitFor({ state: 'visible', timeout: 10000 });
    const emgAlertTxt = await page.locator('[data-testid="emergency-alert"]').innerText();
    assert(emgAlertTxt.includes('撤离') && emgAlertTxt.includes('严禁'), `Unexpected emergency alert: ${emgAlertTxt}`);
    // Ensure evidence-gathering Tier 2 questions (e.g. crack width) are NOT active
    assert((await page.locator('[data-testid="question-card-q_crack_width_bin"]').count()) === 0, 'Emergency must stop crack width question');
    screenshots.push(await shot(page, '07_case_qa_emergency.png'));

    // 9. Page 3: Freeze Rev #3 (Emergency) & verify Rev #1 SHA-256 unchanged
    await Promise.all([
      page.waitForURL(new RegExp(`/cases/${caseAId}/report`)),
      page.locator('[data-testid="go-report-btn"]').click(),
    ]);
    const revision3 = await freezeAndWaitForNewRevision(page, caseAId, revision2);

    await page.locator('[data-testid="report-emergency-banner"]').waitFor({ state: 'visible' });
    const rev3ShaText = await page.locator('[data-testid="pdf-sha256"]').innerText();
    const rev3Sha = rev3ShaText.replace('PDF SHA-256:', '').trim();
    assert(rev3Sha.length === 64 && rev3Sha !== rev1Sha && rev3Sha !== rev2Sha, 'Rev 3 PDF SHA must differ from Rev 1 and Rev 2');

    const rev3PdfInfo = await downloadReportViaButton(page, 'download-pdf-btn', path.join(ARTIFACT_DIR, 'case_a_rev3_emergency.pdf'), '%PDF-');
    assert(rev3PdfInfo.sha256 === rev3Sha, 'Rev 3 PDF SHA mismatch');
    const rev3DocxInfo = await downloadReportViaButton(page, 'download-docx-btn', path.join(ARTIFACT_DIR, 'case_a_rev3_emergency.docx'), 'PK');

    // Field review panel must stay disabled / unreviewed for analyst when write disabled
    await page.locator('[data-testid="field-review-panel"]').waitFor({ state: 'visible' });
    await page.locator('[data-testid="field-review-disabled-notice"]').waitFor({ state: 'visible' });

    // Switch back to Revision #1 and re-download PDF to confirm byte-for-byte immutability
    await page.locator('[data-testid="revision-select"]').click();
    await page.locator('.el-select-dropdown__item').filter({ hasText: '修订 #1' }).click();
    await page.waitForTimeout(400);
    const rev1ShaAfter = await page.locator('[data-testid="pdf-sha256"]').innerText();
    assert(rev1ShaAfter.includes(rev1Sha), `Rev 1 SHA changed in UI: ${rev1ShaAfter} vs ${rev1Sha}`);
    const rev1Redownload = await downloadReportViaButton(page, 'download-pdf-btn', path.join(ARTIFACT_DIR, 'case_a_rev1_redownload.pdf'), '%PDF-');
    assert(rev1Redownload.sha256 === rev1Sha, `Rev 1 re-downloaded PDF SHA changed! ${rev1Redownload.sha256} vs ${rev1Sha}`);
    screenshots.push(await shot(page, '08_report_rev3_emergency_and_rev1_immutable.png'));

    // 10. Unmatched building new case creation from Page 1
    await page.locator('nav.stage-nav').getByRole('button', { name: '1. 楼幢档案' }).click();
    await page.waitForURL(/\/buildings/);
    await page.locator('[data-testid="open-unmatched-case-btn"]').click();
    await page.locator('[data-testid="unmatched-desc-input"]').waitFor({ state: 'visible' });
    await page.locator('input[data-testid="unmatched-desc-input"], [data-testid="unmatched-desc-input"] input, textarea[data-testid="unmatched-desc-input"], [data-testid="unmatched-desc-input"] textarea').first().fill('未匹配台账新楼外墙裂缝检查');
    await Promise.all([
      page.waitForURL(/\/cases\/\d+$/),
      page.locator('[data-testid="create-unmatched-case-submit"]').click(),
    ]);
    const unmatchedCaseId = page.url().match(/\/cases\/(\d+)$/)?.[1];
    assert(unmatchedCaseId && unmatchedCaseId !== caseAId, 'Unmatched case creation failed');
    screenshots.push(await shot(page, '09_unmatched_building_case.png'));

    // 11. Neighbor "new case" enters a separate selection step and preserves A facts.
    await page.goto(caseAUrl, { waitUntil: 'networkidle' });
    const beforeNeighbor = await (await context.request.get(`${BASE_URL}/api/v1/cases/${caseAId}`)).json();
    await page.locator('[data-testid="message-input"] input, input[data-testid="message-input"]').first().fill('隔壁B楼也有裂缝');
    await page.locator('[data-testid="send-message-btn"]').click();
    await page.locator('[data-testid="building-clarification-card"]').waitFor({ state: 'visible' });
    const unexpectedNeighborWrites = [];
    const collectNeighborWrites = (req) => {
      if (req.method() === 'POST' && /\/api\/v1\/(cases|conversations)(\/|$)/.test(new URL(req.url()).pathname)) {
        unexpectedNeighborWrites.push(req.url());
      }
    };
    page.on('request', collectNeighborWrites);
    await page.locator('[data-testid="clarify-new-case-btn"]').click();
    await page.waitForURL(/\/buildings\?.*newCase=1/);
    await page.locator('[data-testid="independent-case-step"]').waitFor({ state: 'visible' });
    page.off('request', collectNeighborWrites);
    assert(unexpectedNeighborWrites.length === 0, 'New-case navigation must not write A or pretend to create B');
    await page.locator('[data-testid^="building-item-"]').first().waitFor({ state: 'visible' });
    const candidate = page.locator('[data-testid^="building-item-"]');
    const candidateIds = await candidate.evaluateAll((elements) => elements.map((el) => el.dataset.testid.replace('building-item-', '')));
    const buildingBId = candidateIds.find((id) => id !== String(beforeNeighbor.building_id));
    assert(buildingBId, 'Independent creation requires another authorized building');
    await page.locator(`[data-testid="building-item-${buildingBId}"]`).click();
    const [newCaseResponse] = await Promise.all([
      page.waitForResponse((res) => res.request().method() === 'POST' && new URL(res.url()).pathname === '/api/v1/cases'),
      page.locator('[data-testid="start-case-btn"]').click(),
    ]);
    assert(newCaseResponse.ok(), `Independent creation failed: ${newCaseResponse.status()}`);
    const independentCase = await newCaseResponse.json();
    assert(String(independentCase.case_id) !== String(caseAId), 'Independent case reused A');
    await page.waitForURL(`**/cases/${independentCase.case_id}`);
    const afterNeighbor = await (await context.request.get(`${BASE_URL}/api/v1/cases/${caseAId}`)).json();
    const newCaseDetail = await (await context.request.get(`${BASE_URL}/api/v1/cases/${independentCase.case_id}`)).json();
    assert(afterNeighbor.fact_version === beforeNeighbor.fact_version &&
      JSON.stringify(afterNeighbor.facts) === JSON.stringify(beforeNeighbor.facts), 'Independent creation changed A facts');
    assert(String(newCaseDetail.building_id) === buildingBId && newCaseDetail.facts.length === 0,
      'Independent B must have its own identity and must not inherit A facts');
    screenshots.push(await shot(page, '10_neighbor_independent_case.png'));

    await page2.close();

    assert(consoleErrors.length === 0, `Browser console errors: ${consoleErrors.join(' | ')}`);
    assert(pageErrors.length === 0, `Browser page errors: ${pageErrors.join(' | ')}`);
    assert(unexpectedHttpErrors.length === 0, `Unexpected HTTP errors: ${unexpectedHttpErrors.join(' | ')}`);

    const summary = {
      status: 'ok',
      case_a_id: Number(caseAId),
      unmatched_case_id: Number(unmatchedCaseId),
      independent_neighbor_case_id: independentCase.case_id,
      created_revision_ids: [revision1.revision_id, revision2.revision_id, revision3.revision_id],
      sse_reconnect_attempts: sseProxy.attempts,
      rev1_pdf: rev1PdfInfo,
      rev1_redownload_pdf: rev1Redownload,
      rev1_docx: rev1DocxInfo,
      rev2_pdf: rev2PdfInfo,
      rev2_docx: rev2DocxInfo,
      rev3_pdf: rev3PdfInfo,
      rev3_docx: rev3DocxInfo,
      screenshots,
      screenshots_dir: ARTIFACT_DIR,
    };
    fs.writeFileSync(path.join(ARTIFACT_DIR, 'wave04_browser_summary.json'), JSON.stringify(summary, null, 2));
    console.log(JSON.stringify(summary));
  } catch (error) {
    await shot(page, 'browser_failure.png').catch(() => {});
    fs.writeFileSync(path.join(ARTIFACT_DIR, 'browser_failure.json'), JSON.stringify({
      error: String(error), url: page.url(), consoleErrors, pageErrors, unexpectedHttpErrors,
      sse_attempts: sseProxy.attempts,
    }, null, 2));
    throw error;
  } finally {
    await browser.close();
    await sseProxy.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
