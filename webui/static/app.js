/* AI 影视工坊 — web UI for the AFE ComfyUI pipeline. Plain JS, no build step. */
'use strict';

const $ = (sel, el = document) => el.querySelector(sel);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const sleep = ms => new Promise(r => setTimeout(r, ms));

const STEPS = [
  { n: 1, title: '剧本', sub: '读这一稿', verb: '① 分析剧本' },
  { n: 2, title: '素材', sub: '添加、删除、单张生成', verb: '② 生成素材' },
  { n: 3, title: '首帧', sub: '用选中的素材', verb: '③ 生成首帧' },
  { n: 4, title: '视频', sub: '每镜自选人物、道具、背景', verb: '④ 渲染视频' },
  { n: 5, title: '成片', sub: '接上做好的镜', verb: '⑤ 合成成片' },
];
const VIEWS = [['est', '全景'], ['med', '中景'], ['atm', '氛围']];

const S = {
  project: localStorage.getItem('afe_project') || 'afe_project',
  opts: { styles: [], episodes: [], projects: [], defaults: {} },
  view: null,
  settings: {},
  sel: { cast: {}, scene: {}, kf: {} },
  redo: { cast: {}, scene: {}, kf: {}, video: {}, prop: {} },
  long: {}, links: {}, shotCast: {}, shotProps: {}, shotPlace: {}, notes: {}, castNotes: {}, sceneNotes: {}, propNotes: {}, genders: {}, skip: new Set(),
  open: {}, tab: 'shots', beat: '', scriptTab: 'plot',
  run: null, dock: null,
  clientId: 'afe-' + Math.random().toString(36).slice(2),
  ws: null, saveTimer: null,
};

/* ── tiny helpers for "1:2, 3:1" style settings ─────────────────────────── */
function parsePairs(text) {
  const out = {};
  String(text || '').split(/[,;，；\n]+/).forEach(item => {
    const m = item.trim().match(/^(.+?)\s*[:=：]\s*(\d+(?:\.\d+)?)$/);
    if (m) out[m[1].trim()] = Number(m[2]);
  });
  return out;
}
const composePairs = obj => Object.entries(obj).filter(([, v]) => v).map(([k, v]) => `${k}:${v}`).join(', ');
function parseGenders(text) {
  const out = {};
  String(text || '').split(/[,;，；\n]+/).forEach(item => {
    const m = item.trim().match(/^(.+?)\s*[:=：]\s*(female|male|女|男|女性|男性)$/i);
    if (!m) return;
    out[m[1].trim()] = /^(female|女|女性)$/i.test(m[2]) ? 'female' : 'male';
  });
  return out;
}
function castGender(name, fallback) {
  const chosen = S.genders[name];
  if (chosen === 'female' || chosen === 'male') return chosen;
  const g = String(fallback || '').toLowerCase();
  if (/female|woman|girl|女/.test(g)) return 'female';
  if (/male|man|boy|男/.test(g)) return 'male';
  return '';
}
function genderSelect(name, fallback) {
  const cur = castGender(name, fallback);
  return `<label class="gender">性别<select data-gender="${esc(name)}">
    <option value="" ${cur ? '' : 'selected'}>未选</option>
    <option value="female" ${cur === 'female' ? 'selected' : ''}>女</option>
    <option value="male" ${cur === 'male' ? 'selected' : ''}>男</option>
  </select></label>`;
}
function parseLinkText(text) {
  const out = {};
  String(text || '').split(/\n+/).forEach(line => {
    const m = line.trim().match(/^(shot_\d+|\d+)\s*[:=：]\s*(.+)$/i);
    if (!m) return;
    const n = /^\d+$/.test(m[1]) ? Number(m[1]) : Number(m[1].replace(/^shot_/i, ''));
    if (!n) return;
    out['shot_' + String(n).padStart(3, '0')] = m[2].trim();
  });
  return out;
}
const composeLinks = obj => Object.entries(obj).filter(([, v]) => String(v || '').trim())
  .map(([k, v]) => `${k}: ${String(v).replace(/\s+/g, ' ').trim()}`).join('\n');
function shotKey(raw) {
  const text = String(raw || '').trim();
  if (/^\d+$/.test(text)) return 'shot_' + String(Number(text)).padStart(3, '0');
  const m = text.match(/^shot_(\d+)$/i);
  return m ? 'shot_' + String(Number(m[1])).padStart(3, '0') : text;
}
function parseShotNames(text) {
  const out = {};
  String(text || '').split(/\n+/).forEach(line => {
    const m = line.trim().match(/^(shot_\d+|\d+)\s*[:=：]\s*(.*)$/i);
    if (!m) return;
    out[shotKey(m[1])] = m[2].split(/[,，、]+/).map(x => x.trim()).filter(Boolean);
  });
  return out;
}
const composeShotNames = obj => Object.entries(obj)
  .map(([k, names]) => `${k}: ${(names || []).join('，')}`).join('\n');
function parseShotPlaces(text) {
  const out = {};
  String(text || '').split(/\n+/).forEach(line => {
    const m = line.trim().match(/^(shot_\d+|\d+)\s*[:=：]\s*(.+)$/i);
    if (!m) return;
    const rest = m[2].trim();
    const p = rest.match(/^(.+?)(?:\s*[:|：]\s*([123]))?$/);
    if (!p) return;
    out[shotKey(m[1])] = { name: p[1].trim(), view: Number(p[2] || 0) };
  });
  return out;
}
const composeShotPlaces = obj => Object.entries(obj).filter(([, v]) => v && v.name)
  .map(([k, v]) => `${k}: ${v.name}${v.view ? ':' + v.view : ''}`).join('\n');
function parseCastNotes(text) {
  const out = {};
  String(text || '').split(/\n+/).forEach(line => {
    const m = line.trim().match(/^(.+?)\s*[:=：]\s*(.+)$/);
    if (!m) return;
    out[m[1].trim()] = m[2].trim();
  });
  return out;
}

function syncFromSettings() {
  const s = S.settings;
  S.sel.cast = parsePairs(s.cast_picks);
  S.sel.scene = parsePairs(s.scene_view_picks);
  S.sel.kf = parsePairs(s.kf_picks);
  S.redo.cast = parsePairs(s.cast_redo);
  S.redo.scene = parsePairs(s.scene_redo);
  S.redo.kf = parsePairs(s.kf_redo);
  S.redo.video = parsePairs(s.video_redo);
  S.redo.prop = parsePairs(s.props_redo);
  S.long = parsePairs(s.long_takes);
  S.links = parseLinkText(s.shot_links);
  S.shotCast = parseShotNames(s.shot_cast);
  S.shotProps = parseShotNames(s.shot_props);
  S.shotPlace = parseShotPlaces(s.shot_place);
  S.notes = parseLinkText(s.kf_notes);
  S.castNotes = parseCastNotes(s.cast_notes);
  S.sceneNotes = parseCastNotes(s.scene_notes);
  S.propNotes = parseCastNotes(s.props_notes);
  S.skip = new Set(String(s.skip_shots || '').split(/[,;，；\s]+/).filter(Boolean));
  S.genders = parseGenders(s.cast_genders);
}
function syncToSettings() {
  const s = S.settings;
  s.cast_picks = composePairs(S.sel.cast);
  s.scene_view_picks = composePairs(S.sel.scene);
  s.kf_picks = composePairs(S.sel.kf);
  s.cast_redo = composePairs(S.redo.cast);
  s.scene_redo = composePairs(S.redo.scene);
  s.kf_redo = composePairs(S.redo.kf);
  s.video_redo = composePairs(S.redo.video);
  s.long_takes = composePairs(S.long);
  s.shot_links = composeLinks(S.links);
  s.shot_cast = composeShotNames(S.shotCast);
  s.shot_props = composeShotNames(S.shotProps);
  s.shot_place = composeShotPlaces(S.shotPlace);
  s.kf_notes = composeLinks(S.notes);
  s.cast_notes = composeLinks(S.castNotes);
  s.scene_notes = composeLinks(S.sceneNotes);
  s.props_notes = composeLinks(S.propNotes);
  s.props_redo = composePairs(S.redo.prop);
  s.skip_shots = [...S.skip].join(', ');
  s.cast_genders = Object.entries(S.genders).filter(([, v]) => v === 'female' || v === 'male')
    .map(([k, v]) => `${k}:${v}`).join(', ');
}

/* ── network ────────────────────────────────────────────────────────────── */
async function api(path, body) {
  const opt = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  try {
    const r = await fetch(path, opt);
    let data = {};
    try { data = await r.json(); } catch (e) { data = { error: `服务器返回了意外内容（${r.status}）` }; }
    if (!r.ok && !data.error) data.error = `请求失败（${r.status}）`;
    return data;
  } catch (e) {
    const detail = e && e.message ? `：${e.message}` : '';
    return { error: `网络请求失败${detail}。请检查服务连接后重试。`, network_error: true };
  }
}
function saveSettingsSoon() {
  syncToSettings();
  clearTimeout(S.saveTimer);
  S.saveTimer = setTimeout(() => {
    api('/afe/api/settings', { project: S.project, settings: S.settings }).then(v => {
      if (v.error) showError(`设置保存失败：${v.error}`, '当前页面的设置仍保留。连接恢复后再次修改设置即可重试。');
    });
  }, 400);
}

function restorePersistedAnalysisRun(view) {
  const p = view && view.analysis_progress;
  // A claim is persisted before /prompt returns. Keep that state visible after
  // a reload so the customer can cancel/release it instead of losing access.
  const batch = p && (p.batches || []).find(b => b.status === 'running');
  if (!batch) return null;
  const promptId = batch.prompt_id ? String(batch.prompt_id) : null;
  const sameBatch = S.run && S.run.stage === 1
    && ((S.run.batchIndex === Number(batch.batch_index) && S.run.promptId === promptId)
      || (promptId && S.run.promptId === promptId));
  if (sameBatch) return null;
  S.run = {
    stage: 1,
    batchIndex: Number(batch.batch_index),
    promptId,
    labels: { '1': `分析剧本第${batch.batch_index}批` },
    label: promptId ? `第${batch.batch_index}批已提交，排队中…`
      : `第${batch.batch_index}批正在提交，可取消并恢复…`,
    t0: Date.now(),
    progress: null,
    persisted: true,
    submissionPending: !promptId,
  };
  return S.run;
}
async function loadProject(name, keep = false) {
  const v = await api('/afe/api/project?name=' + encodeURIComponent(name));
  if (v.error) { showError(v.error, '项目状态没有被覆盖。请检查服务连接后重试。'); return false; }
  S.view = v;
  S.project = v.project;
  localStorage.setItem('afe_project', v.project);
  S.settings = v.settings;
  const preset = `${S.settings.video_width}x${S.settings.video_height}`;
  if (preset === '832x480') { S.settings.video_width = 480; S.settings.video_height = 832; }
  if (preset === '1024x576') { S.settings.video_width = 720; S.settings.video_height = 1280; }
  syncFromSettings();
  const restoredRun = restorePersistedAnalysisRun(v);
  $('#projName').value = S.project;
  if (!keep) {
    S.open = {};
    S.open[currentStep()] = true;
  }
  render();
  if (restoredRun && restoredRun.promptId) monitorPrompt(restoredRun, restoredRun.promptId, 1, 'all', true);
  return true;
}

/* ── progress dock + websocket ──────────────────────────────────────────── */
function connectWs() {
  try {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    S.ws = new WebSocket(`${proto}://${location.host}/ws?clientId=${S.clientId}`);
    S.ws.onmessage = ev => {
      if (typeof ev.data !== 'string' || !S.run) return;
      let m; try { m = JSON.parse(ev.data); } catch (e) { return; }
      const d = m.data || {};
      if (d.prompt_id && d.prompt_id !== S.run.promptId) return;
      if (m.type === 'executing' && d.node) {
        S.run.label = S.run.labels[d.node] || S.run.label;
        S.run.progress = null;
      } else if (m.type === 'progress') {
        S.run.progress = { v: d.value, max: d.max };
      }
      renderDock();
    };
    S.ws.onclose = () => setTimeout(connectWs, 3000);
  } catch (e) { /* progress bar just stays indeterminate */ }
}

function renderDock() {
  const dock = $('#dock');
  const msg = $('#dockMsg'), bar = $('#dockBar'), time = $('#dockTime');
  const det = $('#dockDetail'), cancel = $('#dockCancel'), close = $('#dockClose');
  dock.classList.remove('err', 'ok');
  if (S.run) {
    dock.classList.remove('hidden');
    const sec = Math.floor((Date.now() - S.run.t0) / 1000);
    msg.innerHTML = `<b>${esc(S.run.label)}</b>`;
    time.textContent = `已用时 ${String(Math.floor(sec / 60)).padStart(2, '0')}:${String(sec % 60).padStart(2, '0')}`;
    const p = S.run.progress;
    bar.className = 'bar' + (p ? '' : ' indet');
    $('i', bar).style.width = p ? `${Math.round(100 * p.v / p.max)}%` : '';
    cancel.classList.remove('hidden'); close.classList.add('hidden'); det.classList.add('hidden');
  } else if (S.dock) {
    dock.classList.remove('hidden');
    dock.classList.add(S.dock.kind);
    msg.innerHTML = `<b>${esc(S.dock.text)}</b>`;
    time.textContent = '';
    bar.className = 'bar'; $('i', bar).style.width = S.dock.kind === 'ok' ? '100%' : '0';
    cancel.classList.add('hidden'); close.classList.remove('hidden');
    det.textContent = S.dock.detail || ''; det.classList.toggle('hidden', !S.dock.detail);
  } else {
    dock.classList.add('hidden');
  }
}
setInterval(() => { if (S.run) renderDock(); }, 1000);
const showError = (text, detail) => { S.dock = { kind: 'err', text, detail }; renderDock(); };
const showOk = text => { S.dock = { kind: 'ok', text }; renderDock(); };

/* ── running a step ─────────────────────────────────────────────────────── */
async function monitorPrompt(run, pid, stage = 1, part = 'all', restored = false) {
  let missing = 0, down = 0, lost = '';
  while (S.run === run) {
    await sleep(1500);
    let h = null;
    try { h = await (await fetch('/history/' + encodeURIComponent(pid))).json(); down = 0; } catch (e) {
      // ComfyUI may be restarting. Do not mark a task lost while its API is down.
      if (++down >= 8) { lost = '连接不上 ComfyUI（可能正在重启）。'; break; }
      continue;
    }
    if (h && h[pid]) break;
    try {
      const q = await (await fetch('/queue')).json();
      const live = [...(q.queue_running || []), ...(q.queue_pending || [])]
        .some(it => it && String(it[1]) === String(pid));
      missing = live ? 0 : missing + 1;
    } catch (e) { /* retry on the next round */ }
    if (missing >= 4) {
      try { h = await (await fetch('/history/' + encodeURIComponent(pid))).json(); } catch (e) { h = null; }
      if (h && h[pid]) break;
      lost = '任务被中断了。';
      break;
    }
  }
  if (S.run !== run) return;
  if (lost) {
    // The server checks the persisted prompt against both history and queue,
    // then atomically releases only this batch. Completed batches remain safe.
    const recovery = stage === 1
      ? await api('/afe/api/analysis/recover', { project: S.project, prompt_id: pid })
      : {};
    S.run = null;
    await loadProject(S.project, true);
    const detail = recovery.error && !recovery.network_error
      ? recovery.error
      : '已经完成的批次都保留着，请重新点击这一步的按钮，会接着做。';
    showError(lost + '这通常是因为 ComfyUI 被重启了（比如刚更新过）。' + detail);
    return;
  }
  run.label = '正在整理结果…'; renderDock();
  const c = await api('/afe/api/collect', { project: S.project, stage, part, prompt_id: pid });
  S.run = null;
  await loadProject(S.project, true);
  if (c.ok) {
    focusStep(stage);
    if (c.partial) {
      render();
      const p = S.view && S.view.analysis_progress;
      const failed = p && (p.failed_batches || []).length;
      if (p && !failed && p.analysis_status !== 'complete') {
        showOk(`这一镜已保存（${p.completed_shot_count || 0}/${p.target_shot_count || 0}），继续下一镜…`);
        return runStage(1);
      }
      showOk('这一镜已保存。失败的镜头请点「重试这一镜」。');
      return;
    }
    render();
    showOk(part === 'cast' ? '角色已重画完成，请在上面重新挑选'
      : part === 'scene' ? '这一处场景已重画，其他场景没有动'
      : part === 'prop' ? '这一件道具已重画，其他道具、场景和角色没有动'
      : part === 'kf' ? '这一张首帧已重画，其他分镜没有动'
      : `「${STEPS[stage - 1].title}」完成` + (stage < 5 ? `，可以进行下一步 ${STEPS[stage].verb}` : '，成片已生成'));
  } else if (c.cancelled) {
    S.dock = { kind: 'ok', text: c.error }; renderDock();
  } else {
    showError(c.error || '运行失败', c.details);
  }
}

async function runStage(stage, part = 'all', onlyShot = '') {
  if (S.run) return;
  syncToSettings();
  focusStep(stage);
  S.dock = null;
  S.run = { stage, promptId: null, labels: {}, label: '正在提交…', t0: Date.now(), progress: null };
  renderDock(); render();
  const run = S.run;
  const r = await api('/afe/api/run', {
    project: S.project, stage, part, only_shot: onlyShot, client_id: S.clientId, settings: S.settings,
  });
  if (r.error) {
    S.run = null;
    if (stage === 1) await loadProject(S.project, true);
    render();
    showError(r.error, r.details);
    return;
  }
  if (r.submission_pending) {
    S.run = null;
    await loadProject(S.project, true);
    showOk('当前批次正在提交，请稍后点击“继续分析”。');
    return;
  }
  if (r.complete) { S.run = null; await loadProject(S.project, true); showOk('剧本分析已完成，可以进行下一步'); return; }
  run.promptId = r.prompt_id; run.batchIndex = r.batch && Number(r.batch.batch_index) || null;
  run.labels = r.labels || {}; run.label = '已提交，排队中…';
  renderDock();
  return monitorPrompt(run, r.prompt_id, stage, part);
}
async function cancelRun() {
  const running = (S.view && S.view.analysis_progress && S.view.analysis_progress.batches || [])
    .find(b => b.status === 'running');
  const persisted = running && running.prompt_id ? running : null;
  const promptId = (S.run && S.run.promptId) || (persisted && String(persisted.prompt_id)) || '';
  const stage = (S.run && S.run.stage) || (running ? 1 : null);
  if (!stage) return;
  const r = await api('/afe/api/cancel', {
    project: S.project, stage, prompt_id: promptId,
  });
  if (r.error) {
    S.run = null;
    await loadProject(S.project, true);
    render();
    showError(`取消请求失败：${r.error}`, '已保留项目中已保存的结果。连接恢复后可以重新点击当前步骤继续。');
    return;
  }
  S.run = null;
  await loadProject(S.project, true);
  render();
  showOk('已取消当前任务。已完成批次已保留，可以继续分析。');
}

/* ── what is stale? (choices changed after a step was produced) ─────────── */
const norm = t => JSON.stringify(Object.entries(parsePairs(t)).filter(([, v]) => v).sort());
function changedSince(keys, used) {
  if (!used) return false;                       // projects from before this feature: don't guess
  return keys.some(k => (k === 'kf_variants' || k === 'shot_links' || k === 'shot_cast' || k === 'shot_props' || k === 'shot_place')
    ? String(S.settings[k] || '') !== String((used[k] ?? ''))
    : norm(S.settings[k]) !== norm(used[k]));
}
function staleList() {
  const v = S.view; if (!v) return [];
  const d = v.done || {}, u = v.used || {}, out = [];
  const refsChanged = k => u[k] && 'refs' in u[k] && (u[k].refs || '') !== (v.ref_sig || '');
  if (d['2'] && refsChanged('2'))
    out.push({ stage: 2, text: '你上传或更换了参考图，场景和角色需要按新的参考图重画（没变的不会重画）。' });
  if (d['3'] && (refsChanged('3') || changedSince(['cast_picks', 'cast_redo', 'scene_redo', 'scene_view_picks', 'props_redo', 'kf_picks', 'kf_variants', 'shot_links', 'shot_cast', 'shot_props', 'shot_place'], u['3'])))
    out.push({ stage: 3, text: '角色、场景或道具换过了。请先更新首帧，视频才会用上这些图。没换到的镜头会沿用原来的首帧。' });
  if (d['4'] && (Number(d['3']) > Number(d['4']) || changedSince(['video_redo', 'long_takes', 'shot_links'], u['4'])))
    out.push({ stage: 4, text: '首帧、时长或衔接提示词有变化，视频需要更新（只会重新渲染受影响的分镜）。' });
  if (d['5'] && (Number(d['4']) > Number(d['5']) || changedSince(['skip_shots'], u['5'])))
    out.push({ stage: 5, text: '视频有变化，成片需要重新合成。' });
  return out;
}

function renderSide() {
  const v = S.view, a = v.analysis, as = v.assets;
  let h = '<div class="side-card"><h3>这条片在用的图</h3><p class="mini">首帧用这里选中的场景、人物和道具来画。视频只动这张首帧，所以用的就是这些图。</p>';
  if (a && as) {
    h += '<h4>场景地点参考</h4>';
    (a.scenes || []).forEach((sc, i) => {
      const cur = S.sel.scene[i + 1] || 1, [key, vname] = VIEWS[cur - 1] || VIEWS[0];
      const url = (as.scene_images[key] || [])[i];
      if (url) h += `<div class="sel"><img src="${esc(url)}" alt=""><span><b>场景 ${i + 1}</b> ${esc(sc.scene_name)}<br><small>${vname}</small></span></div>`;
    });
    h += '<h4>角色形象</h4>';
    (a.cast || []).forEach((c, j) => {
      const imgs = (v.cast_images || []).filter(x => x.name === c.name);
      const cur = S.sel.cast[j + 1] || (imgs.find(x => x.chosen) || {}).variant || 1;
      const it = imgs.find(x => x.variant === cur) || imgs[0];
      if (it) h += `<div class="sel"><img src="${esc(it.url)}" alt="" class="tall"><span><b>${esc(c.name)}</b><br><small>${it.source === 'upload' ? '你的原图' : '版本 ' + it.variant}</small></span></div>`;
    });
  } else {
    h += '<p class="mini">还没有人物和场景。生成素材之后，这里显示这条片正在用的图。</p>';
  }
  const nKf = ((a && a.shots) || []).filter(x => v.keyframes[x.id]).length;
  if (nKf) h += `<h4>首帧</h4><p class="mini">已有 ${nKf} 个分镜首帧。视频使用每个分镜当前选用的版本。</p>`;
  const stale = staleList();
  if (stale.length) {
    h += `<div class="stale"><b>⚠ 需要更新</b>${stale.map(s => `<p>${esc(s.text)}</p>`).join('')}
      <button class="primary small" data-act="run" data-stage="${stale[0].stage}" ${S.run ? 'disabled' : ''}>现在更新：${STEPS[stage0(stale)].verb}</button></div>`;
  } else if (done(3)) {
    h += '<div class="fresh">✓ 已生成的内容都是按你当前的选择做的</div>';
  }
  $('#side').innerHTML = h + '</div>';
}
const stage0 = stale => stale[0].stage - 1;

/* ── rendering ──────────────────────────────────────────────────────────── */
const done = n => !!(S.view && S.view.done && S.view.done[String(n)]);
function currentStep() { for (let n = 1; n <= 5; n++) if (!done(n)) return n; return 5; }
const prereqOk = n => n === 1 || (S.view && S.view.has_analysis && (n === 2 || done(n - 1) || n <= currentStep()));
function viewingStep() {
  for (let n = 2; n <= 5; n++) if (S.open[n]) return n;
  return 1;
}
function focusStep(n) {
  for (let i = 2; i <= 5; i++) S.open[i] = i === n;
  S.open[n] = true;
}

function render() {
  if (!S.view) return;
  renderBanner(); renderStepper(); renderSide();
  const html = [renderStep1(), renderBoard(), renderStep2(), renderStep3(), renderStep4(), renderStep5()].join('');
  const keepScroll = window.scrollY;
  const ta = document.activeElement && document.activeElement.tagName === 'TEXTAREA';
  if (!ta) { $('#steps').innerHTML = html; window.scrollTo(0, keepScroll); }
  $('#projList').innerHTML = (S.opts.projects || []).map(p => `<option value="${esc(p)}">`).join('');
}

function renderBanner() {
  const s = S.settings;
  const chain = `<div class="chain"><b>素材</b><span>画进</span><b>首帧</b><span>再动</span><b>视频</b></div>`;
  $('#banner').innerHTML = s.test_mode
    ? `<div class="banner work">${chain}<div class="grow"><b>先做前 <input type="number" min="1" max="50" style="width:64px" data-set="test_shots" data-type="int" value="${esc(s.test_shots)}"> 镜</b></div>
       <label class="switch"><input type="checkbox" data-set="test_mode" data-type="bool" checked> 只做这几镜</label></div>`
    : `<div class="banner live">${chain}<div class="grow"><b>整条片</b>。全部镜头都做，已经做好的不重做。</div>
       <label class="switch"><input type="checkbox" data-set="test_mode" data-type="bool"> 只做这几镜</label></div>`;
}

function renderStepper() {
  const viewing = viewingStep();
  const cur = currentStep();
  const staleSet = new Set(staleList().map(s => s.stage));
  const chips = STEPS.map(st => {
    const busy = S.run && S.run.stage === st.n;
    const stale = staleSet.has(st.n);
    const cls = [busy ? 'busy' : '', stale ? 'stale' : '', done(st.n) ? 'done' : '', st.n === viewing ? 'on' : '', st.n === cur && st.n !== viewing ? 'cur' : ''].filter(Boolean).join(' ');
    const mark = busy ? '进行中' : stale ? '要更新' : done(st.n) ? '好了' : '';
    return `<button class="step-chip ${cls}" data-act="goto" data-step="${st.n}"><span class="n">${done(st.n) && !busy ? '✓' : st.n}</span>
      <span><span class="t">${st.title}</span><br><span class="s">${mark ? mark + ' · ' : ''}${st.sub}</span></span></button>`;
  }).join('');
  const bar = STEPS.map(st => `<button class="small ${st.n === viewing ? 'primary' : ''}" data-act="run" data-stage="${st.n}" ${(S.run || !prereqOk(st.n)) ? 'disabled' : ''}>${st.verb}</button>`).join('');
  $('#stepper').innerHTML = `<div class="step-row">${chips}</div><div class="workbar">${bar}</div>`;
}

function card(n, title, bodyHtml) {
  const isOpen = n === 1 || !!S.open[n];
  const tag = S.run && S.run.stage === n ? '<span class="tag">进行中</span>' : done(n) ? '<span class="tag ok">好了</span>' : '';
  return `<section class="card ${isOpen ? '' : 'closed'}" data-step="${n}">
    <div class="head" data-act="toggle" data-step="${n}"><h2>${title}</h2>${tag}</div>
    <div class="body">${bodyHtml}</div></section>`;
}
const runBtn = n => `<button class="primary" data-act="run" data-stage="${n}" ${(S.run || !prereqOk(n)) ? 'disabled' : ''}>${STEPS[n - 1].verb}</button>`;
const opt = (v, t, cur) => `<option value="${esc(v)}" ${String(v) === String(cur) ? 'selected' : ''}>${esc(t)}</option>`;

function shotJobLabel(b) {
  if (b && Number(b.shot_start) && Number(b.shot_start) === Number(b.shot_end)) return `镜头 ${b.shot_start}`;
  return `第${b.batch_index}批（镜头${b.shot_start}-${b.shot_end}）`;
}
function renderAnalysisProgress() {
  const p = S.view.analysis_progress;
  if (!p || p.analysis_status === 'none') return '';
  const batches = p.batches || [];
  const started = (p.target_shot_count || 0) > 0 || (p.completed_shot_count || 0) > 0
    || batches.some(b => b.status && b.status !== 'pending') || p.current_batch;
  if (!started && p.analysis_status !== 'complete') return '';
  const oneByOne = Number(p.batch_size) === 1;
  const current = p.analysis_status === 'complete' ? '分析完成'
    : p.current_batch ? (oneByOne ? `正在分析镜头 ${p.current_batch}` : `第 ${p.current_batch} 批`)
    : (p.failed_batches || []).length ? '等待重试' : '等待继续';
  const completed = `${p.completed_shot_count || 0}/${p.target_shot_count || 0}`;
  const failed = (p.batches || []).filter(b => b.status === 'failed');
  const chips = oneByOne ? '' : `<div class="batch-list">${(p.batches || []).map(b => `<span class="batch-chip ${esc(b.status)}">第${b.batch_index}批 ${b.status === 'completed' ? '✓' : b.status === 'failed' ? '失败' : b.status === 'running' ? '运行中' : '待处理'}</span>`).join('')}</div>`;
  return `<div class="batch-progress"><div class="batch-head"><b>${esc(current)}</b><span>已完成镜头 ${completed}</span></div>
    ${chips}
    ${failed.map(b => `<div class="batch-error">${esc(shotJobLabel(b))}：${esc(b.error || '未知错误')} <button class="small" data-act="retry-batch" data-batch="${b.batch_index}" ${S.run ? 'disabled' : ''}>重试这一镜</button></div>`).join('')}
    <div class="row batch-actions"><button class="primary small" data-act="continue-analysis" ${S.run || p.analysis_status === 'complete' ? 'disabled' : ''}>${oneByOne ? '继续下一镜' : '继续分析'}</button>
      <button class="small" data-act="cancel-analysis" ${S.run ? '' : 'disabled'}>${S.run && S.run.submissionPending ? '取消提交并恢复' : '取消'}</button></div></div>`;
}
function filmReel(shots) {
  if (!shots || !shots.length) return '';
  const v = S.view;
  const linked = shots.filter(x => x.continuity === 'continue').length;
  const rows = shots.map(x => {
    const cont = x.continuity === 'continue';
    const from = String(x.continuity_from || '').replace(/^shot_/i, '');
    const note = cont ? `接上 ${from || '上一镜'}` : '新机位';
    const sentence = S.links[x.id] || x.continuity_prompt || x.action_start || '';
    const secs = S.long[x.id] || x.duration || '';
    const kf = (v.keyframes || {})[x.id];
    const who = (x.chars || []).filter(Boolean).join('、');
    const open = S.beat === x.id;
    const num = String(x.id || '').replace(/^shot_/i, '');
    return `<article class="slate-row ${cont ? 'cont' : 'cut'} ${open ? 'open' : ''}">
      <b class="no">${esc(num)}</b>
      <span class="dur">${esc(secs)}<small>秒</small></span>
      <span class="cam">${esc(note)}</span>
      <div class="what">
        <strong>${esc(x.scene || '未标注场景')}</strong>
        <span>${esc([who, x.action_start].filter(Boolean).join(' · '))}</span>
        ${open ? `<label class="link-label">这一镜的句子<textarea data-link="${esc(x.id)}" data-auto="${esc(x.continuity_prompt || '')}" rows="3">${esc(sentence)}</textarea></label>` : `<p class="line">${esc(sentence)}</p>`}
      </div>
      <div class="pic">${kf ? `<img src="${esc(kf)}" alt="" loading="lazy">` : '<span class="ph">首帧</span>'}</div>
      <button class="small ghost" data-act="beat" data-shot="${esc(x.id)}">${open ? '收起' : '改这句'}</button>
    </article>`;
  }).join('');
  return `<div class="slate-meta">共 ${shots.length} 镜，同一机位 ${linked} 处。点「改这句」只改这一镜的说法，不改剧本。</div>
    <div class="slate">${rows}</div>`;
}
function renderBoard() {
  const a = S.view.analysis;
  const shots = (a && a.shots) || [];
  let lookup = '';
  if (a) {
    const chips = `<div class="chips"><span class="chip">${shots.length} 个分镜</span><span class="chip">${(a.scenes || []).length} 个场景</span>
      <span class="chip">${(a.cast || []).length} 个角色</span><span class="chip">${(a.props || []).length} 件道具</span></div>`;
    const tabs = [['shots', '分镜表'], ['cast', '角色'], ['scenes', '场景'], ['props', '道具']];
    let tbl = '';
    if (S.tab === 'shots') {
      tbl = `<table><tr><th>编号</th><th>场景 / 段落</th><th>角色</th><th>表情 / 微表情</th><th>动作起始 / 过程 / 结束</th><th>道具互动</th><th>运镜 / 节奏</th><th>对白</th></tr>${shots.map(x =>
        `<tr><td>${esc(x.id)}</td><td>${esc(x.scene)}<br><small>${esc(x.scene_id || '')} · ${esc(x.section_type || '')}</small></td><td>${esc((x.chars || []).join('、'))}</td>
        <td>${esc(x.expression || '')}<br><small>${esc(x.micro_expression || '')}</small></td>
        <td>${esc(x.action_start || '')}<br>${esc(x.action_process || '')}<br>${esc(x.action_end || '')}</td>
        <td>${esc((x.props || []).join('、'))}<br><small>${esc((x.prop_interactions || []).join('、'))}</small></td>
        <td>${esc(x.camera_motion || '')} · ${esc(x.pace || '')}</td><td>${esc(x.dialogue && x.dialogue !== '（无）' ? x.dialogue : '')}</td></tr>`).join('')}</table>`;
    } else if (S.tab === 'cast') {
      tbl = `<table><tr><th>角色</th><th>类型</th><th>外貌（AI 据此画形象）</th></tr>${(a.cast || []).map(c =>
        `<tr><td>${esc(c.name)}</td><td>${esc(c.role)} ${esc(c.gender)}</td><td>${esc(c.look)}</td></tr>`).join('')}</table>`;
    } else if (S.tab === 'scenes') {
      tbl = `<table><tr><th>场景 ID / 段落</th><th>镜头数</th><th>时间 / 天气 / 光源</th><th>空场景环境描述（AI 据此画场景）</th></tr>${(a.scenes || []).map(c =>
        `<tr><td>${esc(c.scene_name)}<br><small>${esc(c.scene_id || '')} · ${esc(c.section_type || '')}</small></td><td>${(c.shot_appearances || []).length}</td>
        <td>${esc(c.time_of_day || '')} / ${esc(c.weather || '')} / ${esc(c.lighting_style || '')}</td><td>${esc(c.environment_prompt_en)}</td></tr>`).join('')}</table>`;
    } else {
      tbl = `<table><tr><th>道具</th><th>出现分镜</th></tr>${(a.props || []).map(c =>
        `<tr><td>${esc(c.name || c.prop_name)}</td><td>${esc((c.shot_appearances || c.appears_in_shots || []).join(', '))}</td></tr>`).join('')}</table>`;
    }
    lookup = `${chips}
      <details class="lookup"><summary>对照表</summary>
      <div class="tabs">${tabs.map(([k, t]) => `<button class="${S.tab === k ? 'on' : ''}" data-act="tab" data-tab="${k}">${t}</button>`).join('')}</div>
      <div class="table-wrap">${tbl}</div></details>`;
  }
  const body = shots.length ? filmReel(shots) : `<div class="empty-board">
      <h2>镜头表</h2>
      <p>左边分栏写入剧情、拍摄、场景和道具。客户有分镜就贴在「分镜」里，按客户的分镜来。</p>
      <p>分析之后，镜头排在这里。先生成素材，再生成首帧，再渲染视频。每一步都可以只重做一处。首帧用你选中的角色、场景和道具，视频只动这张首帧。</p>
    </div>`;
  return `<section class="board">
    <div class="board-top">
      <div>
        <h2>镜头</h2>
        <p class="mini">镜头表只在这一页。人物、场地、道具在「素材」里，首帧和视频各自一页。</p>
      </div>
    </div>
    ${body}
    ${lookup}
  </section>`;
}
/* step 1 — script */
function renderStep1() {
  const s = S.settings;
  let result = renderAnalysisProgress();
  if (S.view.stale_analysis) {
    result = `<div class="batch-error stale-analysis">${esc(S.view.stale_analysis_message || '旧剧本分析已隐藏，请继续当前剧本的分析。')}</div>` + result;
  }
  const panes = [
    ['plot', '剧情', 'script', '每镜发生什么、谁在说话。'],
    ['camera', '拍摄', 'script_camera', '镜号、时长、景别、机位。分屏、画中画、手机竖屏写在机位上。'],
    ['scene', '场景', 'script_scene', '只有地点、时间和光线。'],
    ['props', '道具', 'script_props', '这一场用到的物件。'],
    ['board', '分镜', 'script_board', '客户写好的分镜贴在这里。以「镜 1」或「第 1 段」开头的是一个镜头，镜号照写。里面的规则，分析时照做。空着就由系统写分镜。'],
  ];
  const tab = S.scriptTab || 'plot';
  const current = panes.find(p => p[0] === tab) || panes[0];
  return card(1, '剧本', `
    <div class="script-tabs">${panes.map(p => `<button type="button" data-act="script-tab" data-script-tab="${p[0]}" class="${p[0] === current[0] ? 'on' : ''}">${p[1]}</button>`).join('')}</div>
    <p class="help">${current[3]}</p>
    ${panes.map(p => `<textarea data-set="${p[2]}" data-script-pane="${p[0]}" placeholder="写${p[1]}…" ${p[0] === current[0] ? '' : 'hidden'}>${esc(s[p[2]] || '')}</textarea>`).join('')}
    <div class="row">
      <div class="field"><label>画风</label><select data-set="style">${(S.opts.styles || []).map(x => opt(x, x, s.style)).join('')}</select></div>
      <div class="field"><label>影片总时长（秒）</label><input type="number" min="30" max="3600" data-set="duration" data-type="int" value="${esc(s.duration)}"></div>
      <div class="field"><label>每个分镜（秒）</label><input type="number" min="5" max="60" data-set="seconds_per_shot" data-type="int" value="${esc(s.seconds_per_shot)}"></div>
      ${runBtn(1)}
    </div>
    <div class="note">剧情、拍摄、场景、道具分开认。镜号和时长只写在一栏里。写成「镜 44」或「第 44 段」的，镜号照那一行，这一行上的秒数就是这一镜的时长。P-01、动作、画面这种镜头卡也按卡片来。人物表、场次表、经营规则和片头说明只作背景。没有写好的镜头时，才用总时长和每镜秒数来切。改某一镜的正文后再分析，只重做这一镜。没改的镜头、角色和道具都留着。</div>
    ${result}
    `);
}

function castNote(name) {
  if (S.castNotes[name]) return S.castNotes[name];
  const coded = Object.keys(S.castNotes).find(key => key.replace(/^(?:编号\s*)?R\d+\s*/, '') === name);
  return coded ? S.castNotes[coded] : '';
}

function assetCatalog() {
  try {
    const data = JSON.parse(S.settings.asset_catalog || '{}');
    return data && typeof data === 'object' ? data : {};
  } catch (e) {
    return {};
  }
}
function splitNames(text) {
  return String(text || '').split(/[,，、]+/).map(item => item.trim()).filter(Boolean);
}
function addNamedAsset(kind, name, look) {
  name = String(name || '').trim();
  if (!name) return false;
  look = String(look || '').trim();
  const data = assetCatalog();
  const added = (data[kind + '_added'] || []).filter(row => row.name !== name);
  added.push({ name, look });
  data[kind + '_added'] = added;
  data[kind + '_removed'] = (data[kind + '_removed'] || []).filter(item => item !== name);
  S.settings.asset_catalog = JSON.stringify(data);
  if (look && kind === 'cast') S.castNotes[name] = look;
  if (look && kind === 'scene') S.sceneNotes[name] = look;
  if (look && kind === 'prop') S.propNotes[name] = look;
  return true;
}
function tickShotAsset(kind, shotId, name) {
  if (kind === 'cast') {
    const shot = listedShots().find(x => x.id === shotId);
    const cur = namesFor(S.shotCast, shotId, shot ? shot.chars : []);
    if (!cur.includes(name)) S.shotCast[shotId] = [...cur, name];
  } else if (kind === 'prop') {
    const shot = listedShots().find(x => x.id === shotId);
    const cur = namesFor(S.shotProps, shotId, shot ? shot.props : []);
    if (!cur.includes(name)) S.shotProps[shotId] = [...cur, name];
  } else if (kind === 'scene') {
    const prev = S.shotPlace[shotId] || {};
    S.shotPlace[shotId] = { name, view: prev.view || 1 };
  }
}
function applyCatalog(kind, items) {
  const data = assetCatalog();
  const removed = new Set(data[kind + '_removed'] || []);
  const seen = new Set();
  const kept = [];
  items.forEach(item => {
    const name = String(item.name || '').trim();
    if (!name || removed.has(name) || seen.has(name)) return;
    seen.add(name);
    kept.push(item);
  });
  (data[kind + '_added'] || []).forEach(row => {
    const name = String(row.name || '').trim();
    if (!name || removed.has(name) || seen.has(name)) return;
    seen.add(name);
    kept.push({ name, look: row.look || '', added: true });
  });
  return kept;
}
function assetAddForm(kind, namePlaceholder, lookPlaceholder, label) {
  return `<div class="row" data-asset-form="${kind}">
    <input type="text" data-asset-name placeholder="${esc(namePlaceholder)}">
    <input type="text" data-asset-look placeholder="${esc(lookPlaceholder)}">
    <button class="small" data-act="asset-add" data-kind="${kind}" ${S.run ? 'disabled' : ''}>${label}</button>
  </div>`;
}

/* step 2 ─ assets. People, places, and props are each their own desk. */
function renderStep2() {
  const s = S.settings, v = S.view, a = v.analysis || {}, as = v.assets || {};
  const people = applyCatalog('cast', (a.cast || []).map(c => ({ name: c.name, look: c.look || '', gender: c.gender })));
  const places = applyCatalog('scene', (a.scenes || []).map(sc => ({ name: sc.scene_name, look: sc.environment_prompt_en || '' })));
  const things = applyCatalog('prop', (a.props || []).map(p => ({ name: p.name || p.prop_name, look: p.description_en || p.ai_prompt || '' })));
  const propImg = {};
  (as.props_images || []).forEach(p => { if (p.name) propImg[p.name] = p.url; });
  const cast = people.map((c, j) => {
    const imgs = (v.cast_images || []).filter(x => x.name === c.name);
    const cur = S.sel.cast[j + 1] || (imgs.find(x => x.chosen) || {}).variant || 1;
    const shown = castNote(c.name) || c.look || '';
    return `<div class="group"><h3>人物：${esc(c.name)} ${genderSelect(c.name, c.gender)}
      <button class="small" data-act="asset-del" data-kind="cast" data-name="${esc(c.name)}" ${S.run ? 'disabled' : ''}>删除</button></h3>
      <label class="cast-note">外貌，改完只生成这一个<textarea data-cast-note="${esc(c.name)}" rows="2" placeholder="例如：成年女人，黑发扎在脑后，浅米色开衫">${esc(shown)}</textarea></label>
      <button class="small" data-act="redo-cast" data-char="${j + 1}" ${S.run ? 'disabled' : ''}>只生成这一个</button>
      <div class="gallery">${imgs.map(x => `<label class="pick ${cur === x.variant ? 'on' : ''}"><input type="radio" name="cast${j}" data-sel="cast" data-id="${j + 1}" data-val="${x.variant}" ${cur === x.variant ? 'checked' : ''}>
        <img src="${esc(x.url)}" loading="lazy"><div class="cap">${x.source === 'upload' ? '你的原图' : '版本 ' + x.variant}</div></label>`).join('')}</div></div>`;
  }).join('');
  const scenes = places.map((sc, i) => {
    const cur = S.sel.scene[i + 1] || 1;
    return `<div class="group"><h3>场地 ${i + 1}：${esc(sc.name)}
      <button class="small" data-act="asset-del" data-kind="scene" data-name="${esc(sc.name)}" ${S.run ? 'disabled' : ''}>删除</button></h3>
      <label class="cast-note">样子，改完只生成这一处<textarea data-scene-note="${esc(sc.name)}" rows="2" placeholder="例如：夜间湿漉漉的马路，路边只有一个橙色外卖箱">${esc(S.sceneNotes[sc.name] || sc.look || '')}</textarea></label>
      <button class="small" data-act="redo-scene" data-scene="${esc(sc.name)}" ${S.run ? 'disabled' : ''}>只生成这一处</button>
      <div class="gallery scenes">${VIEWS.map(([key, name], vi) => {
        const url = ((as.scene_images || {})[key] || [])[i];
        return url ? `<label class="pick ${cur === vi + 1 ? 'on' : ''}"><input type="radio" name="scene${i}" data-sel="scene" data-id="${i + 1}" data-val="${vi + 1}" ${cur === vi + 1 ? 'checked' : ''}>
          <img src="${esc(url)}" loading="lazy"><div class="cap">${name}</div></label>` : '';
      }).join('')}</div></div>`;
  }).join('');
  const props = things.map(p => {
    const ref = ((v.refs || {}).prop || {})[p.name] || '';
    const url = propImg[p.name] || '';
    return `<div class="group prop-pick" data-prop-name="${esc(p.name)}"><h3>道具：${esc(p.name)}
      <button class="small" data-act="asset-del" data-kind="prop" data-name="${esc(p.name)}" ${S.run ? 'disabled' : ''}>删除</button></h3>
      ${url ? `<img src="${esc(url)}" loading="lazy" style="max-height:130px">` : ''}
      <div class="refrow prop-ref"><div class="thumb">${ref ? `<img src="${esc(ref)}" alt="">` : '<span>无</span>'}</div>
        <label class="upl">📎 ${ref ? '更换参考图' : '上传参考图'}<input type="file" accept="image/*" data-ref-kind="prop" data-ref-name="${esc(p.name)}"></label></div>
      <label class="cast-note">样子，改完只生成这一件<textarea data-prop-note="${esc(p.name)}" rows="2" placeholder="例如：深褐色圆形佛珠，108颗，串成一圈">${esc(S.propNotes[p.name] || p.look || '')}</textarea></label>
      <button class="small" data-act="redo-prop" data-prop="${esc(p.name)}" ${S.run ? 'disabled' : ''}>只生成这一件</button>
    </div>`;
  }).join('');
  return card(2, '素材：人物、场地、道具', `
    <div class="row panel-bar">
      <div class="field"><label>每个人物画几个版本</label><input type="number" min="1" max="4" data-set="cast_candidates" data-type="int" value="${esc(s.cast_candidates)}"></div>
      ${runBtn(2)}
    </div>
    <p class="help">人物、场地、道具并排。添加、删除、只生成一个，都不会把另外两样重画。选中的图画进首帧，视频再从那张首帧开口。</p>
    ${renderRefs()}
    <div class="desks">
      <section class="desk">
        <h3>人物 <span class="count">${people.length}</span></h3>
        ${assetAddForm('cast', '人物名字', '外貌，一句话', '添加人物')}
        ${cast || '<p class="mini">还没有人物。分析剧本后会出现，也可以在上面添加。</p>'}
      </section>
      <section class="desk">
        <h3>场地 <span class="count">${places.length}</span></h3>
        ${assetAddForm('scene', '场地名字', '什么样的地方，一句话', '添加场地')}
        ${scenes || '<p class="mini">还没有场地。分析剧本后会出现，也可以在上面添加。</p>'}
      </section>
      <section class="desk">
        <h3>道具 <span class="count">${things.length}</span></h3>
        ${assetAddForm('prop', '道具名字', '什么样的物件，一句话', '添加道具')}
        ${props || '<p class="mini">还没有道具。分析剧本后会出现，也可以在上面添加。</p>'}
      </section>
    </div>`);
}

/* optional reference pictures (uploaded by the user) */
function refRow(kind, name, sub, genderFallback, sceneIndex) {
  const url = ((S.view.refs || {})[kind] || {})[name];
  const gender = kind === 'cast' ? genderSelect(name, genderFallback) : '';
  const plate = kind === 'scene' ? ((((S.view.assets || {}).scene_images || {}).est || [])[sceneIndex] || '') : '';
  const draw = kind === 'scene'
    ? `<button class="small" data-act="redo-scene" data-scene="${esc(name)}" ${S.run ? 'disabled' : ''}>${plate ? '重画这个场景' : '画这个场景'}</button>`
    : '';
  return `<div class="refrow"><div class="thumb">${url ? `<img src="${esc(url)}" alt="">` : '<span>无</span>'}</div>
    <div class="who"><b>${esc(name)}</b><br><small>${esc(sub || '')}</small></div>
    ${gender}
    ${draw}
    <label class="upl">📎 ${url ? '更换' : '上传'}参考图<input type="file" accept="image/*" data-ref-kind="${kind}" data-ref-name="${esc(name)}"></label>
    ${url ? `<button class="small ghost" data-act="ref-del" data-kind="${kind}" data-name="${esc(name)}">移除</button>` : ''}</div>`;
}
function renderRefs() {
  const a = S.view.analysis;
  if (!a) {
    return `<details class="refs"><summary>📎 我有参考图（可选）</summary>
      <p class="help">想让 AI 照着你自己的图来画角色、场景或道具，可以在这里上传参考图；<b>不上传也完全没问题</b>，AI 会根据剧本里的文字描述来画。<br>
      请先完成上面第 ① 步「分析剧本」，分析完成后这里会列出每个角色、场景和道具，你就可以逐个上传。</p></details>`;
  }
  const cast = (a.cast || []).map(c => refRow('cast', c.name, c.look, c.gender)).join('');
  const scenes = (a.scenes || []).map((c, i) => refRow('scene', c.scene_name, c.scene_name_en, '', i)).join('');
  const nProps = Object.keys((S.view.refs || {}).prop || {}).length;
  const props = (a.props || []).map(c => refRow('prop', c.name, '')).join('');
  const n = Object.values(S.view.refs || {}).reduce((t, o) => t + Object.keys(o).length, 0);
  return `<details class="refs"><summary>📎 我有参考图（可选）${n ? `<span class="chip" style="margin-left:8px">已上传 ${n} 张</span>` : ''}</summary>
    <p class="help">有现成的图就上传，AI 会<b>以你的图为准</b>来画，后面的首帧也会按它保持一致；没有就留空，AI 会根据文字描述来画。
    每个场景右边的「画这个场景」只画这一处的三张图，角色和道具保持不动。已经画过的场景，同一颗按钮会重画这一处。
    每个角色先选女或男，再点「重画这个角色」，画面会按这个性别画。角色请用正面、清晰、背景干净的图；场景请用没有人的空镜头；道具请用单个物品的图。</p>
    ${cast ? `<h4>角色</h4>${cast}` : ''}${scenes ? `<h4>场景</h4>${scenes}` : ''}
    ${props ? `<details class="props" ${nProps ? 'open' : ''}><summary>道具（${(a.props || []).length} 件，需要时展开）</summary>${props}</details>` : ''}</details>`;
}
async function uploadRef(kind, name, file) {
  if (!file) return;
  const q = `project=${encodeURIComponent(S.project)}&kind=${kind}&name=${encodeURIComponent(name)}`;
  let r;
  try {
    r = await fetch('/afe/api/upload?' + q, {
      method: 'POST', headers: { 'Content-Type': file.type || 'application/octet-stream' }, body: file
    });
  } catch (e) {
    const detail = e && e.message ? `：${e.message}` : '';
    return showError('上传参考图失败', `网络请求失败${detail}。原有选择已保留，请检查服务连接后重试。`);
  }
  let d = {};
  try { d = await r.json(); } catch (e) { d = {}; }
  if (!r.ok || d.error) {
    return showError(d.error || `上传参考图失败（${r.status}）`, '原有选择已保留。请检查图片格式或服务连接后重试。');
  }
  const loaded = await loadProject(S.project, true);
  if (!loaded) return;
  showOk(`已上传「${name}」的参考图` + (done(2) ? '。点右边的「现在更新」让它生效。' : '。点「② 生成素材」时会按它来画。'));
}

function listedShots() {
  const all = ((S.view.analysis && S.view.analysis.shots) || []);
  const limit = S.settings.test_mode ? Math.max(1, Number(S.settings.test_shots) || 1) : all.length;
  const keep = new Set([...Object.keys(S.view.keyframes || {}), ...Object.keys(S.view.clips || {})]);
  return all.filter((shot, i) => i < limit || keep.has(shot.id));
}
function rosterPeople() {
  const a = (S.view.analysis || {});
  return applyCatalog('cast', (a.cast || []).map(c => ({ name: c.name, look: c.look || '' })));
}
function rosterPlaces() {
  const a = (S.view.analysis || {});
  return applyCatalog('scene', (a.scenes || []).map(sc => ({ name: sc.scene_name, look: sc.environment_prompt_en || '' })));
}
function rosterProps() {
  const a = (S.view.analysis || {});
  return applyCatalog('prop', (a.props || []).map(p => ({ name: p.name || p.prop_name, look: p.description_en || p.ai_prompt || '' })));
}
function namesFor(map, id, fallback) {
  return Object.prototype.hasOwnProperty.call(map, id) ? map[id] : (fallback || []);
}
function placeFor(shot) {
  const picked = S.shotPlace[shot.id];
  if (picked && picked.name) return picked;
  const places = rosterPlaces();
  const index = Math.max(0, places.findIndex(p => p.name === shot.scene));
  return { name: shot.scene || (places[0] && places[0].name) || '', view: shot.view || S.sel.scene[index + 1] || 1 };
}
function personThumb(name) {
  const imgs = (S.view.cast_images || []).filter(x => x.name === name);
  const hit = imgs.find(x => x.chosen) || imgs[0];
  return hit ? hit.url : '';
}
function placeThumb(name, view) {
  const places = rosterPlaces();
  const index = places.findIndex(p => p.name === name);
  if (index < 0) return '';
  const key = (VIEWS[(view || 1) - 1] || VIEWS[0])[0];
  return (((S.view.assets || {}).scene_images || {})[key] || [])[index] || '';
}
function propThumb(name) {
  const hit = ((S.view.assets || {}).props_images || []).find(p => p.name === name);
  return hit ? hit.url : '';
}
function shotAssetsChanged(shot) {
  const used = (S.view.kf_used || {})[shot.id];
  const people = namesFor(S.shotCast, shot.id, shot.chars);
  const props = namesFor(S.shotProps, shot.id, shot.props);
  const place = placeFor(shot);
  if (!used) return !!(S.view.keyframes || {})[shot.id] && !!(S.shotCast[shot.id] || S.shotProps[shot.id] || S.shotPlace[shot.id]);
  const same = (a, b) => JSON.stringify(a || []) === JSON.stringify(b || []);
  return !same(used.cast, people) || !same(used.props, props)
    || String(used.place || '') !== String(place.name || '')
    || (Number(place.view) && Number(used.view) && Number(used.view) !== Number(place.view));
}
function pickChip(kind, shotId, name, on, url) {
  return `<label class="chip-pick ${on ? 'on' : ''}"><input type="checkbox" data-shot-${kind}="${esc(shotId)}" data-name="${esc(name)}" ${on ? 'checked' : ''}>${url ? `<img src="${esc(url)}" alt="">` : ''}<span>${esc(name)}</span></label>`;
}
function shotAddRow(kind, shotId, namePlaceholder, lookPlaceholder) {
  return `<div class="add-inline" data-asset-form="${kind}" data-shot="${esc(shotId)}">
      <input type="text" data-asset-name placeholder="${esc(namePlaceholder)}">
      <input type="text" data-asset-look placeholder="${esc(lookPlaceholder)}">
      <button class="small" data-act="shot-asset-add" data-kind="${kind}" data-shot="${esc(shotId)}" ${S.run ? 'disabled' : ''}>添加</button>
    </div>`;
}
function chipsFor(kind, shotId, selected, roster, thumbOf) {
  const have = new Set(roster.map(item => item.name));
  const extra = selected.filter(name => name && !have.has(name)).map(name => ({ name }));
  return roster.concat(extra).map(item => pickChip(kind, shotId, item.name, selected.includes(item.name), thumbOf(item.name))).join('');
}
function missingShotPeople(shot) {
  const refs = ((S.view.refs || {}).cast || {});
  return namesFor(S.shotCast, shot.id, shot.chars).filter(name => !personThumb(name) && !refs[name]);
}
function missingShotProps(shot) {
  const refs = ((S.view.refs || {}).prop || {});
  return namesFor(S.shotProps, shot.id, shot.props).filter(name => !propThumb(name) && !refs[name]);
}
async function drawMissingAssets(shot) {
  const people = missingShotPeople(shot);
  const props = missingShotProps(shot);
  if (people.length) {
    const roster = rosterPeople();
    people.forEach(name => {
      const index = roster.findIndex(item => item.name === name) + 1;
      if (index) S.redo.cast[index] = (S.redo.cast[index] || 0) + 1;
    });
    saveSettingsSoon();
    await runStage(2, 'cast');
    if (!S.dock || S.dock.kind === 'err') return false;
  }
  if (props.length) {
    props.forEach(name => { S.redo.prop[name] = (S.redo.prop[name] || 0) + 1; });
    saveSettingsSoon();
    await runStage(2, 'prop');
    if (!S.dock || S.dock.kind === 'err') return false;
  }
  return true;
}
function assetPicker(shot) {
  const people = namesFor(S.shotCast, shot.id, shot.chars);
  const props = namesFor(S.shotProps, shot.id, shot.props);
  const place = placeFor(shot);
  const personChips = chipsFor('cast', shot.id, people, rosterPeople(), personThumb);
  const propChips = chipsFor('prop', shot.id, props, rosterProps(), propThumb);
  const placeOpts = rosterPlaces().map(p => opt(p.name, p.name, place.name)).join('');
  const viewOpts = VIEWS.map(([, label], i) => opt(i + 1, label, place.view || 1)).join('');
  const stale = shotAssetsChanged(shot);
  const thumb = placeThumb(place.name, place.view);
  const missing = missingShotPeople(shot).length + missingShotProps(shot).length;
  return `<div class="asset-pick">
      <div class="lab">这一镜的人物</div>
      <div class="picks">${personChips}</div>
      ${shotAddRow('cast', shot.id, '添加人物，可多个', '外貌，可空')}
      <div class="lab">这一镜的道具</div>
      <div class="picks">${propChips}</div>
      ${shotAddRow('prop', shot.id, '添加道具，可多个', '样子，可空')}
      <div class="lab">这一镜的背景</div>
      <div class="place-row">${thumb ? `<img src="${esc(thumb)}" alt="">` : ''}
        <select data-shot-place="${esc(shot.id)}">${placeOpts}</select>
        <select data-shot-view="${esc(shot.id)}">${viewOpts}</select>
      </div>
      ${shotAddRow('scene', shot.id, '添加场地', '什么样的地方，可空')}
      ${missing ? '<p class="warn-mini">新加的人物或道具还没有图。点重做时会先画这些图，再画这一镜。</p>' : ''}
      ${stale ? '<p class="warn-mini">人物、道具或背景换过了。请先重画这一镜的首帧，视频才会用上这些图。</p>' : ''}
    </div>`;
}

/* step 3 ─ keyframes */
function renderStep3() {
  const s = S.settings, v = S.view;
  const shots = listedShots();
  let result = '';
  if (shots.length) {
    result = `<h3 style="margin:18px 0 0">首帧（${shots.length} 个）</h3>
      <div class="note">每一镜自己选人物、道具和背景，也可以直接添加。改完只重画这一张，其他分镜不动。</div>
      <div class="shots">${shots.map(x => {
        const vars = (v.kf_images || []).filter(m => m.shot === x.id);
        const cur = S.sel.kf[x.id] || (vars.find(m => m.chosen) || {}).variant || 1;
        const frame = v.keyframes[x.id];
        return `<div class="shot">${frame ? `<img src="${esc(frame)}" loading="lazy">` : '<div class="ph">还没有首帧</div>'}
          <div class="id">${esc(x.id)} <span class="meta">${esc(placeFor(x).name || x.scene || '')}</span></div>
          <div class="desc">${esc(x.desc)}</div>
          ${assetPicker(x)}
          <label class="kf-note-label">修改意见<textarea class="kf-note" data-kf-note="${esc(x.id)}" rows="2" placeholder="例如：茶杯换成白瓷杯，人物看向镜头">${esc(S.notes[x.id] || '')}</textarea></label>
          ${vars.length > 1 ? `<div class="vars">${vars.map(m => `<label class="pick ${cur === m.variant ? 'on' : ''}"><input type="radio" name="kf${x.id}" data-sel="kf" data-id="${esc(x.id)}" data-val="${m.variant}" ${cur === m.variant ? 'checked' : ''}><img src="${esc(m.url)}" loading="lazy"><div class="cap">v${m.variant}</div></label>`).join('')}</div>` : ''}
          <div class="tools"><button class="small" data-act="redo-kf" data-shot="${esc(x.id)}" ${S.run ? 'disabled' : ''}>${frame ? '重画这一镜' : '生成这一镜'}</button></div></div>`;
      }).join('')}</div>`;
  }
  return card(3, '首帧：每个分镜的第一帧', `
    <p class="help">每一镜用你勾选的人物、道具和背景来画第一帧。后面的视频只动这张图。</p>
    <div class="row">
      <div class="field"><label>每个分镜画几个版本</label><select data-set="kf_variants" data-type="int">${[1, 2, 3].map(n => opt(n, n + ' 个', s.kf_variants)).join('')}</select></div>
      ${runBtn(3)}
    </div>${result}`);
}

/* step 4 ─ video */
function renderStep4() {
  const s = S.settings, v = S.view;
  const shots = listedShots();
  let result = '';
  if (shots.length) {
    result = `<h3 style="margin:18px 0 0">分镜视频（${shots.length} 个）</h3>
      <div class="note">每一镜自己选人物、道具和背景，也可以直接添加。新加的还没有图时，点「按这些资产重做」会先画这些图，再画这一镜。其他镜头不动。</div>
      <div class="shots">${shots.map(x => {
        const clip = v.clips[x.id];
        const frame = v.keyframes[x.id];
        const stale = shotAssetsChanged(x);
        return `<div class="shot">${clip ? `<video src="${esc(clip)}" controls preload="metadata"></video>` : (frame ? `<img src="${esc(frame)}" loading="lazy">` : '<div class="ph">还没有视频</div>')}
        <div class="id">${esc(x.id)} <span class="meta">${esc(placeFor(x).name || x.scene || '')}</span></div>
        ${assetPicker(x)}
        <div class="tools">
          <label>时长 <input type="number" min="3" max="120" placeholder="${esc(x.duration || 5)}" style="width:70px" data-long="${esc(x.id)}" value="${esc(S.long[x.id] || '')}"> 秒</label>
          <button class="small" data-act="redo-video" data-shot="${esc(x.id)}" ${S.run ? 'disabled' : ''}>${stale || !clip ? '按这些资产重做' : '重做这一镜'}</button>
          <label><input type="checkbox" data-skip="${esc(x.id)}" ${S.skip.has(x.id) ? 'checked' : ''}> 成片不用</label>
        </div></div>`;
      }).join('')}</div>`;
  }
  return card(4, '视频：H3 导演台', `
    <p class="help">每一镜从自己的首帧开口。人物、道具和背景是这一镜勾选的那些图，改完先重画这一镜首帧，再出这一镜视频。同一机位从上一镜最后一帧接着画。画布是竖屏 768×1344。</p>
    <div class="row">
      <label class="switch"><input type="checkbox" data-set="fast" data-type="bool" ${s.fast ? 'checked' : ''}> 快速模式（8 步，先看动作）</label>
      ${runBtn(4)}
    </div>${result}`);
}

/* step 5 ─ movie */
function renderStep5() {
  const s = S.settings, m = S.view.movie;
  const result = m ? `<h3 style="margin:18px 0 8px">成片</h3><div class="movie"><video src="${esc(m.url)}" controls preload="metadata"></video></div>
    <div class="row"><a href="${esc(m.url)}" download="${esc(m.file)}"><button>⬇ 下载成片</button></a>
    <span class="help" style="margin:0">文件位置：ComfyUI/output/afe_projects/${esc(S.project)}/${esc(m.file)}</span></div>` : '';
  return card(5, '成片：合成完整影片', `
    <p class="help">把已经做好的分镜视频按顺序接起来。某一镜还没出视频，就先留着，不必为了成片重做整条。</p>
    <div class="row">
      <div class="field"><label>文件名</label><input type="text" data-set="output_name" value="${esc(s.output_name)}"></div>
      ${runBtn(5)}
    </div>${result}`);
}

/* ── events ─────────────────────────────────────────────────────────────── */
document.addEventListener('click', async ev => {
  const el = ev.target.closest('[data-act]');
  if (!el) return;
  const act = el.dataset.act;
  if (act === 'run') return runStage(Number(el.dataset.stage));
  if (act === 'continue-analysis') return runStage(1);
  if (act === 'retry-batch') {
    const r = await api('/afe/api/analysis/retry', { project: S.project, batch_index: Number(el.dataset.batch) });
    if (r.error) return showError('批次重试失败', r.error);
    await loadProject(S.project, true); return runStage(1);
  }
  if (act === 'cancel-analysis') return cancelRun();
  if (act === 'cancel') return cancelRun();
  if (act === 'close-dock') { S.dock = null; return renderDock(); }
  if (act === 'goto' || act === 'toggle') {
    const n = Number(el.dataset.step);
    if (act === 'toggle' && n > 1 && S.open[n]) {
      S.open[n] = false;
    } else {
      focusStep(n);
    }
    render();
    const scroller = document.querySelector('#steps');
    if (scroller) scroller.scrollTop = 0;
    return;
  }
  if (act === 'beat') {
    S.beat = S.beat === el.dataset.shot ? '' : el.dataset.shot;
    return render();
  }
  if (act === 'tab') { S.tab = el.dataset.tab; return render(); }
  if (act === 'script-tab') { S.scriptTab = el.dataset.scriptTab; return render(); }
  if (act === 'ref-del') {
    const kind = el.dataset.kind, name = el.dataset.name;
    const r = await api('/afe/api/ref/delete', { project: S.project, kind, name });
    if (r.error) {
      return showError(`移除「${name}」的参考图失败`, `${r.error}。原有选择已保留，请检查服务连接后重试。`);
    }
    const loaded = await loadProject(S.project, true);
    if (!loaded) return;
    return showOk(`已移除「${name}」的参考图。点「现在更新」让它生效。`);
  }
  if (act === 'asset-add' || act === 'shot-asset-add') {
    const kind = el.dataset.kind;
    const box = el.closest('[data-asset-form]');
    const look = (box?.querySelector('[data-asset-look]')?.value || '').trim();
    const names = splitNames(box?.querySelector('[data-asset-name]')?.value);
    if (!names.length) return;
    names.forEach(name => {
      addNamedAsset(kind, name, look);
      if (act === 'shot-asset-add' && el.dataset.shot) tickShotAsset(kind, el.dataset.shot, name);
    });
    saveSettingsSoon();
    return render();
  }
  if (act === 'asset-del') {
    const kind = el.dataset.kind;
    const name = el.dataset.name;
    const data = assetCatalog();
    data[kind + '_added'] = (data[kind + '_added'] || []).filter(row => row.name !== name);
    const removed = new Set(data[kind + '_removed'] || []);
    removed.add(name);
    data[kind + '_removed'] = [...removed];
    S.settings.asset_catalog = JSON.stringify(data);
    saveSettingsSoon();
    return render();
  }
  if (act === 'redo-cast') {
    const box = el.closest('.group')?.querySelector('[data-cast-note]');
    if (box) {
      const name = box.dataset.castNote;
      const v = box.value.trim();
      if (v) S.castNotes[name] = v; else delete S.castNotes[name];
    }
    const k = el.dataset.char; S.redo.cast[k] = (S.redo.cast[k] || 0) + 1; saveSettingsSoon(); return runStage(2, 'cast');
  }
  if (act === 'redo-scene') {
    const box = el.closest('.group')?.querySelector('[data-scene-note]');
    if (box) {
      const name = box.dataset.sceneNote;
      const v = box.value.trim();
      if (v) S.sceneNotes[name] = v; else delete S.sceneNotes[name];
    }
    const k = el.dataset.scene; S.redo.scene[k] = (S.redo.scene[k] || 0) + 1;
    S.settings.scene_focus = k;
    saveSettingsSoon(); return runStage(2, 'scene');
  }
  if (act === 'redo-prop') {
    const box = el.closest('.prop-pick')?.querySelector('[data-prop-note]');
    if (box) {
      const name = box.dataset.propNote;
      const v = box.value.trim();
      if (v) S.propNotes[name] = v; else delete S.propNotes[name];
    }
    const k = el.dataset.prop;
    S.redo.prop[k] = (S.redo.prop[k] || 0) + 1;
    saveSettingsSoon(); return runStage(2, 'prop');
  }
  if (act === 'redo-kf') {
    const k = el.dataset.shot;
    const box = el.closest('.shot')?.querySelector('[data-kf-note]');
    if (box) {
      const v = box.value.trim();
      if (v) S.notes[k] = v; else delete S.notes[k];
    }
    const shot = listedShots().find(x => x.id === k);
    if (shot && !(await drawMissingAssets(shot))) return;
    S.redo.kf[k] = (S.redo.kf[k] || 0) + 1; saveSettingsSoon(); return runStage(3, 'kf', k);
  }
  if (act === 'redo-video') {
    const k = el.dataset.shot;
    const shot = listedShots().find(x => x.id === k);
    S.redo.video[k] = (S.redo.video[k] || 0) + 1;
    saveSettingsSoon();
    if (shot && !(await drawMissingAssets(shot))) return;
    if (shot && (shotAssetsChanged(shot) || !(S.view.keyframes || {})[k])) {
      S.redo.kf[k] = (S.redo.kf[k] || 0) + 1;
      saveSettingsSoon();
      await runStage(3, 'kf', k);
      if (!S.dock || S.dock.kind === 'err') return;
    }
    return runStage(4);
  }
});

document.addEventListener('change', ev => {
  const el = ev.target;
  if (el.dataset.set) {
    const t = el.dataset.type;
    let val = el.type === 'checkbox' ? el.checked : el.value;
    if (t === 'int') val = parseInt(val, 10) || 0;
    S.settings[el.dataset.set] = val;
    saveSettingsSoon();
    if (el.dataset.set === 'test_mode') render();
  } else if (el.dataset.refKind) {
    uploadRef(el.dataset.refKind, el.dataset.refName, el.files[0]);
    el.value = '';
  } else if (el.dataset.gender) {
    const name = el.dataset.gender;
    if (el.value === 'female' || el.value === 'male') S.genders[name] = el.value;
    else delete S.genders[name];
    saveSettingsSoon();
    render();
  } else if (el.dataset.sel) {
    const kind = el.dataset.sel;
    S.sel[kind][el.dataset.id] = Number(el.dataset.val);
    saveSettingsSoon(); render();
  } else if (el.dataset.size) {
    const [w, h] = el.value.split('x').map(Number);
    S.settings.video_width = w; S.settings.video_height = h; saveSettingsSoon();
  } else if (el.dataset.long) {
    const secs = parseFloat(el.value);
    if (secs > 0) S.long[el.dataset.long] = secs; else delete S.long[el.dataset.long];
    saveSettingsSoon();
  } else if (el.dataset.skip) {
    if (el.checked) S.skip.add(el.dataset.skip); else S.skip.delete(el.dataset.skip);
    saveSettingsSoon();
  } else if (el.dataset.shotCast) {
    const id = el.dataset.shotCast, name = el.dataset.name;
    const shot = listedShots().find(x => x.id === id);
    const cur = new Set(namesFor(S.shotCast, id, shot ? shot.chars : []));
    if (el.checked) cur.add(name); else cur.delete(name);
    S.shotCast[id] = [...cur];
    saveSettingsSoon(); render();
  } else if (el.dataset.shotProp) {
    const id = el.dataset.shotProp, name = el.dataset.name;
    const shot = listedShots().find(x => x.id === id);
    const cur = new Set(namesFor(S.shotProps, id, shot ? shot.props : []));
    if (el.checked) cur.add(name); else cur.delete(name);
    S.shotProps[id] = [...cur];
    saveSettingsSoon(); render();
  } else if (el.dataset.shotPlace) {
    const id = el.dataset.shotPlace;
    const prev = S.shotPlace[id] || {};
    S.shotPlace[id] = { name: el.value, view: prev.view || 1 };
    saveSettingsSoon(); render();
  } else if (el.dataset.shotView) {
    const id = el.dataset.shotView;
    const shot = listedShots().find(x => x.id === id) || { id, scene: '' };
    const prev = placeFor(shot);
    S.shotPlace[id] = { name: prev.name, view: Number(el.value) };
    saveSettingsSoon(); render();
  }
});
document.addEventListener('input', ev => {
  const el = ev.target;
  if (el.tagName === 'TEXTAREA' && el.dataset.set) { S.settings[el.dataset.set] = el.value; saveSettingsSoon(); }
  if (el.dataset.link) {
    const v = el.value.trim();
    if (v && v !== (el.dataset.auto || '').trim()) S.links[el.dataset.link] = v;
    else delete S.links[el.dataset.link];
    syncToSettings();
    saveSettingsSoon();
  }
  if (el.dataset.kfNote) {
    const v = el.value.trim();
    if (v) S.notes[el.dataset.kfNote] = v; else delete S.notes[el.dataset.kfNote];
    syncToSettings();
    saveSettingsSoon();
  }
  if (el.dataset.castNote) {
    const v = el.value.trim();
    if (v) S.castNotes[el.dataset.castNote] = v; else delete S.castNotes[el.dataset.castNote];
    syncToSettings();
    saveSettingsSoon();
  }
  if (el.dataset.sceneNote) {
    const v = el.value.trim();
    if (v) S.sceneNotes[el.dataset.sceneNote] = v; else delete S.sceneNotes[el.dataset.sceneNote];
    syncToSettings();
    saveSettingsSoon();
  }
  if (el.dataset.propNote) {
    const v = el.value.trim();
    if (v) S.propNotes[el.dataset.propNote] = v; else delete S.propNotes[el.dataset.propNote];
    syncToSettings();
    saveSettingsSoon();
  }
});

document.addEventListener('keydown', ev => {
  if (ev.key !== 'Enter') return;
  if (ev.target.tagName === 'TEXTAREA') return;
  const box = ev.target.closest('[data-asset-form]');
  const btn = box && box.querySelector('[data-act="shot-asset-add"], [data-act="asset-add"]');
  if (!btn || btn.disabled) return;
  ev.preventDefault();
  btn.click();
});

$('#projOpen').addEventListener('click', () => {
  const name = $('#projName').value.trim() || 'afe_project';
  if (S.run) return;
  loadProject(name);
});

/* ── start ──────────────────────────────────────────────────────────────── */
(async function init() {
  S.opts = await api('/afe/api/options');
  $('#ver').textContent = S.opts.version ? `· 版本 ${S.opts.version}` : '';
  await loadProject(S.project);
  connectWs();
})();
