import { execFileSync } from 'node:child_process';
const workerContainer = process.env.HOUSE_WORKER_CONTAINER || 'house-safety-report-worker';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { isCreatedRevisionReady, validateCreatedRevision } from '../../web/tests/revisionAssertions.mjs';

const require = createRequire(import.meta.url);
const { chromium } = require('/Users/huangtao/.npm-global/lib/node_modules/@playwright/cli/node_modules/playwright');

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173';
const ARTIFACT_DIR = process.env.E2E_ARTIFACT_DIR;
if (!ARTIFACT_DIR) {
  throw new Error('E2E_ARTIFACT_DIR must be set to a run-unique artifact directory');
}
const REPO_ROOT = path.resolve('.');
const CHROMIUM_EXEC =
  process.env.PLAYWRIGHT_EXECUTABLE_PATH ||
  '/Users/huangtao/Library/Caches/ms-playwright/chromium-1248/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing';

fs.mkdirSync(ARTIFACT_DIR, { recursive: true });

function assert(cond, msg) {
  if (!cond) {
    throw new Error(`E2E Assertion failed: ${msg}`);
  }
}

async function shot(page, name) {
  const outPath = path.join(ARTIFACT_DIR, name);
  await page.screenshot({ path: outPath, fullPage: true });
  return outPath;
}

async function downloadReportPdfViaButton(page, destPath) {
  const [download] = await Promise.all([
    page.waitForEvent('download', { timeout: 20000 }),
    page.locator('[data-testid="download-pdf-btn"]').click(),
  ]);
  await download.saveAs(destPath);
  const buf = fs.readFileSync(destPath);
  assert(buf.slice(0, 5).toString() === '%PDF-', `Downloaded file ${destPath} must start with %PDF-`);
  return {
    bytes: buf.length,
    sha256: crypto.createHash('sha256').update(buf).digest('hex'),
  };
}

async function freezeRevision(page, caseId, previous = null) {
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
    assert(response.status() === 202, `Freeze must return 202, got ${response.status()}`);
    const revision = diagnostic.response;
    const detailResponse = await page.request.get(`${BASE_URL}/api/v1/report-revisions/${revision.revision_id}`);
    assert(detailResponse.ok(), `Created revision lookup failed: ${detailResponse.status()}`);
    diagnostic.detail = await detailResponse.json();
    validateCreatedRevision({ status: response.status(), request: diagnostic.request,
      revision, caseId, previous, detail: diagnostic.detail });
    return revision;
  } catch (error) {
    diagnostic.error = String(error);
    diagnostic.screenshot = await shot(page, `freeze_failed_case_${caseId}.png`).catch(() => null);
    fs.writeFileSync(path.join(ARTIFACT_DIR, `freeze_failed_case_${caseId}.json`), JSON.stringify(diagnostic, null, 2));
    throw error;
  }
}

async function waitForCreatedRevisionReady(page, revision, timeout = 45000) {
  await page.waitForFunction(isCreatedRevisionReady,
    { revisionId: revision.revision_id, revisionNo: revision.revision_no }, { timeout });
}

async function main() {
  const consoleErrors = [];
  const pageErrors = [];
  const unexpectedHttpErrors = [];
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

  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      const txt = msg.text();
      if (!txt.startsWith('Failed to load resource: the server responded with a status of')) {
        consoleErrors.push(txt);
      }
    }
  });
  page.on('pageerror', (err) => {
    pageErrors.push(String(err));
  });
  page.on('response', (res) => {
    const status = res.status();
    const url = res.url();
    if (status >= 500) {
      unexpectedHttpErrors.push(`${status} ${url}`);
    } else if (status >= 400) {
      const isExpectedPreLoginAuth = !loggedIn && status === 401 && url.includes('/api/v1/auth/me');
      const isFavicon = status === 404 && url.endsWith('/favicon.ico');
      if (!isExpectedPreLoginAuth && !isFavicon) {
        unexpectedHttpErrors.push(`${status} ${url}`);
      }
    }
  });

  try {
    // 1. Login as org01029
    await page.goto(`${BASE_URL}/login`, { waitUntil: 'networkidle' });
    await page.locator('input[data-testid="login-username"], [data-testid="login-username"] input').first().fill('org01029');
    await page.locator('input[data-testid="login-password"], [data-testid="login-password"] input').first().fill('Pilot01029!');
    await Promise.all([
      page.waitForURL('**/buildings'),
      page.locator('[data-testid="login-submit"]').click(),
    ]);
    loggedIn = true;
    await page.locator('[data-testid="current-user-pill"]').waitFor({ state: 'visible' });
    const userPillText = await page.locator('[data-testid="current-user-pill"]').innerText();
    assert(userPillText.includes('org01029'), `Expected org01029 in user pill, got: ${userPillText}`);
    const orgScopeText = await page.locator('[data-testid="current-user-pill"] .org-scope').innerText();
    assert(!orgScopeText.includes('01029'), `org_code must stay masked in org-scope, got: ${orgScopeText}`);

    // 2. Unknown-date building check under org 01029
    await page.locator('input[data-testid="building-search-input"], [data-testid="building-search-input"] input').first().fill('日期未知');
    await page.locator('[data-testid="building-search-btn"]').click();
    await page.waitForTimeout(400);
    const unkBuildings = page.locator('[data-testid^="building-item-"]');
    const unkCount = await unkBuildings.count();
    assert(unkCount >= 1, 'Expected at least 1 org 01029 building with unknown-date event');
    await unkBuildings.first().click();
    await page.locator('[data-testid="timeline-track-filter"]').getByText('全部轨道').click();
    await page.locator('[data-testid="unknown-date-section"]').waitFor({ state: 'visible', timeout: 10000 });
    const unkSecText = await page.locator('[data-testid="unknown-date-section"]').innerText();
    assert(unkSecText.includes('日期未知（不伪造日期）'), 'Missing unknown-date label');
    await shot(page, '01_unknown_date_timeline.png');

    // 3. Select S0 pilot A 楼 & open K9 excerpt drawer
    await page.locator('input[data-testid="building-search-input"], [data-testid="building-search-input"] input').first().fill('试点 A');
    await page.locator('[data-testid="building-search-btn"]').click();
    await page.waitForTimeout(400);
    const s0Item = page.locator('[data-testid^="building-item-"]').filter({ hasText: '试点 A 楼' }).first();
    await s0Item.waitFor({ state: 'visible' });
    await s0Item.click();
    await page.locator('[data-testid="timeline-track-filter"]').getByText('维修资金轨道').click();
    await page.locator('[data-testid="selected-building-title"]').waitFor({ state: 'visible' });
    const selTitle = await page.locator('[data-testid="selected-building-title"]').innerText();
    assert(selTitle.includes('试点 A 楼'), `Expected 试点 A 楼, got: ${selTitle}`);

    await page.locator('[data-testid="timeline-evidence-K9"]').click();
    await page.locator('[data-testid="evidence-cell-value"]').waitFor({ state: 'visible' });
    const k9Val = await page.locator('[data-testid="evidence-cell-value"]').innerText();
    assert(k9Val.includes('2023-11-16'), `Expected K9=2023-11-16, got: ${k9Val}`);
    await shot(page, '02_buildings_s0_drawer.png');
    await page.keyboard.press('Escape');
    await page.waitForTimeout(250);

    // 4. Case A (S0-A history playback -> freeze & browser PDF download BEFORE Case B)
    await Promise.all([
      page.waitForURL(/\/cases\/\d+$/),
      page.locator('[data-testid="start-case-btn"]').click(),
    ]);
    const caseAUrl = page.url();
    const caseAId = caseAUrl.match(/\/cases\/(\d+)$/)?.[1];
    assert(caseAId, `Could not parse caseAId from ${caseAUrl}`);

    await page.locator('[data-testid="quick-history-btn"]').click();
    await page.locator('[data-testid="structured-separation"]').waitFor({ state: 'visible' });
    await page.waitForTimeout(300);
    assert((await page.locator('[data-testid="emergency-alert"]').count()) === 0, 'AD9 must NOT false-trigger emergency alert');
    const sepText = await page.locator('[data-testid="structured-separation"]').innerText();
    assert(sepText.includes('档案记载'), 'Missing 档案记载 block');
    assert(sepText.includes('2023-11-16') && sepText.includes('符合维修条件'), 'Missing S0-A history content');

    // Inspect evidence tab & 272 PDF page links (#page=1, #page=2, #page=4)
    await page.locator('.el-tabs__item', { hasText: '证据溯源' }).click();
    await page.locator('[data-testid="pdf-page-link-4.5.1"]').waitFor({ state: 'visible' });
    const href451 = await page.locator('[data-testid="pdf-page-link-4.5.1"]').getAttribute('href');
    const href23 = await page.locator('[data-testid="pdf-page-link-2.3"]').getAttribute('href');
    const href12 = await page.locator('[data-testid="pdf-page-link-1.2"]').getAttribute('href');
    assert(href451 && href451.includes('#page=4'), `Expected 4.5.1 #page=4, got ${href451}`);
    assert(href23 && href23.includes('#page=2'), `Expected 2.3 #page=2, got ${href23}`);
    assert(href12 && href12.includes('#page=1'), `Expected 1.2 #page=1, got ${href12}`);

    const pdfRes = await page.request.get(`${BASE_URL}${href451.split('#')[0]}`);
    assert(pdfRes.status() === 200, `Expected 200 for 272 PDF stream, got ${pdfRes.status()}`);
    assert((pdfRes.headers()['content-type'] || '').includes('application/pdf'), 'Expected application/pdf');

    await page.locator('[data-testid="open-evidence-4.5.1"]').click();
    await page.locator('[data-testid="evidence-clause-text"]').waitFor({ state: 'visible' });
    const clauseTxt = await page.locator('[data-testid="evidence-clause-text"]').innerText();
    assert(clauseTxt.includes('5年'), `Expected 4.5.1 clause text, got ${clauseTxt}`);
    await shot(page, '03_case_qa_s0a_evidence.png');
    await page.keyboard.press('Escape');
    await page.waitForTimeout(250);

    // P2-01: Freeze & download Case A PDF via browser UI BEFORE switching to Case B
    await Promise.all([
      page.waitForURL(new RegExp(`/cases/${caseAId}/report`)),
      page.locator('[data-testid="go-report-btn"]').click(),
    ]);
    await page.locator('[data-testid="report-disclaimer-bar"]').waitFor({ state: 'visible' });
    const caseARevision = await freezeRevision(page, caseAId);
    await waitForCreatedRevisionReady(page, caseARevision);
    const caseAShaText = await page.locator('[data-testid="pdf-sha256"]').innerText();
    const caseASha = caseAShaText.replace('PDF SHA-256:', '').trim();
    assert(caseASha.length === 64, `Expected 64-char SHA-256 for Case A, got: ${caseAShaText}`);
    assert((await page.locator('[data-testid="report-emergency-banner"]').count()) === 0, 'Case A S0-A must NOT show emergency banner');

    const caseAPdfInfo = await downloadReportPdfViaButton(page, path.join(ARTIFACT_DIR, 'case_a.pdf'));
    assert(caseAPdfInfo.sha256 === caseASha, `Case A downloaded SHA mismatch: ${caseAPdfInfo.sha256} vs ${caseASha}`);
    await shot(page, '04_report_case_a_ready.png');

    // 5. Switch to Case B (S0-B missing evidence + reload recovery + fact correction + emergency)
    await page.locator('nav.stage-nav').getByRole('button', { name: '1. 楼幢档案' }).click();
    await page.waitForURL(/\/buildings/);
    await page.locator('[data-testid="selected-building-title"]').waitFor({ state: 'visible' });
    await Promise.all([
      page.waitForURL(/\/cases\/\d+$/),
      page.locator('[data-testid="start-case-btn"]').click(),
    ]);
    const caseBUrl = page.url();
    const caseBId = caseBUrl.match(/\/cases\/(\d+)$/)?.[1];
    assert(caseBId && caseBId !== caseAId, `Expected new Case B ID != ${caseAId}, got ${caseBId}`);

    await page.locator('[data-testid="quick-recurrence-btn"]').click();
    await page.locator('[data-testid="tier1-questions"]').waitFor({ state: 'visible' });
    assert((await page.locator('[data-testid="emergency-alert"]').count()) === 0, 'S0-B initial query must NOT trigger emergency alert');

    // Answer two Tier 1 questions with "不知道"
    await page.locator('[data-testid="answer-q_completion_or_review_record-不知道"]').click();
    await page.waitForFunction(() => {
      const el = document.querySelector('[data-testid="fact-version-tag"]');
      return el && el.textContent.includes('v2');
    });
    await page.locator('[data-testid="answer-q_same_part_confirmed-不知道"]').click();
    await page.waitForFunction(() => {
      const el = document.querySelector('[data-testid="fact-version-tag"]');
      return el && el.textContent.includes('v3');
    });

    // Reload browser page and verify full state recovery
    await page.locator('[data-testid="case-workspace"][data-state-ready="true"]').waitFor({ state: 'visible' });
    const msgCountBeforeReload = await page.locator('[data-testid="message-stream"] .msg-bubble').count();
    await page.reload({ waitUntil: 'networkidle' });
    await page.locator('[data-testid="fact-version-tag"]').waitFor({ state: 'visible' });
    const fvAfterReload = await page.locator('[data-testid="fact-version-tag"]').innerText();
    assert(fvAfterReload.includes('v3'), `Expected fact version v3 after reload, got ${fvAfterReload}`);
    const msgCountAfterReload = await page.locator('[data-testid="message-stream"] .msg-bubble').count();
    assert(msgCountAfterReload === msgCountBeforeReload, 'Message count changed after reload');

    // Correct fact: q_completion_or_review_record -> 无完工/复查记录
    await page.locator('[data-testid="edit-fact-q_completion_or_review_record-无完工/复查记录"]').click();
    await page.waitForFunction(() => {
      const el = document.querySelector('[data-testid="fact-version-tag"]');
      return el && el.textContent.includes('v4');
    });
    await shot(page, '05_case_b_qa_s0b_facts.png');

    // Page 3 for Case B: Freeze Revision #1 and download via button
    await Promise.all([
      page.waitForURL(new RegExp(`/cases/${caseBId}/report`)),
      page.locator('[data-testid="go-report-btn"]').click(),
    ]);
    await page.locator('[data-testid="report-disclaimer-bar"]').waitFor({ state: 'visible' });
    const revStatusTxt = await page.locator('[data-testid="review-status-tag"]').innerText();
    assert(revStatusTxt.includes('unreviewed'), `Expected unreviewed tag, got ${revStatusTxt}`);

    const caseBRevision1 = await freezeRevision(page, caseBId);
    await waitForCreatedRevisionReady(page, caseBRevision1);
    const rev1ShaText = await page.locator('[data-testid="pdf-sha256"]').innerText();
    const rev1Sha = rev1ShaText.replace('PDF SHA-256:', '').trim();
    assert(rev1Sha.length === 64, `Expected 64-char SHA-256 for Case B rev1, got: ${rev1ShaText}`);
    assert((await page.locator('[data-testid="report-emergency-banner"]').count()) === 0, 'Case B Rev1 must NOT show emergency banner');

    const caseBRev1Info = await downloadReportPdfViaButton(page, path.join(ARTIFACT_DIR, 'case_b_rev1.pdf'));
    assert(caseBRev1Info.sha256 === rev1Sha, 'Case B Rev1 SHA mismatch');
    await shot(page, '06_report_case_b_rev1.png');

    // Return to Case B QA, trigger emergency ("现在正在掉块"), freeze Revision #2 via worker fail + retry
    await page.getByRole('button', { name: '返回问答工作台' }).click();
    await page.waitForURL(`**/cases/${caseBId}`);
    await page.locator('input[data-testid="message-input"], [data-testid="message-input"] input').first().fill('现在正在掉块，外墙饰面砖持续往下掉');
    await page.locator('[data-testid="send-message-btn"]').click();
    await page.locator('[data-testid="emergency-alert"]').waitFor({ state: 'visible' });
    await shot(page, '07_case_b_qa_emergency.png');

    await Promise.all([
      page.waitForURL(new RegExp(`/cases/${caseBId}/report`)),
      page.locator('[data-testid="go-report-btn"]').click(),
    ]);

    execFileSync('docker', ['stop', workerContainer], { stdio: 'inherit' });
    let caseBRevision2;
    try {
      caseBRevision2 = await freezeRevision(page, caseBId, caseBRevision1);
      await page.locator('[data-testid="render-pending-alert"]').waitFor({ state: 'visible', timeout: 10000 });
      assert(await page.locator('[data-testid="download-pdf-btn"]').isDisabled(), 'Download must be disabled while pending');

      const pyFail = [
        'from app.db import get_engine',
        'from app.config import get_settings',
        'from app.services.report_renderer import ReportRenderError',
        'from app.workers import report_worker',
        'report_worker.render_report_pdf = lambda *a, **kw: (_ for _ in ()).throw(ReportRenderError("E2E simulated worker failure"))',
        'assert report_worker.process_next_job(get_engine(), get_settings().report_output_dir)',
      ].join('; ');
      execFileSync(path.join(REPO_ROOT, '.venv/bin/python'), ['-c', pyFail], {
        cwd: REPO_ROOT,
        stdio: 'inherit',
      });

      await page.locator('[data-testid="render-failed-alert"]').waitFor({ state: 'visible', timeout: 10000 });
      await page.locator('[data-testid="retry-render-btn"]').waitFor({ state: 'visible' });
      assert(await page.locator('[data-testid="download-pdf-btn"]').isDisabled(), 'Download must remain disabled when failed');
      await shot(page, '08_report_case_b_failed_retry.png');
    } finally {
      execFileSync('docker', ['start', workerContainer], { stdio: 'inherit' });
    }

    await page.locator('[data-testid="retry-render-btn"]').click();
    await waitForCreatedRevisionReady(page, caseBRevision2, 60000);
    await page.locator('[data-testid="report-emergency-banner"]').waitFor({ state: 'visible' });
    const rev2ShaText = await page.locator('[data-testid="pdf-sha256"]').innerText();
    const rev2Sha = rev2ShaText.replace('PDF SHA-256:', '').trim();
    assert(rev2Sha.length === 64 && rev2Sha !== rev1Sha, 'Case B Rev2 SHA must differ from Rev1');

    const caseBRev2Info = await downloadReportPdfViaButton(page, path.join(ARTIFACT_DIR, 'case_b_rev2_emergency.pdf'));
    assert(caseBRev2Info.sha256 === rev2Sha, 'Case B Rev2 SHA mismatch');
    await shot(page, '09_report_case_b_emergency_ready.png');

    // Switch back to Revision #1 in selector and verify frozen SHA-256 unchanged
    await page.locator('[data-testid="revision-select"]').click();
    await page.locator('.el-select-dropdown__item').filter({ hasText: '修订 #1' }).click();
    await page.waitForTimeout(400);
    const rev1ShaAfterText = await page.locator('[data-testid="pdf-sha256"]').innerText();
    assert(rev1ShaAfterText.includes(rev1Sha), `Rev1 SHA changed! Before=${rev1Sha}, After=${rev1ShaAfterText}`);

    assert(consoleErrors.length === 0, `Browser console errors: ${consoleErrors.join(' | ')}`);
    assert(pageErrors.length === 0, `Browser page errors: ${pageErrors.join(' | ')}`);
    assert(unexpectedHttpErrors.length === 0, `Unexpected HTTP errors: ${unexpectedHttpErrors.join(' | ')}`);

    const summary = {
      status: 'ok',
      case_a_id: Number(caseAId),
      case_a_pdf: caseAPdfInfo,
      case_b_id: Number(caseBId),
      case_b_rev1_pdf: caseBRev1Info,
      case_b_rev2_pdf: caseBRev2Info,
      created_revision_ids: [caseARevision.revision_id, caseBRevision1.revision_id, caseBRevision2.revision_id],
      screenshots_dir: ARTIFACT_DIR,
    };
    fs.writeFileSync(path.join(ARTIFACT_DIR, 'e2e_summary.json'), JSON.stringify(summary, null, 2));
    console.log(JSON.stringify(summary));
  } catch (error) {
    await shot(page, 'browser_failure.png').catch(() => {});
    fs.writeFileSync(path.join(ARTIFACT_DIR, 'browser_failure.json'), JSON.stringify({
      error: String(error), url: page.url(), consoleErrors, pageErrors, unexpectedHttpErrors,
    }, null, 2));
    throw error;
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
