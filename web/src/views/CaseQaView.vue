<template>
  <div class="qa-page" v-loading="pageLoading" data-testid="case-workspace"
    :data-state-ready="!!currentCase && !confirmingQuestionId && !sending">
    <!-- Top Emergency Alert: ONLY when emergency_active === true -->
    <el-alert
      v-if="emergencyActive === true"
      type="error"
      show-icon
      :closable="false"
      class="emergency-banner"
      data-testid="emergency-alert"
      title="紧急避险警示：现场存在正在坠落/即时结构安全风险（请立即撤离，严禁靠近拍照或量宽）"
      :description="emergencyWarningText"
    />

    <!-- Version Conflict Alert (409) -->
    <el-alert
      v-if="conflictAlertMsg"
      type="warning"
      show-icon
      closable
      data-testid="fact-conflict-alert"
      title="事实版本冲突（409）"
      :description="conflictAlertMsg"
      style="margin-bottom: 14px"
      @close="conflictAlertMsg = ''"
    />

    <!-- SSE Revoked Alert -->
    <el-alert
      v-if="sseState === 'revoked'"
      type="error"
      show-icon
      :closable="false"
      data-testid="sse-revoked-alert"
      title="访问权限已撤销或变更"
      description="实时事件流已被服务端断开，您当前可能已无权访问该评估事项。"
      style="margin-bottom: 14px"
    />

    <!-- Case Header -->
    <div class="qa-header section-card">
      <div class="qa-header-left">
        <div class="qa-title-row">
          <h2 class="qa-title" data-testid="case-building-title">
            {{ buildingLabel }}
          </h2>
          <el-tag size="small" type="info">事项 #{{ caseId }}</el-tag>
          <el-tag
            v-for="tr in caseTracks"
            :key="tr"
            size="small"
            :type="tr === 'safety' ? 'danger' : 'primary'"
            effect="plain"
          >
            {{ tr === 'safety' ? '结构安全' : '维修资金' }}
          </el-tag>
          <el-tag size="small" effect="plain">状态：{{ caseStatusLabel }}</el-tag>
          <el-tag size="small" type="success" effect="plain" data-testid="fact-version-tag">
            事实版本 v{{ factVersion }}
          </el-tag>
          <el-tag
            size="small"
            :type="sseTagType"
            effect="plain"
            data-testid="sse-status-tag"
          >
            {{ sseStatusLabel }}
          </el-tag>
        </div>
        <div class="muted-text header-sub">
          <span>当前适用基准：{{ selectedEditionsText }}</span>
          <span v-if="caseData?.publish_id"> · 已发布治理版本 #{{ caseData.publish_id }}</span>
          <span v-if="caseData?.workflow_version"> · 工作流 {{ caseData.workflow_version }}</span>
        </div>
      </div>

      <div class="qa-header-actions">
        <el-button size="small" @click="refreshAll" :loading="pageLoading" data-testid="refresh-case-btn">
          刷新状态
        </el-button>
        <el-button
          type="primary"
          :disabled="!latestTurnId"
          data-testid="go-report-btn"
          @click="goToReport"
        >
          生成报告预览 / 导出
        </el-button>
      </div>
    </div>

    <el-alert
      v-if="pageError"
      type="error"
      :title="pageError"
      show-icon
      :closable="false"
      style="margin-bottom: 16px"
    />

    <el-row :gutter="20" class="qa-grid">
      <!-- Left Column: Conversation Stream, Clarification Card, Structured Separation, Tier 1/2 Questions, Composer -->
      <el-col :xs="24" :lg="15">
        <section class="section-card qa-main-card">
          <!-- Mode / Quick-Intent Selector & Composer -->
          <div class="composer-box">
            <div class="quick-actions-label">快捷试点意图</div>
            <div class="quick-actions">
              <el-button
                size="small"
                plain
                type="primary"
                :loading="sending"
                data-testid="quick-history-btn"
                @click="triggerQuickAction('history_playback', '查询该楼 2023 年历史检测记录及当时引用条文')"
              >
                查询 2023 年历史记录（历史回放）
              </el-button>
              <el-button
                size="small"
                plain
                type="warning"
                :loading="sending"
                data-testid="quick-recurrence-btn"
                @click="triggerQuickAction('recurrence_check', '外墙现在又脱落，是修后复发吗？现在是否符合维修条件？')"
              >
                上报新脱落/询问是否修后复发
              </el-button>
              <el-button
                size="small"
                plain
                type="danger"
                :loading="sending"
                data-testid="quick-emergency-btn"
                @click="triggerQuickAction('emergency_report', '现在正在掉块，外墙饰面砖持续往下掉')"
              >
                当前正在掉块（紧急情况）
              </el-button>
            </div>

            <div class="composer-input-row">
              <el-select
                v-model="selectedIntent"
                placeholder="意图模式"
                style="width: 210px"
                size="default"
                data-testid="intent-select"
              >
                <el-option label="自动识别 / 自由输入" value="auto" />
                <el-option label="历史回放 (history_playback)" value="history_playback" />
                <el-option label="新事项建档 (new_case)" value="new_case" />
                <el-option label="新脱落/复发核查 (recurrence_check)" value="recurrence_check" />
                <el-option label="紧急情况 (emergency_report)" value="emergency_report" />
              </el-select>

              <el-input
                v-model="draftText"
                placeholder="请输入现场情况或问题（如：现在正在掉块 / 去年只是报修 / 隔壁B楼也有裂缝）"
                clearable
                data-testid="message-input"
                @keyup.enter="submitMessage"
              />

              <el-button
                type="primary"
                :loading="sending"
                :disabled="!draftText.trim()"
                data-testid="send-message-btn"
                @click="submitMessage"
              >
                发送
              </el-button>
            </div>
          </div>

          <!-- Possible Building Switch Clarification Card -->
          <div
            v-if="pendingClarification"
            class="clarification-card"
            data-testid="building-clarification-card"
          >
            <div class="clarification-head">
              <el-tag type="warning" effect="dark" size="small">可能涉及其他楼幢 · 待澄清</el-tag>
              <strong v-if="pendingClarification.mentioned_building">
                提及对象：{{ pendingClarification.mentioned_building }}
              </strong>
            </div>
            <p class="clarification-prompt">
              {{
                pendingClarification.prompt ||
                  pendingClarification.clarification_prompt ||
                  '检测到您提到了其他楼幢，请明确是作为邻楼对比参考，还是新建独立评估事项？在您确认前，系统不会改写任何楼幢的已确认事实。'
              }}
            </p>
            <div class="clarification-actions">
              <el-button
                size="small"
                type="primary"
                plain
                :loading="sending"
                data-testid="clarify-compare-btn"
                @click="submitClarification('compare_reference', '作为邻楼对比参考')"
              >
                作为对比参考（只读邻楼摘要）
              </el-button>
              <el-button
                size="small"
                type="warning"
                plain
                :loading="sending"
                data-testid="clarify-new-case-btn"
                @click="submitClarification('new_case', '新建独立评估事项')"
              >
                新建独立评估事项
              </el-button>
            </div>
          </div>

          <!-- Out-of-scope Intent Suggestions -->
          <el-alert
            v-if="latestTurn?.status === 'out_of_scope' && latestTurn?.allowed_intents?.length"
            type="info"
            show-icon
            :closable="false"
            title="当前输入超出受控范围，请选择以下可用意图继续："
            style="margin-bottom: 16px"
          >
            <div style="display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px">
              <el-button
                v-for="opt in latestTurn.allowed_intents"
                :key="opt.intent"
                size="small"
                type="primary"
                plain
                @click="triggerQuickAction(opt.intent, opt.label)"
              >
                {{ opt.label }}
              </el-button>
            </div>
          </el-alert>

          <!-- Latest Turn Structured Separation: 档案记载 / 本次自述 / 待补材料 -->
          <div v-if="latestTurn" class="structured-panels" data-testid="structured-separation">
            <div class="domain-block domain-block--archive">
              <div class="domain-title">
                <el-tag size="small" type="success" effect="dark">档案记载</el-tag>
                <span class="muted-text">仅代表历史检测台账与当年引用，不直接等同本次结论</span>
              </div>
              <ul v-if="archiveItems.length" class="domain-list">
                <li v-for="(item, i) in archiveItems" :key="i">{{ item }}</li>
              </ul>
              <div v-else class="muted-text">暂无本次调取的历史档案摘要（可点击上方“查询 2023 年历史记录”）</div>
            </div>

            <div class="domain-block domain-block--self">
              <div class="domain-title">
                <el-tag size="small" type="primary" effect="dark">本次自述</el-tag>
                <span class="muted-text">本次输入现象与已确认事实</span>
              </div>
              <ul v-if="selfReportItems.length" class="domain-list">
                <li v-for="(item, i) in selfReportItems" :key="i">{{ item }}</li>
              </ul>
              <div v-else class="muted-text">尚未提交本次现场自述</div>
            </div>

            <div class="domain-block domain-block--gaps">
              <div class="domain-title">
                <el-tag size="small" type="warning" effect="dark">待补材料</el-tag>
                <span class="muted-text">缺证项不推测结论，支持选“不知道/无法现场测得/不适用”后继续生成缺证报告</span>
              </div>
              <ul v-if="missingMaterials.length" class="domain-list">
                <li v-for="(item, i) in missingMaterials" :key="i">{{ item }}</li>
              </ul>
              <div v-else class="muted-text">当前无明确缺证条目</div>
            </div>
          </div>

          <!-- Tier 1 / Tier 2 Question Cards -->
          <div v-if="pendingQuestions.length" class="questions-section" data-testid="tier1-questions">
            <div class="section-subtitle">
              <span>待确认追问（Tier 1 必核 / Tier 2 离散分箱）</span>
              <span v-if="questionPlanMeta?.mode" class="muted-text">策略：{{ questionPlanMeta.mode }}</span>
            </div>
            <div
              v-for="q in pendingQuestions"
              :key="q.question_id"
              class="question-card"
              :data-testid="`question-card-${q.question_id}`"
            >
              <div class="question-header">
                <span class="question-prompt">{{ q.prompt || q.question || q.label }}</span>
                <div style="display: flex; gap: 6px; flex-wrap: wrap">
                  <el-tag v-if="q.clause_ref" size="small" type="info" effect="plain">
                    {{ q.clause_ref }}
                  </el-tag>
                  <el-tag
                    v-if="q.info_gain !== null && q.info_gain !== undefined"
                    size="small"
                    type="success"
                    effect="plain"
                  >
                    信息增益 {{ Number(q.info_gain).toFixed(3) }}
                  </el-tag>
                  <el-tag
                    size="small"
                    :type="q.tier === 2 ? 'primary' : 'warning'"
                    effect="plain"
                    :data-testid="`question-tier-${q.question_id}`"
                  >
                    Tier {{ q.tier || 1 }}
                  </el-tag>
                </div>
              </div>
              <div v-if="q.why_asked || q.reason || q.basis" class="question-reason muted-text">
                为什么问：{{ q.why_asked || q.reason || q.basis }}
              </div>
              <div class="question-options">
                <el-button
                  v-for="opt in questionOptions(q)"
                  :key="opt.value"
                  size="small"
                  :type="isUnknownOpt(opt) ? 'info' : 'primary'"
                  plain
                  :loading="confirmingQuestionId === q.question_id"
                  :data-testid="`answer-${q.question_id}-${opt.label}`"
                  @click="answerQuestion(q.question_id, opt.value)"
                >
                  {{ opt.label }}
                </el-button>
              </div>
            </div>
          </div>

          <el-alert
            v-else-if="questionPlanMeta?.stop_reason"
            type="info"
            show-icon
            :closable="false"
            :title="formatStopReason(questionPlanMeta.stop_reason)"
            style="margin-bottom: 16px"
            data-testid="question-stop-notice"
          />

          <!-- Conversation Stream -->
          <div class="stream-section">
            <div class="section-subtitle">
              <span>对话与快照记录</span>
              <span class="muted-text" v-if="messages.length">共 {{ messages.length }} 条</span>
            </div>

            <el-empty
              v-if="!messages.length"
              description="请选择上方快捷意图或输入问题开始受控问答"
              :image-size="64"
            />

            <div v-else class="message-list" data-testid="message-stream">
              <div
                v-for="(msg, idx) in messages"
                :key="msg.message_id || msg.client_msg_id || idx"
                class="msg-bubble"
                :class="`msg-bubble--${msg.role || 'assistant'}`"
              >
                <div class="msg-meta">
                  <el-tag
                    size="small"
                    :type="msg.role === 'user' ? 'primary' : msg.role === 'system' ? 'info' : 'success'"
                    effect="plain"
                  >
                    {{ roleLabel(msg.role) }}
                  </el-tag>
                  <span v-if="msg.intent" class="muted-text">意图：{{ msg.intent }}</span>
                  <span v-if="msg.created_at" class="muted-text">{{ formatTime(msg.created_at) }}</span>
                </div>
                <div class="msg-content">{{ msg.content }}</div>
              </div>
            </div>
          </div>
        </section>
      </el-col>

      <!-- Right Column: 4 Tabs -->
      <el-col :xs="24" :lg="9">
        <section class="section-card qa-side-card">
          <el-tabs v-model="sideTab">
            <!-- Tab 1: 已确认事实与缺口 -->
            <el-tab-pane label="已确认事实与缺口" name="facts">
              <div class="side-block">
                <div class="side-block-title">已确认 / 未知事实（区分来源并支持乐观锁更正）</div>
                <el-empty
                  v-if="!allFacts.length"
                  description="尚未确认任何问答事实"
                  :image-size="56"
                />
                <div v-else class="facts-list" data-testid="facts-list">
                  <div
                    v-for="fact in allFacts"
                    :key="fact.fact_id || fact.question_id || fact.fact_key"
                    class="fact-item"
                    :data-testid="`fact-item-${fact.question_id || fact.fact_key}`"
                  >
                    <div class="fact-top">
                      <span class="fact-label">{{ fact.label || fact.fact_key }}</span>
                      <div class="fact-badges">
                        <el-tag
                          size="small"
                          :type="fact.source === 'user' ? 'primary' : 'info'"
                          effect="plain"
                        >
                          {{ factSourceLabel(fact.source) }}
                        </el-tag>
                        <el-tag
                          size="small"
                          :type="fact.verify_status === 'confirmed' ? 'success' : 'warning'"
                        >
                          {{ formatFactValue(fact) }}
                        </el-tag>
                      </div>
                    </div>
                    <div class="fact-meta-row muted-text">
                      <span>版本 v{{ fact.fact_version }}</span>
                      <span v-if="fact.created_at"> · 确认时间 {{ formatTime(fact.created_at) }}</span>
                      <button
                        v-if="fact.evidence_id"
                        type="button"
                        class="evidence-chip"
                        style="margin-left: 6px"
                        @click="openEvidence(fact.evidence_id)"
                      >
                        <el-icon><Document /></el-icon>
                        <span>溯源</span>
                      </button>
                    </div>
                    <div class="fact-actions" v-if="fact.question_id">
                      <span class="muted-text">更正为：</span>
                      <span v-if="!factEditOptions(fact).length" class="muted-text">槽位选项待加载，请刷新后更正</span>
                      <el-button
                        v-for="opt in factEditOptions(fact)"
                        :key="opt.value"
                        size="small"
                        link
                        type="primary"
                        :disabled="isCurrentFactOption(fact, opt) || sending || !!confirmingQuestionId || !currentCase"
                        :data-testid="`edit-fact-${fact.question_id}-${opt.label}`"
                        @click="answerQuestion(fact.question_id, opt.value)"
                      >
                        {{ opt.label }}
                      </el-button>
                    </div>
                  </div>
                </div>
              </div>

              <div class="side-block" style="margin-top: 18px">
                <div class="side-block-title">缺失材料清单</div>
                <ul v-if="missingMaterials.length" class="missing-list" data-testid="missing-materials-list">
                  <li v-for="(m, idx) in missingMaterials" :key="idx">{{ m }}</li>
                </ul>
                <div v-else class="muted-text">暂无待补充材料</div>
              </div>
            </el-tab-pane>

            <!-- Tab 2: 推断与历史分布 + AI 初判，待核验 -->
            <el-tab-pane label="推断与历史分布" name="inference">
              <el-alert
                type="info"
                show-icon
                :closable="false"
                title="参考边界说明"
                description="本栏仅展示历史参考分布与规则诊断，绝不构成对本楼的安全评级、维修资金批准或完工认定。"
                style="margin-bottom: 12px"
              />

              <div v-loading="inferenceLoading" data-testid="inference-panel">
                <div class="side-block-title">分轨规则诊断与历史分布</div>

                <el-empty
                  v-if="!inferenceTracks.length"
                  description="当前事实版本的分轨推断待计算（尚无可用结果）"
                  :image-size="48"
                />

                <div v-else class="inference-list">
                  <div
                    v-for="tr in inferenceTracks"
                    :key="`${tr.track}-${tr.fact_version}`"
                    class="inference-card"
                    :data-testid="`inference-track-${tr.track}`"
                  >
                    <div class="inference-card-head">
                      <strong>{{ trackTitle(tr.track) }}</strong>
                      <div class="fact-badges">
                        <el-tag size="small" type="info" effect="plain">v{{ tr.fact_version }}</el-tag>
                        <el-tag size="small" :type="evalTagType(tr.eval_status)">
                          {{ evalStatusLabel(tr.eval_status) }}
                        </el-tag>
                        <el-tag size="small" effect="plain">
                          {{ modeLabel(tr.mode) }}
                        </el-tag>
                      </div>
                    </div>

                    <div class="inference-meta muted-text">
                      <span v-if="tr.mode === 'formal_backtest'">有效样本数 n_eff：{{ tr.n_eff ?? 0 }}</span>
                      <span v-else>历史目录样本数：{{ tr.sample_count ?? '未记录' }}</span>
                      <span> · 结果状态：{{ outcomeLabel(tr.outcome) }}</span>
                      <span v-if="tr.mode === 'formal_backtest' && tr.tendency_grade"> · 历史参考倾向：{{ tr.tendency_grade }}</span>
                    </div>
                    <div v-if="tr.mode !== 'formal_backtest'" class="muted-text">
                      <div>{{ tr.sample_note || '同机构历史目录统计，非相似度检索，不代表本楼评级或资格。' }}</div>
                      正式倾向未启用（当前未绑定已评测检索链）。
                    </div>

                    <!-- Distribution bars or empty state -->
                    <div v-if="showTrackDistribution(tr)" class="dist-box"
                      :data-testid="`inference-distribution-${tr.track}`">
                      <div v-if="tr.mode !== 'formal_backtest'" class="muted-text">
                        同机构历史目录样本分布（非正式倾向）：
                      </div>
                      <div
                        v-for="(prob, label) in tr.distribution"
                        :key="label"
                        class="dist-row"
                      >
                        <span class="dist-label">{{ label }}</span>
                        <el-progress
                          :percentage="Math.round(Number(prob) * 100)"
                          :stroke-width="10"
                          style="flex: 1"
                        />
                      </div>
                    </div>
                    <div v-else class="empty-dist-note muted-text">
                      {{
                        tr.mode === 'pending'
                          ? '状态：未运行（pending）'
                          : '无可用历史样本分布（不绘制伪分布）'
                      }}
                    </div>

                    <div v-if="tr.reason_code || tr.reason_detail" class="reason-box">
                      <span class="row-label">诊断/拒答原因：</span>
                      <span class="mono-badge" v-if="tr.reason_code">[{{ tr.reason_code }}] </span>
                      <span>{{ tr.reason_detail }}</span>
                    </div>
                  </div>
                </div>

                <!-- Separate Section: AI 初判，待核验 -->
                <div class="ai-crosscheck-section" data-testid="ai-crosscheck-section">
                  <div class="side-block-title" style="margin-top: 18px">
                    <span>AI 初判，待核验</span>
                    <el-tag size="small" type="warning" effect="dark" style="margin-left: 6px">
                      AI 初判，待核验
                    </el-tag>
                  </div>
                  <div class="muted-text" style="margin-bottom: 10px">
                    严禁将 AI 比对结果视为专家意见或准确率；两路模型一致率不等于本楼结论置信度，且不直接写入报告。
                  </div>

                  <el-empty
                    v-if="!aiCrosscheckList.length"
                    description="当前未运行外部模型（not_run），规则链独立运行中"
                    :image-size="44"
                  />

                  <div v-else class="crosscheck-list">
                    <div
                      v-for="(run, rIdx) in aiCrosscheckList"
                      :key="run.run_id || `${run.track}-${rIdx}`"
                      class="crosscheck-card"
                      :data-testid="`ai-crosscheck-${run.track}`"
                    >
                      <div class="inference-card-head">
                        <strong>{{ trackTitle(run.track) }} · {{ run.label || 'AI 初判，待核验' }}</strong>
                        <el-tag size="small" :type="crosscheckStatusType(run.status)">
                          {{ run.status || 'not_run' }}
                        </el-tag>
                      </div>
                      <div class="muted-text" style="margin-bottom: 6px">
                        <span>事实版本 v{{ run.fact_version }}</span>
                        <span v-if="run.input_scope"> · 范围 {{ run.input_scope }}</span>
                        <span v-if="run.model_a || run.model_b">
                          · 模型 A: {{ run.model_a || '-' }} / B: {{ run.model_b || '-' }}
                        </span>
                      </div>

                      <div v-if="run.status === 'not_run'" class="muted-text">
                        未运行（not_run）<span v-if="run.reason_code">：{{ run.reason_code }}</span>
                      </div>

                      <div v-if="run.summary && Object.keys(run.summary).length" class="summary-chips">
                        <el-tag size="small" type="success" effect="plain">
                          一致 {{ run.summary.agree_count ?? run.summary.agreed ?? 0 }} /
                          {{ run.summary.agreement_rate_denominator ?? run.summary.total_items ?? run.summary.total_claims ?? run.comparisons?.length ?? 0 }}
                        </el-tag>
                        <el-tag size="small" type="warning" effect="plain">
                          分歧 {{ run.summary.disagree_count ?? run.summary.disagreed ?? 0 }}
                        </el-tag>
                        <el-tag size="small" type="info" effect="plain">
                          缺证 {{ run.summary.insufficient_count ?? run.summary.insufficient ?? 0 }}
                        </el-tag>
                        <el-tag size="small" type="info" effect="plain">
                          未运行 {{ run.summary.not_run_count ?? 0 }}
                        </el-tag>
                        <span v-if="run.summary.agreement_rate_label || run.summary.independence_note" class="muted-text">
                          {{ run.summary.agreement_rate_label || '' }}
                          <template v-if="run.summary.independence_note"> · {{ run.summary.independence_note }}</template>
                        </span>
                      </div>

                      <el-collapse v-if="run.comparisons?.length" style="margin-top: 8px">
                        <el-collapse-item
                          v-for="(comp, cIdx) in run.comparisons"
                          :key="comp.claim_key || cIdx"
                          :title="`${comp.claim_key || `陈述 #${cIdx + 1}`} [${comp.outcome || comp.status || 'not_run'}]`"
                        >
                          <div class="comp-detail">
                            <div v-if="comp.source_summary" class="muted-text" style="margin-bottom: 4px">
                              来源摘要：{{ comp.source_summary }}
                            </div>
                            <div>
                              <strong>A 假设：</strong>
                              {{ comp.a_judgment?.finding || comp.finding_a || comp.hypothesis_a || '未提供' }}
                            </div>
                            <div v-if="(comp.a_judgment?.evidence_ids || comp.evidence_ids_a)?.length" class="muted-text">
                              A 依据：{{ (comp.a_judgment?.evidence_ids || comp.evidence_ids_a).join(', ') }}
                            </div>
                            <div style="margin-top: 4px">
                              <strong>B 假设：</strong>
                              {{ comp.b_judgment?.finding || comp.finding_b || comp.hypothesis_b || '未提供' }}
                            </div>
                            <div v-if="(comp.b_judgment?.evidence_ids || comp.evidence_ids_b)?.length" class="muted-text">
                              B 依据：{{ (comp.b_judgment?.evidence_ids || comp.evidence_ids_b).join(', ') }}
                            </div>
                            <div v-if="comp.tentative_result" style="margin-top: 4px">
                              <strong>暂定比对结果：</strong>{{ comp.tentative_result }}
                            </div>
                            <div
                              v-if="comp.disagreement_reason || comp.rule_block_reasons?.length || comp.rule_rejection_reason || comp.reason"
                              class="reason-box"
                            >
                              <strong>分歧 / 规则拦截：</strong>
                              {{
                                (comp.rule_block_reasons?.length ? comp.rule_block_reasons.join('；') : '') ||
                                  comp.disagreement_reason ||
                                  comp.rule_rejection_reason ||
                                  comp.reason
                              }}
                            </div>
                            <div v-if="comp.pending_verifier_or_condition || comp.gaps?.length || comp.a_judgment?.gaps?.length || comp.b_judgment?.gaps?.length" style="margin-top: 4px">
                              <strong>待核验 / 待补材料：</strong>
                              {{
                                comp.pending_verifier_or_condition ||
                                  [...(comp.gaps || []), ...(comp.a_judgment?.gaps || []), ...(comp.b_judgment?.gaps || [])].join('；')
                              }}
                            </div>
                          </div>
                        </el-collapse-item>
                      </el-collapse>
                    </div>
                  </div>
                </div>
              </div>
            </el-tab-pane>

            <!-- Tab 3: 邻楼参考 -->
            <el-tab-pane :label="`邻楼参考 (${neighborReferences.length})`" name="neighbors">
              <el-alert
                type="warning"
                show-icon
                :closable="false"
                title="邻楼参考（仅作参考，严禁写入本楼事实或定级结论）"
                description="此处仅展示经脱敏的邻楼别名、不透明证据 token、许可摘要与历史日期。"
                style="margin-bottom: 12px"
              />
              <el-empty
                v-if="!neighborReferences.length"
                description="当前尚未引用邻楼对比参考"
                :image-size="56"
              />
              <div v-else class="evidence-list" data-testid="neighbor-references-list">
                <div
                  v-for="(nb, idx) in neighborReferences"
                  :key="nb.evidence_id || idx"
                  class="evidence-card"
                >
                  <div class="evidence-card-head">
                    <el-tag size="small" type="warning">仅作参考</el-tag>
                    <span class="evidence-title">{{ nb.neighbor_alias }}</span>
                    <el-tag size="small" effect="plain">
                      {{ nb.date_unknown || !nb.detection_date ? '日期未知（未伪造日期）' : nb.detection_date }}
                    </el-tag>
                    <el-tag v-if="nb.track" size="small" type="info" effect="plain">
                      {{ nb.track === 'safety' ? '结构安全' : '维修资金' }}
                    </el-tag>
                  </div>
                  <div class="evidence-preview">{{ nb.summary }}</div>
                  <div v-if="nb.defect_tags?.length" style="margin-bottom: 8px">
                    <el-tag
                      v-for="tag in nb.defect_tags"
                      :key="tag"
                      size="small"
                      effect="plain"
                      style="margin-right: 4px"
                    >
                      {{ tag }}
                    </el-tag>
                  </div>
                  <div class="evidence-card-actions">
                    <button
                      v-if="nb.evidence_id"
                      type="button"
                      class="evidence-chip"
                      :data-testid="`open-neighbor-${idx}`"
                      @click="openEvidence(nb.evidence_id)"
                    >
                      <el-icon><Document /></el-icon>
                      <span>查看脱敏邻楼详情 ({{ nb.evidence_id.slice(0, 12) }}...)</span>
                    </button>
                  </div>
                </div>
              </div>
            </el-tab-pane>

            <!-- Tab 4: 证据溯源与标准检索 (contains '证据溯源' for Wave02 E2E compatibility) -->
            <el-tab-pane :label="`证据溯源与条文 (${evidenceList.length})`" name="evidence">
              <div class="side-block">
                <div class="side-block-title">当前轮次引用证据</div>
                <el-empty
                  v-if="!evidenceList.length"
                  description="当前轮次暂无引用的单元格、事实或标准条文证据"
                  :image-size="48"
                />
                <div v-else class="evidence-list" data-testid="evidence-list">
                  <div
                    v-for="(ev, idx) in evidenceList"
                    :key="ev.evidence_id || idx"
                    class="evidence-card"
                  >
                    <div class="evidence-card-head">
                      <el-tag size="small" :type="evidenceKindTagType(ev.kind)">
                        {{ evidenceKindLabel(ev.kind) }}
                      </el-tag>
                      <span class="evidence-title">{{ ev.title || ev.cell || ev.clause_no || ev.neighbor_alias }}</span>
                      <el-tag v-if="ev.citation_label" size="small" effect="plain">
                        {{ ev.citation_label }}
                      </el-tag>
                    </div>

                    <div v-if="ev.summary" class="evidence-preview">
                      {{ ev.summary }}
                    </div>

                    <div class="evidence-card-actions">
                      <template v-if="ev.kind === 'standard_reference'">
                        <span class="evidence-chip evidence-chip--unavailable">
                          待核验参考 · 不可作正式引用
                        </span>
                      </template>
                      <template v-else-if="ev.available === false">
                        <span class="evidence-chip evidence-chip--unavailable">
                          原件不可查看 / 未核验
                        </span>
                      </template>
                      <template v-else-if="ev.evidence_id">
                        <button
                          type="button"
                          class="evidence-chip"
                          :data-testid="`open-evidence-${ev.cell || ev.clause_no || idx}`"
                          @click="openEvidence(ev.evidence_id)"
                        >
                          <el-icon><Document /></el-icon>
                          <span>{{ evidenceActionLabel(ev.kind) }}</span>
                        </button>

                        <el-link
                          v-if="ev.kind === 'clause' && ev.pdf_available && (ev.page_from || ev.pdf_url)"
                          :href="buildEvidencePdfUrl(ev)"
                          target="_blank"
                          rel="noopener noreferrer"
                          type="primary"
                          :data-testid="`pdf-page-link-${ev.clause_no}`"
                        >
                          PDF 第 {{ ev.page_from || '' }} 页
                        </el-link>
                        <span
                          v-else-if="ev.kind === 'clause' && !ev.pdf_available"
                          class="evidence-chip evidence-chip--unavailable"
                        >
                          原件不可查看 / 未核验
                        </span>
                      </template>
                      <template v-else>
                        <span class="evidence-chip evidence-chip--unavailable">
                          原件不可查看 / 未核验
                        </span>
                      </template>
                    </div>
                  </div>
                </div>
              </div>

              <!-- Active Standard Search (/search/standards) -->
              <div class="side-block standards-search-box">
                <div class="side-block-title">主动检索标准条文原文（含页码）</div>
                <div class="std-search-controls">
                  <el-input
                    v-model="stdQuery"
                    size="small"
                    clearable
                    placeholder="输入条款号或关键词（如：外墙、保修期、4.5.1）"
                    data-testid="standards-search-input"
                    @keyup.enter="runStandardsSearch"
                  />
                  <div class="std-search-filters">
                    <el-select v-model="stdTrack" size="small" style="width: 130px" placeholder="轨道">
                      <el-option label="全部轨道" value="" />
                      <el-option label="维修资金" value="repair_fund" />
                      <el-option label="结构安全" value="safety" />
                    </el-select>
                    <el-checkbox v-model="stdIncludeUnverified" size="small">
                      含未核条文
                    </el-checkbox>
                    <el-button
                      type="primary"
                      size="small"
                      :loading="stdLoading"
                      data-testid="standards-search-btn"
                      @click="runStandardsSearch"
                    >
                      检索条文
                    </el-button>
                  </div>
                </div>

                <div v-if="stdAbolishedNotices.length" class="abolished-banner" style="margin-bottom: 10px">
                  <div v-for="n in stdAbolishedNotices" :key="n.edition_id">
                    <strong>{{ n.edition_id }}</strong>：{{ n.warning || '已废止，仅作历史说明' }}
                    ｜对应现行版：<strong>{{ n.current_edition_id || '待核' }}</strong>
                  </div>
                </div>

                <div v-loading="stdLoading" data-testid="standards-search-results">
                  <el-empty
                    v-if="stdSearched && !stdResults.length"
                    description="未检索到匹配标准条文"
                    :image-size="40"
                  />
                  <div v-else-if="stdResults.length" class="evidence-list">
                    <div
                      v-for="(item, idx) in stdResults"
                      :key="`${item.edition_id}-${item.clause_no}-${idx}`"
                      class="evidence-card"
                    >
                      <div class="evidence-card-head">
                        <el-tag size="small" :type="item.citable ? 'success' : 'warning'">
                          {{ item.citable ? '已核可引用' : '未核条文' }}
                        </el-tag>
                        <span class="evidence-title">
                          {{ item.edition_id }} 第 {{ item.clause_no }} 条
                        </span>
                        <el-tag size="small" effect="plain">{{ item.text_part || '正文' }}</el-tag>
                      </div>

                      <div v-if="item.abolished_notice" class="abolished-banner">
                        {{ item.abolished_notice }} ｜ 对应现行版：{{ item.current_edition_id || '待核' }}
                      </div>

                      <div class="evidence-preview">
                        {{ item.text || item.reason || '该条文尚未完成人工抽查核验，系统不展示未核转录文本。' }}
                      </div>

                      <div class="evidence-card-actions">
                        <template v-if="item.citable && item.transcription_verified && item.pdf_available && item.pdf_url">
                          <button
                            v-if="item.evidence_id"
                            type="button"
                            class="evidence-chip"
                            @click="openEvidence(item.evidence_id)"
                          >
                            <el-icon><Document /></el-icon>
                            <span>条文详情</span>
                          </button>
                          <el-link
                            :href="item.page_from && !item.pdf_url.includes('#page=') ? `${item.pdf_url}#page=${item.page_from}` : item.pdf_url"
                            target="_blank"
                            rel="noopener noreferrer"
                            type="primary"
                          >
                            PDF 第 {{ item.page_from }} 页
                          </el-link>
                        </template>
                        <span v-else class="evidence-chip evidence-chip--unavailable">
                          未核条文 · 禁用 PDF 链接
                        </span>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </el-tab-pane>
          </el-tabs>
        </section>
      </el-col>
    </el-row>

    <EvidenceDrawer v-model="drawerVisible" :evidence-id="activeEvidenceId" :case-id="caseId" />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Document } from '@element-plus/icons-vue'
import { api, ApiError, newUuid } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceStore } from '@/stores/workspace'
import EvidenceDrawer from '@/components/EvidenceDrawer.vue'
import { createRequestScope, currentResults, matchesCase, validFactVersion } from '@/api/requestScope'
import { CASE_EVENT_NAMES } from '@/api/caseEvents'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const workspaceStore = useWorkspaceStore()

const caseId = computed(() => String(route.params.caseId))
const requests = createRequestScope(() => caseId.value)
const observedVersion = ref(null)

const pageLoading = ref(false)
const pageError = ref('')
const conflictAlertMsg = ref('')
const caseData = ref(null)
const inferenceData = ref(null)
const inferenceLoading = ref(false)

const selectedIntent = ref('auto')
const draftText = ref('')
const sending = ref(false)
const confirmingQuestionId = ref('')
const sideTab = ref('facts')

const drawerVisible = ref(false)
const activeEvidenceId = ref('')

// Standards active search state
const stdQuery = ref('')
const stdTrack = ref('')
const stdIncludeUnverified = ref(false)
const stdLoading = ref(false)
const stdSearched = ref(false)
const stdResults = ref([])
const stdAbolishedNotices = ref([])

// SSE state
const sseState = ref('connecting') // 'connected' | 'reconnecting' | 'revoked' | 'closed'
let eventSource = null
let reconnectTimer = null
let lastSeenEventId = null
const seenEventIds = new Set()

const currentCase = computed(() => matchesCase(caseData.value, caseId.value) &&
  caseData.value.fact_version === observedVersion.value ? caseData.value : null)
const conversationId = computed(() => currentCase.value?.conversation_id || null)
const factVersion = computed(() => observedVersion.value)
const caseTracks = computed(() => caseData.value?.tracks?.length ? caseData.value.tracks : ['repair_fund'])
const latestTurn = computed(() => {
  const turn = currentCase.value?.latest_turn
  return matchesCase(turn, caseId.value) && turn.fact_version === factVersion.value ? turn : null
})
const latestTurnId = computed(() => latestTurn.value?.turn_id || null)

const emergencyActive = computed(() => {
  return Boolean(
    latestTurn.value?.emergency_active === true ||
      caseData.value?.emergency_active === true
  )
})

const emergencyWarningText = computed(() => {
  return (
    latestTurn.value?.warning ||
    caseData.value?.emergency_warning ||
    '请立即撤离危险区域、设置地面警戒隔离并联系应急管理/物业及专业处置部门，严禁人员靠近拍照或近距离测量。'
  )
})

const buildingLabel = computed(() => {
  return (
    caseData.value?.building_alias ||
    '评估事项'
  )
})

const caseStatusLabel = computed(() => {
  const status = caseData.value?.status || 'draft'
  const map = {
    draft: '草稿 / 待问答',
    extracting: '抽取中',
    confirming_facts: '事实确认中',
    asking: '受控追问中',
    inferring: '推断计算中',
    report_ready: '可生成报告',
    exported: '已导出可下载',
    field_reviewed: '已完成现场复核',
    emergency: '紧急避险置顶'
  }
  return map[status] || status
})

const sseTagType = computed(() => {
  if (sseState.value === 'connected') return 'success'
  if (sseState.value === 'revoked') return 'danger'
  return 'warning'
})

const sseStatusLabel = computed(() => {
  if (sseState.value === 'connected') return 'SSE 实时同步'
  if (sseState.value === 'reconnecting') return 'SSE 重连中'
  if (sseState.value === 'revoked') return 'SSE 权限断开'
  return 'SSE 连接中'
})

const selectedEditionsText = computed(() => {
  const eds = caseData.value?.selected_editions
  if (Array.isArray(eds) && eds.length) {
    return eds.map((e) => (typeof e === 'string' ? e : e.edition_id || e.name)).join('、')
  }
  return '京建发〔2010〕272号（现行）'
})

const messages = computed(() => caseData.value?.messages || [])

const pendingClarification = computed(() => {
  const c = currentCase.value?.pending_building_clarification
  if (!c || typeof c !== 'object') return null
  if (c.status === 'resolved' || c.needs_clarification === false || c.resolved === true) return null
  return c
})

const questionPlanMeta = computed(() => {
  return latestTurn.value?.question_plan_meta || null
})

function normalizeList(val) {
  if (!val) return []
  if (typeof val === 'string') return [val]
  if (Array.isArray(val)) {
    return val.map((v) => {
      if (typeof v === 'string') return v
      if (v && typeof v === 'object') {
        const prefix = [v.date, v.cell_ref, v.field_label].filter(Boolean).join(' · ')
        const body = v.content || v.text || v.summary || v.label || ''
        return prefix && body ? `${prefix}：${body}` : body || prefix || JSON.stringify(v)
      }
      return String(v)
    })
  }
  if (typeof val === 'object') {
    const out = []
    if (val.summary) out.push(val.summary)
    if (Array.isArray(val.items)) out.push(...normalizeList(val.items))
    if (Array.isArray(val.conclusions)) out.push(...normalizeList(val.conclusions))
    return out
  }
  return []
}

const archiveItems = computed(() => {
  const sp = latestTurn.value?.sections_preview || {}
  return normalizeList(sp.history_playback || sp.archive_records || sp.self_history || sp.history_records)
})

const selfReportItems = computed(() => {
  const sp = latestTurn.value?.sections_preview || {}
  const explicit = normalizeList(sp.self_report || sp.current_statements || sp.user_statements)
  if (explicit.length) return explicit
  const userMsgs = messages.value.filter((m) => m.role === 'user').map((m) => m.content)
  return userMsgs.slice(-3)
})

const missingMaterials = computed(() => {
  const sp = latestTurn.value?.sections_preview || {}
  if (Array.isArray(sp.risk_and_gaps?.missing_materials)) {
    return normalizeList(sp.risk_and_gaps.missing_materials)
  }
  return normalizeList(sp.missing_materials || sp.gaps)
})

const pendingQuestions = computed(() => {
  const q1 = latestTurn.value?.questions
  const q2 = currentCase.value?.pending_questions
  const list = Array.isArray(q1) ? q1 : Array.isArray(q2) ? q2 : []
  return list
})

const allFacts = computed(() => {
  const list = currentCase.value?.facts
  if (!Array.isArray(list)) return []
  return list.filter((f) => f.verify_status !== 'superseded')
})

const evidenceList = computed(() => {
  const fromTurn = latestTurn.value?.evidence
  const fromCase = currentCase.value?.evidence
  return Array.isArray(fromTurn) && fromTurn.length
    ? fromTurn
    : Array.isArray(fromCase)
      ? fromCase
      : []
})

const neighborReferences = computed(() => {
  const fromCase = currentCase.value?.neighbor_references
  const fromTurn = latestTurn.value?.neighbor_references
  return Array.isArray(fromCase) && fromCase.length
    ? fromCase
    : Array.isArray(fromTurn)
      ? fromTurn
      : []
})

const inferenceTracks = computed(() => {
  const endpoint = inferenceData.value
  const list = matchesCase(endpoint, caseId.value) && endpoint.fact_version === factVersion.value
    ? endpoint.tracks : currentCase.value?.inference
  return currentResults(list, caseId.value, factVersion.value)
})

const aiCrosscheckList = computed(() => {
  const endpoint = inferenceData.value
  const list = matchesCase(endpoint, caseId.value) && endpoint.fact_version === factVersion.value
    ? endpoint.ai_crosscheck : currentCase.value?.ai_crosscheck
  return currentResults(list, caseId.value, factVersion.value)
})

function roleLabel(role) {
  if (role === 'user') return '用户提问'
  if (role === 'system') return '事实更新'
  return '系统研判'
}

function factSourceLabel(source) {
  if (source === 'user') return '用户自述'
  if (source === 'excel') return '历史证据'
  if (source === 'extraction') return '结构化抽取'
  return source || '用户自述'
}

function formatTime(iso) {
  if (!iso) return ''
  try {
    return new Date(iso).toLocaleString('zh-CN', { hour12: false })
  } catch {
    return iso
  }
}

function isUnknownOpt(opt) {
  return ['unknown', '不知道', '无法现场测得', '不适用'].includes(opt.value) ||
    ['不知道', '无法现场测得', '不适用'].includes(opt.label)
}

function questionOptions(q) {
  const base = Array.isArray(q.options) && q.options.length
    ? q.options.map((o) =>
        typeof o === 'string'
          ? { label: o, value: o }
          : { label: o.label || o.value, value: o.value ?? o.label }
      )
    : []

  const extraUnknown = Array.isArray(q.unknown_options) && q.unknown_options.length
    ? q.unknown_options.map((o) =>
        typeof o === 'string'
          ? { label: o, value: o }
          : { label: o.label || o.value, value: o.value ?? o.label }
      )
    : []

  const seen = new Set(base.map((o) => o.value))
  for (const u of extraUnknown) {
    if (!seen.has(u.value)) {
      base.push(u)
      seen.add(u.value)
    }
  }
  return base
}

function factEditOptions(fact) {
  const definitions = currentCase.value?.fact_question_definitions
  const definition = Array.isArray(definitions)
    ? definitions.find((q) => q.question_id === fact.question_id)
    : definitions?.[fact.question_id]
  const question = definition || (Array.isArray(fact.options) && fact.options.length ? fact : null) ||
    pendingQuestions.value.find((q) => q.question_id === fact.question_id)
  // Missing server definitions must not turn an enum into a yes/no question.
  return question ? questionOptions(question) : []
}

function formatFactValue(fact) {
  if (fact.verify_status === 'unknown') {
    const raw = fact.value ?? fact.fact_value
    if (raw === '无法现场测得' || raw === '不适用') return raw
    return '不知道'
  }
  const v = fact.value ?? fact.fact_value
  if (v === true || v === 'yes' || v === 'true') return '是'
  if (v === false || v === 'no' || v === 'false') return '否'
  if (v === 'unknown') return '不知道'
  if (v && typeof v === 'object') {
    return v.label || v.value || JSON.stringify(v)
  }
  return v ?? '-'
}

function isCurrentFactOption(fact, opt) {
  const raw = fact.value ?? fact.fact_value
  if (fact.verify_status === 'unknown' && String(raw) === String(opt.value)) {
    return true
  }
  return String(raw) === String(opt.value) || formatFactValue(fact) === opt.label
}

function formatStopReason(reason) {
  if (reason === 'emergency_active') return '已触发紧急避险，已停止靠近取证型追问，请立即采取避险措施。'
  if (String(reason).startsWith('intent_')) return '当前处于历史回放或受控展示模式，无需追加取证问题。'
  if (reason === 'no_credible_distribution') return '当前无合格历史分布，已按固定缺口顺序完成必核追问。'
  return `追问已收口（${reason}）`
}

function trackTitle(track) {
  if (track === 'repair_fund') return '专项维修资金 (repair_fund)'
  if (track === 'safety') return '房屋安全性鉴定 (safety)'
  return track || '默认轨道'
}

function evalTagType(status) {
  if (status === 'verified') return 'success'
  if (status === 'unverified') return 'warning'
  return 'info'
}

function evalStatusLabel(status) {
  if (status === 'verified') return '回测已验证'
  if (status === 'unverified') return '未验证'
  return '待计算'
}

function modeLabel(mode) {
  if (mode === 'formal_backtest') return '正式回测分布'
  if (mode === 'rule_only') return '仅规则诊断'
  if (mode === 'rejected_unverified') return '未验证拒答'
  return '未运行'
}

function outcomeLabel(outcome) {
  const map = {
    tendency: '历史参考倾向',
    divergent: '历史分歧较大',
    insufficient: '样本不足',
    blocked: '硬规则阻断',
    pending: '待计算'
  }
  return map[outcome] || outcome || '待计算'
}

function hasDistribution(dist) {
  return dist && typeof dist === 'object' && Object.keys(dist).length > 0
}

function showTrackDistribution(track) {
  return track.fact_version === factVersion.value && hasDistribution(track.distribution) &&
    (track.mode === 'formal_backtest' || (Number.isInteger(track.sample_count) && track.sample_count > 0))
}

function crosscheckStatusType(status) {
  if (status === 'agree') return 'success'
  if (status === 'disagree') return 'warning'
  if (status === 'insufficient') return 'danger'
  return 'info'
}

function evidenceKindTagType(kind) {
  if (kind === 'clause') return 'success'
  if (kind === 'case_fact') return 'primary'
  if (kind === 'neighbor_chunk') return 'warning'
  if (kind === 'standard_reference') return 'warning'
  return 'info'
}

function evidenceKindLabel(kind) {
  if (kind === 'clause') return '标准条文'
  if (kind === 'case_fact') return '本次事实'
  if (kind === 'neighbor_chunk') return '邻楼参考'
  if (kind === 'standard_reference') return '待核验参考'
  return 'Excel 原格'
}

function evidenceActionLabel(kind) {
  if (kind === 'clause') return '查看条文详情'
  if (kind === 'case_fact') return '查看事实快照'
  if (kind === 'neighbor_chunk') return '查看邻楼摘要'
  if (kind === 'standard_reference') return '查看参考条文'
  return '查看单元格摘录'
}

function buildEvidencePdfUrl(ev) {
  if (ev.pdf_url) {
    if (ev.page_from && !ev.pdf_url.includes('#page=')) {
      return `${ev.pdf_url}#page=${ev.page_from}`
    }
    return ev.pdf_url
  }
  return api.getEvidencePdfUrl(ev.evidence_id, ev.page_from)
}

async function fetchInference() {
  if (!currentCase.value) return
  const request = requests.begin('inference')
  const version = factVersion.value
  inferenceLoading.value = true
  try {
    const inf = await api.getCaseInference(request.key)
    if (requests.current(request) && version === factVersion.value &&
        matchesCase(inf, request.key) && inf.fact_version === version) {
      inferenceData.value = inf
    }
  } catch {
    if (requests.current(request) && version === factVersion.value) inferenceData.value = null
  } finally {
    if (requests.current(request)) inferenceLoading.value = false
  }
}

function observeVersion(version) {
  if (validFactVersion(version) && (factVersion.value === null || version > factVersion.value)) {
    observedVersion.value = version
    inferenceData.value = null
    drawerVisible.value = false
    activeEvidenceId.value = ''
    requests.begin('inference')
    inferenceLoading.value = false
  }
}

async function refreshCaseState(silent = false) {
  const request = requests.begin('case')
  if (!silent) {
    pageLoading.value = true
  }
  pageError.value = ''
  try {
    const data = await api.getCase(request.key)
    if (!requests.current(request)) return false
    if (!matchesCase(data, request.key) || !validFactVersion(data.fact_version) ||
        data.fact_version < (factVersion.value || 0)) return false
    observeVersion(data.fact_version)
    caseData.value = data
    if (data.capabilities) {
      authStore.mergeCapabilities(data.capabilities)
    }
    workspaceStore.setCaseContext({
      caseId: data.case_id,
      conversationId: data.conversation_id,
      buildingId: data.building_id,
      buildingLabel: data.building_alias,
      tracks: data.tracks
    })
    return true
  } catch (err) {
    if (!requests.current(request)) return false
    pageError.value = err?.message || '无法加载评估事项（无权限或不存在）'
    return false
  } finally {
    if (requests.current(request)) pageLoading.value = false
  }
}

async function refreshAll(silent = false) {
  const scope = requests.capture()
  if (await refreshCaseState(silent) && requests.matches(scope)) {
    await fetchInference()
  }
}

function closeSse() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer)
    reconnectTimer = null
  }
  if (eventSource) {
    eventSource.close()
    eventSource = null
  }
}

function handleSseBusinessEvent(rawEvent) {
  let payload = null
  try {
    payload = rawEvent.data ? JSON.parse(rawEvent.data) : null
  } catch {
    payload = null
  }
  if (!matchesCase(payload, caseId.value)) return
  const eid = rawEvent.lastEventId || payload?.event_id
  if (eid !== undefined && eid !== null && eid !== '') {
    const key = String(eid)
    if (seenEventIds.has(key)) return
    seenEventIds.add(key)
    if (!lastSeenEventId || Number(key) > Number(lastSeenEventId)) lastSeenEventId = key
    if (seenEventIds.size > 1000) seenEventIds.delete(seenEventIds.values().next().value)
  }

  // Guard against stale AI/inference events from older fact versions
  if (payload?.fact_version !== undefined && payload?.fact_version !== null) {
    if (Number(payload.fact_version) < factVersion.value) {
      return
    }
  }

  observeVersion(payload.fact_version)
  refreshAll(true)
}

function connectSse() {
  closeSse()
  if (!caseId.value || typeof EventSource === 'undefined') return

  sseState.value = 'connecting'
  let url = api.getCaseEventsUrl(caseId.value)
  if (lastSeenEventId) {
    url = `${url}?last_event_id=${encodeURIComponent(lastSeenEventId)}`
  }

  const es = new EventSource(url, { withCredentials: true })
  eventSource = es
  const scope = requests.capture()
  const active = () => eventSource === es && requests.matches(scope)

  es.onopen = () => {
    if (!active()) return
    sseState.value = 'connected'
    // Native EventSource retries fire open again. Re-read the snapshot even if
    // no replay events arrive (expired cursor, missed commit, or lost connection).
    refreshAll(true)
  }

  es.addEventListener('heartbeat', () => {
    if (!active()) return
    sseState.value = 'connected'
  })

  es.addEventListener('snapshot_resync', () => {
    if (!active()) return
    seenEventIds.clear()
    lastSeenEventId = null
    sseState.value = 'connected'
    refreshAll(true)
  })

  es.addEventListener('access_revoked', () => {
    if (!active()) return
    sseState.value = 'revoked'
    closeSse()
    requests.invalidate()
    caseData.value = null
    inferenceData.value = null
    workspaceStore.reset()
  })

  const handle = (event) => { if (active()) handleSseBusinessEvent(event) }
  for (const name of CASE_EVENT_NAMES) {
    es.addEventListener(name, handle)
  }
  es.onmessage = handle

  es.onerror = () => {
    if (!active() || sseState.value === 'revoked') return
    sseState.value = 'reconnecting'
    if (es.readyState === EventSource.CLOSED) {
      closeSse()
      reconnectTimer = setTimeout(() => {
        if (requests.matches(scope)) connectSse()
      }, 3000)
    }
  }
}

async function ensureConversationId(scope, version) {
  if (!requests.matches(scope) || version !== factVersion.value) return null
  if (conversationId.value) return conversationId.value
  const conv = await api.createConversation(scope.key)
  if (!requests.matches(scope) || version !== factVersion.value) return null
  if (currentCase.value) caseData.value.conversation_id = conv.conversation_id
  workspaceStore.setCaseContext({ caseId: scope.key, conversationId: conv.conversation_id })
  return conv.conversation_id
}

async function triggerQuickAction(intent, text) {
  selectedIntent.value = intent
  draftText.value = text
  await submitMessage()
}

async function submitClarification(choice, text) {
  if (sending.value || !currentCase.value) return
  if (choice === 'new_case') {
    await router.push({ name: 'buildings', query: {
      newCase: '1', sourceCaseId: caseId.value,
      ...(caseData.value.building_id != null ? { excludeBuildingId: String(caseData.value.building_id) } : {})
    } })
    return
  }
  await sendCurrentMessage(text, 'auto', choice)
}

async function submitMessage() {
  const text = draftText.value.trim()
  await sendCurrentMessage(text, selectedIntent.value || 'auto')
}

async function sendCurrentMessage(text, intent, clarificationChoice) {
  if (!text || sending.value || confirmingQuestionId.value || !currentCase.value) return
  const scope = requests.capture()
  const version = factVersion.value
  sending.value = true
  const clientMsgId = newUuid()
  try {
    const convId = await ensureConversationId(scope, version)
    if (!convId || !requests.matches(scope) || version !== factVersion.value) return
    const turn = await api.sendMessage(convId, {
      client_msg_id: clientMsgId,
      intent,
      text,
      expected_fact_version: version,
      ...(clarificationChoice ? { clarification_choice: clarificationChoice } : {})
    })
    if (!requests.matches(scope) || !matchesCase(turn, scope.key)) return
    observeVersion(turn.fact_version)
    if (draftText.value.trim() === text) draftText.value = ''
    await refreshAll()
  } catch (err) {
    if (!requests.matches(scope)) return
    if (err instanceof ApiError && err.status === 409) {
      conflictAlertMsg.value = err.message || '状态或版本号已更新，已为您刷新最新对话'
      ElMessage.warning(conflictAlertMsg.value)
      await refreshAll()
    } else {
      ElMessage.error(err?.message || '发送失败')
    }
  } finally {
    if (requests.matches(scope)) sending.value = false
  }
}

async function answerQuestion(questionId, value) {
  if (!questionId || confirmingQuestionId.value || sending.value || !currentCase.value) return
  const scope = requests.capture()
  confirmingQuestionId.value = questionId
  conflictAlertMsg.value = ''
  try {
    const turn = await api.confirmFact(scope.key, {
      question_id: questionId,
      value,
      expected_fact_version: factVersion.value,
      conversation_id: conversationId.value
    })
    if (!requests.matches(scope) || !matchesCase(turn, scope.key)) return
    observeVersion(turn.fact_version)
    ElMessage.success('事实已确认并生成新快照')
    await refreshAll()
  } catch (err) {
    if (!requests.matches(scope)) return
    if (err instanceof ApiError && err.status === 409) {
      conflictAlertMsg.value = err.message || '事实版本冲突（409），已自动刷新最新状态，请确认后重试'
      ElMessage.warning(conflictAlertMsg.value)
      await refreshAll()
    } else {
      ElMessage.error(err?.message || '更新事实失败')
    }
  } finally {
    if (requests.matches(scope)) confirmingQuestionId.value = ''
  }
}

async function runStandardsSearch() {
  const request = requests.begin('standards')
  stdLoading.value = true
  stdSearched.value = true
  try {
    const res = await api.searchStandards({
      q: stdQuery.value.trim(),
      track: stdTrack.value,
      include_unverified: stdIncludeUnverified.value,
      limit: 20
    })
    if (!requests.current(request)) return
    stdResults.value = Array.isArray(res?.items) ? res.items : []
    stdAbolishedNotices.value = Array.isArray(res?.abolished_notices) ? res.abolished_notices : []
  } catch (err) {
    if (!requests.current(request)) return
    ElMessage.error(err?.message || '标准条文检索失败')
  } finally {
    if (requests.current(request)) stdLoading.value = false
  }
}

function openEvidence(evidenceId) {
  activeEvidenceId.value = evidenceId
  drawerVisible.value = true
}

function goToReport() {
  router.push({
    name: 'case-report',
    params: { caseId: caseId.value },
    query: latestTurnId.value ? { turnId: String(latestTurnId.value) } : {}
  })
}

watch(
  () => route.params.caseId,
  (newId) => {
    closeSse()
    requests.invalidate()
    caseData.value = null
    observedVersion.value = null
    inferenceData.value = null
    pageError.value = ''
    conflictAlertMsg.value = ''
    sending.value = false
    confirmingQuestionId.value = ''
    draftText.value = ''
    drawerVisible.value = false
    activeEvidenceId.value = ''
    stdResults.value = []
    stdAbolishedNotices.value = []
    stdSearched.value = false
    stdLoading.value = false
    inferenceLoading.value = false
    workspaceStore.reset()
    if (newId) {
      seenEventIds.clear()
      lastSeenEventId = null
      connectSse()
      refreshAll()
    }
  },
  { immediate: true, flush: 'sync' }
)

onBeforeUnmount(() => {
  requests.invalidate()
  closeSse()
})
</script>

<style scoped>
.qa-header {
  padding: 16px 20px;
  margin-bottom: 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.qa-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 4px;
}

.qa-title {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
}

.qa-header-actions {
  display: flex;
  gap: 10px;
}

.qa-main-card,
.qa-side-card {
  padding: 18px;
  min-height: 540px;
}

.composer-box {
  padding-bottom: 16px;
  border-bottom: 1px solid var(--border-color);
  margin-bottom: 16px;
}

.quick-actions-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 8px;
}

.quick-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.composer-input-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.clarification-card {
  background: #fffbeb;
  border: 1.5px solid #f59e0b;
  border-radius: 8px;
  padding: 12px 14px;
  margin-bottom: 16px;
}

.clarification-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.clarification-prompt {
  margin: 0 0 10px;
  font-size: 13.5px;
  line-height: 1.55;
  color: #78350f;
}

.clarification-actions {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}

.structured-panels {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 18px;
}

.domain-block {
  border-radius: 8px;
  padding: 10px 14px;
  border: 1px solid var(--border-color);
}

.domain-block--archive {
  background: var(--archive-bg);
  border-color: #99f6e4;
}

.domain-block--self {
  background: var(--self-bg);
  border-color: #bfdbfe;
}

.domain-block--gaps {
  background: var(--gap-bg);
  border-color: #fde68a;
}

.domain-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.domain-list {
  margin: 0;
  padding-left: 18px;
  font-size: 13.5px;
  line-height: 1.55;
}

.questions-section {
  margin-bottom: 18px;
}

.section-subtitle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 10px;
}

.question-card {
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  border-radius: 8px;
  padding: 12px 14px;
  margin-bottom: 10px;
}

.question-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}

.question-prompt {
  font-weight: 600;
  font-size: 14px;
}

.question-reason {
  margin-bottom: 10px;
  font-size: 12.5px;
}

.question-options {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.message-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.msg-bubble {
  border: 1px solid var(--border-color);
  border-radius: 8px;
  padding: 10px 14px;
  background: #ffffff;
}

.msg-bubble--user {
  background: #eff6ff;
  border-color: #bfdbfe;
}

.msg-bubble--system {
  background: #f8fafc;
  border-style: dashed;
}

.msg-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}

.msg-content {
  font-size: 14px;
  line-height: 1.65;
  white-space: pre-wrap;
}

.side-block-title {
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 10px;
  display: flex;
  align-items: center;
}

.facts-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.fact-item {
  border: 1px solid var(--border-color);
  border-radius: 8px;
  padding: 10px 12px;
  background: var(--bg-subtle);
}

.fact-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.fact-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.fact-label {
  font-size: 13px;
  font-weight: 600;
}

.fact-meta-row {
  margin-top: 4px;
  font-size: 12px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
}

.fact-actions {
  margin-top: 6px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.missing-list {
  margin: 0;
  padding-left: 18px;
  font-size: 13.5px;
  line-height: 1.6;
  color: #92400e;
}

.inference-list,
.crosscheck-list,
.evidence-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.inference-card,
.crosscheck-card,
.evidence-card {
  border: 1px solid var(--border-color);
  border-radius: 8px;
  padding: 10px 12px;
  background: #ffffff;
}

.inference-card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}

.inference-meta {
  font-size: 12.5px;
  margin-bottom: 8px;
}

.dist-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 8px 0;
}

.dist-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.dist-label {
  font-size: 12.5px;
  min-width: 90px;
}

.empty-dist-note {
  padding: 6px 0;
  font-size: 12.5px;
}

.reason-box {
  margin-top: 6px;
  padding: 6px 8px;
  background: var(--bg-subtle);
  border-radius: 6px;
  font-size: 12.5px;
  line-height: 1.5;
}

.summary-chips {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.comp-detail {
  font-size: 12.5px;
  line-height: 1.55;
}

.evidence-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}

.evidence-title {
  font-size: 13.5px;
  font-weight: 600;
}

.evidence-preview {
  font-size: 12.5px;
  color: var(--text-secondary);
  line-height: 1.5;
  margin-bottom: 8px;
  white-space: pre-wrap;
}

.evidence-card-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.standards-search-box {
  margin-top: 18px;
  padding-top: 16px;
  border-top: 1px dashed var(--border-color);
}

.std-search-controls {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 10px;
}

.std-search-filters {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
</style>
