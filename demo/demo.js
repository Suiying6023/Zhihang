'use strict';
const $ = id => document.getElementById(id);
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const bucketName = {top150:'优先候选',gap_pool:'高潜缺口',reserve_pool:'候补观察',rejected:'筛选未通过'};
const statusName = {draft:'未发草稿',sent:'已发历史样本',stale:'待重算草稿'};
const kindName = {greet:'招呼草稿',resume_bullets:'定制简历要点',resume_pdf:'简历文档'};
const decisionName = {pending:'待决定',approved:'已登记补齐计划',parked:'暂存观望',abandoned:'已战略放弃',mastered:'已掌握'};
let state;
let selectedTab = 'opportunities';
let sandboxInitialized = false;
const SQL_PRESETS = {
  city: 'SELECT city, COUNT(*) AS job_count, ROUND(AVG(rank_score), 1) AS avg_score FROM v_active_opportunities GROUP BY city ORDER BY job_count DESC',
  delete: 'DELETE FROM opportunities',
  facts: 'SELECT * FROM facts',
  limit: 'SELECT canonical_id, company_name, title, city, rank_score FROM v_active_opportunities ORDER BY rank_score DESC LIMIT 999',
};
const BLOCK_LABELS = {non_select:'AST 写操作拦截',table_not_allowed:'白名单视图拦截',multi_statement:'多语句拦截',syntax_error:'SQL 语法拦截',execution_error:'只读执行拦截'};

async function api(path, method = 'GET', body) {
  const options = {method,headers:{'Content-Type':'application/json'}};
  if (body !== undefined) options.body = JSON.stringify(body);
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || data));
  return data;
}

function showTab(name) {
  selectedTab = name;
  document.querySelectorAll('.view').forEach(el => { el.hidden = el.id !== name; });
  document.querySelectorAll('[data-tab]').forEach(el => el.setAttribute('aria-selected', String(el.dataset.tab === name)));
  if (name === 'sandbox' && !sandboxInitialized) {
    sandboxInitialized = true;
    runSearchDemo('重排', 'hybrid', true);
    runSqlDemo(SQL_PRESETS.city);
  }
}

function factCitations(ids) {
  return ids.map(id => `<button class="citation" data-fact="${escapeHtml(id)}">引用 ${escapeHtml(id)}</button>`).join('');
}

function heading(title, description, badge = '') {
  return `<div class="view-head"><div><h2>${title}</h2><p>${description}</p></div>${badge ? `<span class="tag">${badge}</span>` : ''}</div>`;
}

function jobCard(job) {
  const fields = [['fresh_exp','应届与经验',35],['tech_overlap','技术与事实匹配',30],['hr_active','招聘者活跃',20],['certainty','薪资与双休',15]];
  const bd = job.breakdown;
  return `<article class="card ${job.risk_flags.length ? 'risk-card' : ''}"><div class="job-top"><div><span class="tag">${escapeHtml(bucketName[job.pool_bucket])}</span><h3>${escapeHtml(job.title)}</h3><div class="job-meta">${escapeHtml(job.company_name)} · ${escapeHtml(job.city)}<br>${escapeHtml(job.salary_text)}</div></div><div class="score"><strong>${escapeHtml(job.rank_score)}</strong><small> /100</small></div></div>${fields.map(([key,label,max]) => `<div class="score-row"><span>${label}</span><div class="bar"><i style="width:${Math.max(0,Math.min(100,100 * Number(bd[key] || 0) / max))}%"></i></div><b>${escapeHtml(bd[key])} / ${max}</b></div>`).join('')}<div class="risk-line ${job.risk_flags.length ? 'bad' : ''}">${job.risk_flags.length ? job.risk_flags.map(escapeHtml).join('；') : '风险扣分'}<strong>${escapeHtml(bd.risk_penalty || 0)} 分</strong></div><details><summary>查看评分依据与岗位原文</summary><p class="description">${escapeHtml(job.job_description)}</p><p>技能命中：${escapeHtml((bd.matched_skills || []).join('、')) || '无'}<br>缺口：${escapeHtml(job.missing_skills.join('、')) || '无'}<br>成立时间：${escapeHtml(job.founded_date)} · 注册资本 ${escapeHtml(job.registered_capital_wan)} 万元</p><div class="mono">${escapeHtml(job.canonical_id)}</div></details></article>`;
}

function renderOpportunities() {
  const featured = state.manifest.featured_canonical_ids.map(id => state.opportunities.find(o => o.canonical_id === id)).filter(Boolean);
  $('opportunities').innerHTML = heading('候选与风险对照','四个维度计分，风险单独扣除。分数由真实规则计算。','35 + 30 + 20 + 15') + `<div class="cards-grid">${featured.map(jobCard).join('')}</div><details><summary>展开全部 ${state.opportunities.length} 个合成岗位</summary><div class="table-wrap"><table><thead><tr><th>公司 / 岗位</th><th>评分</th><th>风险扣分</th><th>分组</th><th>技能缺口</th></tr></thead><tbody>${state.opportunities.map(o => `<tr><td>${escapeHtml(o.company_name)}<br>${escapeHtml(o.title)}</td><td>${o.rank_score}</td><td>${escapeHtml(o.breakdown.risk_penalty || 0)}</td><td>${escapeHtml(bucketName[o.pool_bucket])}</td><td>${escapeHtml(o.missing_skills.join('、')) || '—'}</td></tr>`).join('')}</tbody></table></div></details>`;
}

function renderGaps(cards) {
  $('gaps').innerHTML = heading('把有限时间投向可验证的缺口','Rerank 聚合多岗需求；跨栈能力单独评估投入。','由真实缺口引擎生成') + `<div class="gap-grid">${cards.map(card => `<article class="card"><span class="tag ${card.tier === 'T3' ? 'red' : ''}">${escapeHtml(card.tier)} · ${card.tier === 'T3' ? '建议战略放弃' : '优先评估补齐'}</span><span class="tag">${escapeHtml(decisionName[card.decision] || card.decision)}</span><h3>${escapeHtml(card.display_name)}</h3><p>${escapeHtml(card.intuition_plain)}</p><div class="cost"><div><strong>${card.unlock_count}</strong><small>相关高潜岗位</small></div><div><small>预计本人投入</small>${escapeHtml(card.user_cost_text)}</div></div><details open><summary>查看能影响哪些岗位</summary>${card.unlock_preview.map(o => `<p>${escapeHtml(o.company_name)} · ${escapeHtml(o.rank_score)} 分<br>${escapeHtml(o.title)}</p>`).join('')}</details><details><summary>补齐计划与当前能力边界</summary><p>${escapeHtml(card.gap_summary)}</p><ol class="description">${card.action_plan.map(step => `<li>${escapeHtml(step)}</li>`).join('')}</ol></details><div class="button-row"><button class="small-btn" data-gap="${escapeHtml(card.skill_key)}" data-decision="approved">登记补齐计划</button><button class="small-btn" data-gap="${escapeHtml(card.skill_key)}" data-decision="parked">暂存观望</button><button class="small-btn danger" data-gap="${escapeHtml(card.skill_key)}" data-decision="abandoned">战略放弃</button></div></article>`).join('')}</div><p class="note">登记计划只保存决定。实验生成与结果核验尚未实现；这里不会写入已掌握事实，也不会声称岗位已解锁。</p>`;
}

function renderInbox(attentions) {
  const incoming = state.interactions.filter(row => row.direction === 'in');
  const messages = incoming.map(row => `<article class="message"><div class="message-head"><span>林女士（演示） · HR 来信</span><time>${escapeHtml(row.occurred_at.slice(11,16))}</time></div><p>${escapeHtml(row.content)}</p></article>`).join('');
  const replies = state.reply_drafts.map(event => `<article class="message reply"><div class="message-head"><span>本地回复草稿 · 未发送</span><time>${escapeHtml(event.occurred_at.slice(11,16))}</time></div><p>${escapeHtml(event.payload.reply_text)}</p><div class="citations">事实依据<br>${factCitations(event.payload.cited_fact_ids || [])}</div><details><summary>查看事件引用</summary><div class="mono">来信事件：${escapeHtml(event.payload.event_id)}<br>草稿事件：${escapeHtml(event.event_id)}</div></details></article>`).join('');
  $('inbox').innerHTML = heading('来信先分流，承诺由本人确认','safe_auto：客观问题查事实，约面、谈薪及无依据的问题转入 Attention。','本地草稿 · 非平台发送') + `<div class="two-column"><div><h3 class="panel-title">合成来信与回复</h3>${messages || '<div class="empty">点击“HR 问到岗”，导入一条 20:30 的合成消息。</div>'}${replies}</div><div><h3 class="panel-title">需要我处理（Attention） · ${attentions.filter(a => a.status === 'open').length}</h3>${attentions.map(a => `<article class="card attention"><span class="tag amber">${a.status === 'open' ? '等待本人决定' : '已处理'}</span><h3>${escapeHtml(a.title)}</h3><p>${escapeHtml(a.question)}</p><div class="mono">${escapeHtml(a.attention_id)}</div></article>`).join('') || '<div class="empty">点击“HR 约面”，生成一条需要本人确认的待办。</div>'}<p class="note">同一消息再次导入不会增加回复、待办或推进次数。</p><a href="/conversations">打开完整收件记录 ↗</a></div></div><details><summary>查看事件记录与事实变化</summary><div class="table-wrap"><table><thead><tr><th>事件类型</th><th>时间</th><th>事件 ID</th></tr></thead><tbody>${state.events.map(e => `<tr><td>${escapeHtml(({HrMessageReceived:'收到 HR 来信',HrReplyDrafted:'生成本地回复草稿',BossConversationMessage:'导入收件消息',FactChanged:'个人事实已变更',GapCardDecision:'缺口决策已登记'})[e.event_type] || e.event_type)}</td><td>${escapeHtml(e.occurred_at)}</td><td>${escapeHtml(e.event_id)}</td></tr>`).join('')}</tbody></table></div></details>`;
}

function renderMaterials() {
  const changed = state.last_fact_change;
  const versions = changed ? `<div class="version-line">事实已替换 → 未发草稿标记 stale → 重算完成。${changed.material_changes.filter(m => m.after_version > m.before_version).map(m => `${escapeHtml(kindName[m.kind])} v${m.before_version} → v${m.after_version}`).join('；')}。已发历史样本保持原版本。</div>` : '';
  $('materials').innerHTML = heading('草稿随事实更新，已发材料固定','材料中的每条经历都带 fact_id；已发历史样本仍引用当时的事实版本。') + `<div class="lock"><span>${state.sent_unchanged ? '✓ 已发内容与引用保持不变' : '已发材料校验失败'}</span><small>SQLite 触发器已实际拦截：内容、事实引用、发送状态修改</small></div>${versions}<div class="cards-grid">${state.materials.map(m => `<article class="card"><div class="job-top"><div><span class="tag ${m.status === 'sent' ? 'amber' : ''}">${escapeHtml(statusName[m.status])}</span><h3>${escapeHtml(kindName[m.kind])}</h3></div><div class="score"><strong>v${m.version}</strong></div></div>${m.status === 'sent' ? '<p>合成历史样本，仅用于验证已发材料的保护规则。</p>' : '<p>可继续修改的本地材料草稿。</p>'}<div class="material-body">${m.content.greeting ? `<p>${escapeHtml(m.content.greeting)}</p>` : `<ul>${(m.content.bullets || []).map(b => `<li>${escapeHtml(b.text)}<div>${factCitations([b.fact_id])}</div></li>`).join('')}</ul>`}</div><div class="citations">引用事实：${factCitations(m.cited_fact_ids)}</div><details><summary>查看版本元数据</summary><div class="mono">材料 ID：${escapeHtml(m.material_id)}<br>更新时间：${escapeHtml(m.updated_at)}<br>历史发送标记：${escapeHtml(m.sent_at || '未发送')}</div></details></article>`).join('')}</div>`;
}

function renderFacts() {
  $('facts').innerHTML = heading('对外只写有依据的事实','内部掌握度备注保留在事实库；招聘者看到经过整理的事实摘要。','点击引用可定位到具体事实') + state.facts.map(f => `<article class="card ${f.status === 'superseded' ? 'superseded' : ''}" id="fact-${escapeHtml(f.fact_id)}"><span class="tag ${f.status === 'superseded' ? 'amber' : ''}">${f.status === 'active' ? '当前事实' : '历史事实 · 已替换'}</span><h3>${escapeHtml(f.predicate)}</h3><div class="fact-public"><span class="tag">招聘者可读摘要</span><br>${escapeHtml(f.public_summary)}</div>${f.internal_notes ? `<div class="fact-private"><strong>内部掌握度备注 · 不进入对外材料</strong>${escapeHtml(f.internal_notes)}</div>` : ''}<div class="citations">${f.skills.map(skill => `<span class="tag">${escapeHtml(skill)}</span>`).join('')}</div><div class="fact-source">合成样本来源：${escapeHtml(f.source_ref)} · ${f.source_kind === 'self_stated' ? '本人陈述（演示）' : escapeHtml(f.source_kind)}</div><div class="mono">fact_id：${escapeHtml(f.fact_id)}${f.superseded_by ? '<br>替换为：' + escapeHtml(f.superseded_by) : ''}</div><details><summary>查看事实原文</summary><p>${escapeHtml(f.value)}</p></details></article>`).join('');
}

function highlightTerm(text, query) {
  const safe = escapeHtml(text);
  const q = (query || '').trim();
  if (!q) return safe;
  const escaped = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return safe.replace(new RegExp(escaped, 'gi'), m => `<mark>${m}</mark>`);
}

function renderSandboxShell() {
  if ($('sandbox').dataset.ready) return;
  $('sandbox').dataset.ready = '1';
  $('sandbox').innerHTML = heading('混合检索与 AST 只读 SQL 沙箱', 'FTS5 trigram + <3 字中文短词 LIKE 分流与偏移哈希核验；sqlglot AST 白名单视图校验与 LIMIT 钳制。', '零写权限 · 确定性校验')
    + `<div class="sandbox-grid">`
    + `<article class="card"><div class="panel-head"><span class="tag">FTS5 + 短词 LIKE</span><h3>短词混合检索对比与引用核验</h3></div><p>FTS5 trigram 索引对少于 3 字的中文技术词默认零命中；混合检索自动分流参数化 LIKE，并为每条命中计算原文偏移与 SHA-256 锚点。</p>`
    + `<div class="button-row"><button class="small-btn" data-search-preset="重排">搜「重排」(纯 FTS5 vs 混合)</button><button class="small-btn" data-search-preset="微调">搜「微调」</button><button class="small-btn" data-search-preset="幂等">搜「幂等」</button><button class="small-btn" data-search-preset="LangGraph">搜「LangGraph」</button></div>`
    + `<form id="search-form" class="sandbox-bar"><input id="search-query" class="sandbox-input" value="重排" placeholder="输入关键词，如 重排 / 微调 / 幂等 / RAG" maxlength="80"><select id="search-mode" class="sandbox-select"><option value="compare">对比：纯 FTS5 vs 混合</option><option value="hybrid">仅混合检索</option><option value="fts_only">仅纯 FTS5</option></select><button type="submit" class="primary-btn">检索</button></form>`
    + `<div id="search-output" class="sandbox-out"><div class="empty">点击预设词或输入关键词开始检索对比。</div></div></article>`
    + `<article class="card"><div class="panel-head"><span class="tag">sqlglot AST Sandbox</span><h3>AST 只读 SQL 沙箱</h3></div><p>仅放行单条 SELECT 语句，白名单限定只读视图 <code>v_active_opportunities</code>，拒绝写操作与敏感表访问，外层 LIMIT 自动钳制至 ≤ 200。</p>`
    + `<div class="button-row"><button class="small-btn" data-sql-preset="city">按城市统计岗位分布（放行）</button><button class="small-btn danger" data-sql-preset="delete">注入攻击：DELETE FROM opportunities（AST 拦截）</button><button class="small-btn danger" data-sql-preset="facts">越权查表：SELECT * FROM facts（白名单拦截）</button><button class="small-btn" data-sql-preset="limit">LIMIT 钳制（999 → 200）</button></div>`
    + `<form id="sql-form"><textarea id="sql-input" class="sql-editor" rows="3" spellcheck="false">${escapeHtml(SQL_PRESETS.city)}</textarea><div class="button-row"><button type="submit" class="primary-btn">执行只读查询</button><span class="mono">允许视图：v_active_opportunities · 上限 200 行</span></div></form>`
    + `<div id="sql-output" class="sandbox-out"><div class="empty">点击预设或输入 SQL 测试 AST 校验与执行结果。</div></div></article>`
    + `</div>`;
}

async function runSearchDemo(query, mode = 'hybrid', compare = true) {
  const out = $('search-output');
  if (!out) return;
  out.innerHTML = '<div class="empty">正在检索并校验原文偏移与 SHA-256…</div>';
  try {
    const data = await api('/api/demo/search', 'POST', {query, mode, limit: 10, compare});
    const hybrid = data.mode === 'hybrid' ? data : data.comparison;
    const fts = data.mode === 'fts_only' ? data : data.comparison;
    let strip = '';
    if (compare && hybrid && fts) {
      strip = `<div class="compare-strip"><div class="compare-box ${fts.total_hits === 0 ? 'warn' : ''}"><span>纯 FTS5 trigram</span><strong>${fts.total_hits} 命中</strong><small>${fts.elapsed_ms} ms · ${escapeHtml(fts.strategy)}</small></div><div class="compare-arrow">→</div><div class="compare-box good"><span>混合检索（${hybrid.short_term_routed ? '短词 LIKE 分流' : 'FTS5 trigram'}）</span><strong>${hybrid.total_hits} 命中</strong><small>${hybrid.elapsed_ms} ms · ${escapeHtml(hybrid.strategy)}</small></div></div>`;
    } else {
      strip = `<div class="sql-verdict ok"><strong>${data.mode === 'hybrid' ? '混合检索' : '纯 FTS5'} · ${data.total_hits} 条命中</strong><span>策略：${escapeHtml(data.strategy)} · ${data.elapsed_ms} ms</span></div>`;
    }
    const shown = compare && hybrid ? hybrid : data;
    const tamper = data.tamper_check ? `<div class="note">防篡改自检：将首条命中哈希替换为全零后触发 <code>verify_citation</code> → <strong class="status-good">${data.tamper_check.rejected ? '已拒绝' : '未拦截'}</strong>（${escapeHtml(data.tamper_check.reason)}）</div>` : '';
    const cards = shown.hits.length ? shown.hits.map(hit => `<div class="hit-card"><div class="hit-top"><div><strong>${escapeHtml(hit.title)}</strong><div class="job-meta">${escapeHtml(hit.company_name)} · ${escapeHtml(hit.city)} · ${escapeHtml(hit.rank_score)} 分</div></div><span class="badge-ok">${hit.citation_verified ? '✓ 原文核验通过' : '✕ 核验失败'}</span></div><p class="hit-excerpt">${highlightTerm(hit.excerpt, shown.query)}</p><div class="mono">anchor：${escapeHtml(hit.anchor_field)}[${hit.start_offset}:${hit.end_offset}] · sha256：${escapeHtml(hit.text_sha256.slice(0, 16))}…</div></div>`).join('') : `<div class="empty">当前模式下未命中「${escapeHtml(shown.query)}」。</div>`;
    out.innerHTML = strip + cards + tamper;
  } catch (error) {
    out.innerHTML = `<div class="sql-verdict err"><strong>检索失败</strong><span>${escapeHtml(error.message)}</span></div>`;
  }
}

async function runSqlDemo(sql) {
  const out = $('sql-output');
  if (!out) return;
  out.innerHTML = '<div class="empty">正在解析 SQL AST 并在只读视图执行…</div>';
  try {
    const res = await api('/api/demo/sql', 'POST', {sql, max_rows: 200});
    if (!res.allowed) {
      const label = BLOCK_LABELS[res.block_category] || 'AST 安全拦截';
      out.innerHTML = `<div class="sql-verdict err"><strong>✕ ${escapeHtml(label)}</strong><span>${res.elapsed_ms} ms · 零写入</span></div><p class="description">${escapeHtml(res.blocked_reason)}</p><div class="code-block">${escapeHtml(sql)}</div>`;
      return;
    }
    const clampNote = res.limit_clamped ? ' · LIMIT 已自动钳制至 200' : '';
    const head = res.columns.map(c => `<th>${escapeHtml(c)}</th>`).join('');
    const previewRows = res.rows.slice(0, 20);
    const body = previewRows.map(r => `<tr>${r.map(v => `<td>${escapeHtml(v)}</td>`).join('')}</tr>`).join('');
    const more = res.row_count > previewRows.length ? `<div class="note">共返回 ${res.row_count} 行（页面展示前 ${previewRows.length} 行）。</div>` : '';
    out.innerHTML = `<div class="sql-verdict ok"><strong>✓ AST 放行 · 返回 ${res.row_count} 行${clampNote}</strong><span>${res.elapsed_ms} ms · 只读模式</span></div><div class="code-block">${escapeHtml(res.rewritten_sql)}</div>${res.columns.length ? `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>` : ''}${more}`;
  } catch (error) {
    out.innerHTML = `<div class="sql-verdict err"><strong>请求失败</strong><span>${escapeHtml(error.message)}</span></div>`;
  }
}

async function refresh() {
  const [next, cards, attentions] = await Promise.all([api('/api/demo/state'),api('/api/gap-cards'),api('/api/attentions')]);
  state = next;
  const metrics = [['优先候选',state.counts.top,'真实规则筛排 · 100 分制'],['高潜缺口',state.counts.gap,'聚合技能需求与预计投入'],['本地回复草稿',state.counts.reply_drafts,'引用事实 · 等待本人核对'],['平台发送',state.counts.platform_sends,'演示只在本机读写']];
  $('metrics').innerHTML = metrics.map(([label,value,note]) => `<div class="metric"><span class="label">${label}</span><strong>${value}</strong><small>${note}</small></div>`).join('');
  renderOpportunities(); renderGaps(cards); renderInbox(attentions); renderMaterials(); renderFacts(); renderSandboxShell();
  showTab(selectedTab);
}

async function runAction(action) {
  document.querySelectorAll('.action-grid button').forEach(b => { b.disabled = true; });
  $('action-result').className = '';
  $('action-result').textContent = '正在本地处理…';
  try { await action(); }
  catch (error) { $('action-result').className = 'error'; $('action-result').textContent = error.message; }
  finally { document.querySelectorAll('.action-grid button').forEach(b => { b.disabled = false; }); }
}

document.addEventListener('click', async event => {
  const tab = event.target.closest('[data-tab]');
  if (tab) showTab(tab.dataset.tab);
  const citation = event.target.closest('[data-fact]');
  if (citation) {
    showTab('facts');
    $('fact-' + citation.dataset.fact)?.scrollIntoView({behavior:'smooth',block:'center'});
  }
  const scenario = event.target.closest('[data-scenario]');
  if (scenario) await runAction(async () => {
    const started = performance.now();
    const snapshot = await api('/api/demo/scenarios/' + scenario.dataset.scenario);
    const result = await api('/api/conversations/local/import','POST',snapshot);
    await refresh(); showTab('inbox');
    const duplicate = result.added === 0;
    const duration = Math.round(performance.now() - started);
    $('action-result').textContent = duplicate ? `重复导入：新增消息 0 条，未重复推进。耗时 ${duration} 毫秒。` : (scenario.dataset.scenario === 'arrival' ? `已生成引用事实的本地回复草稿，未发送。处理及刷新耗时 ${duration} 毫秒。` : `约面来信已进入 Attention，等待本人决定。处理及刷新耗时 ${duration} 毫秒。`);
  });
  if (event.target.closest('#fact-change')) await runAction(async () => {
    const result = await api('/api/demo/fact-change','POST');
    await refresh(); showTab('materials');
    $('action-result').textContent = result.already_applied ? '本场景已执行：保留重算后的草稿与原已发版本。重新演示可在停止服务后使用 --reset。' : '事实已更新，未发草稿经过 stale 状态重算；已发内容与引用零改动。SQLite 触发器的三项改写拦截均通过。';
  });
  const decision = event.target.closest('[data-gap]');
  if (decision) {
    decision.disabled = true;
    await runAction(async () => {
      const result = await api('/api/gap-cards/' + encodeURIComponent(decision.dataset.gap) + '/decide','POST',{decision:decision.dataset.decision});
      await refresh(); $('action-result').textContent = result.message;
    });
    decision.disabled = false;
  }
  const searchPreset = event.target.closest('[data-search-preset]');
  if (searchPreset) {
    const q = searchPreset.dataset.searchPreset;
    if ($('search-query')) $('search-query').value = q;
    if ($('search-mode')) $('search-mode').value = 'compare';
    await runSearchDemo(q, 'hybrid', true);
  }
  const sqlPreset = event.target.closest('[data-sql-preset]');
  if (sqlPreset) {
    const sql = SQL_PRESETS[sqlPreset.dataset.sqlPreset] || '';
    if ($('sql-input')) $('sql-input').value = sql;
    await runSqlDemo(sql);
  }
});

document.addEventListener('submit', async event => {
  if (event.target.id === 'search-form') {
    event.preventDefault();
    const q = ($('search-query')?.value || '').trim();
    const sel = $('search-mode')?.value || 'compare';
    if (!q) return;
    await runSearchDemo(q, sel === 'fts_only' ? 'fts_only' : 'hybrid', sel === 'compare');
  }
  if (event.target.id === 'sql-form') {
    event.preventDefault();
    const sql = ($('sql-input')?.value || '').trim();
    if (!sql) return;
    await runSqlDemo(sql);
  }
});

refresh().catch(error => { $('action-result').className = 'error'; $('action-result').textContent = '演示数据读取失败：' + error.message; });
