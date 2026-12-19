const get = id => document.getElementById(id);
const form = document.querySelector('form');
const button = form.querySelector('[type=submit]');
const modeInput = get('display-mode');
let canSelectDisplayMode = false;
const modeNames = { unified:'全面展示', standard: '标准展示', complete: '完整展示' };
const uploadMode = () => 'unified';
const taskMode = task => task?.display_mode === 'unified' || task?.display_mode === 'standard' || task?.display_mode === 'complete' ? task.display_mode : null;
const player = get('player');
const drop = get('drop');
const pipeline = get('pipeline');
const results = get('results');
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');
const valid = file => /\.(step|stp)$/i.test(file.name) && file.size > 0 && file.size <= 16 * 1024 * 1024;
let files = [], sending = false, tasks = [], refreshSequence = 0;
let refreshInFlight = null, refreshAgain = false, pollTimer;
let allProjects = [];
let queuePhase = 'loading', queueFailures = 0;
let active = new URLSearchParams(location.search).get('task') || '';
let displayedTask = '', uploadPhase = 'idle', dragDepth = 0;
let reveal;
let viewerBase = location.origin === 'http://127.0.0.1:5340' ? null : '';
let viewerCheck;

function renderDrop() {
  const dragging = dragDepth > 0;
  drop.classList.toggle('drag', dragging);
  drop.classList.toggle('has-files', files.length > 0);
  get('drop-title').textContent = dragging ? '松开以加入待提交列表' :
    files.length ? '已选择 ' + files.length + ' 个文件' : '拖放 STEP 文件';
  get('drop-hint').textContent = dragging ? '支持 STEP 和 STP 文件' :
    files.length ? '拖放或点击可重新选择' : '也可点击选择多个文件';
}

function pending() {
  get('pending').replaceChildren(...files.map(item => {
    const li = document.createElement('li');
    li.dataset.state = item.accepted ? 'accepted' : item.ready && !item.failed ? 'ready' : 'invalid';
    const name = document.createElement('strong');
    name.textContent = item.file.name;
    const text = document.createElement('small');
    text.textContent = item.status + (item.displayMode ? ' · ' + modeNames[item.displayMode] : '');
    li.append(name, text);
    return li;
  }));
  button.disabled = sending || !get('permission').checked || !files.some(item => item.ready);
  if (modeInput) modeInput.disabled = !canSelectDisplayMode || sending || files.some(item => item.ready && item.displayMode);
  button.dataset.phase = uploadPhase;
  const labels = { idle: '开始处理', sending: '正在提交', accepted: '已加入队列',
    partial: '重试未登记文件', rejected: '重试提交' };
  get('submit-label').textContent = labels[uploadPhase];
}

function select(input) {
  if (sending) return;
  files = Array.from(input, file => {
    const ready = valid(file);
    return { file, ready, status: ready ? '等待提交' : '请选择 16 MiB 以内的 STEP 文件' };
  });
  uploadPhase = 'idle';
  get('notice').textContent = '';
  renderDrop();
  pending();
}

function selectTask(id) {
  active = id;
  history.replaceState(null, '', '?task=' + id);
  renderTasks();
}

function outputLink(id, href, visible) {
  const link = get(id);
  link.hidden = !visible;
  if (visible) link.href = href;
}

function renderViewerLink(task, taskPath) {
  const path = taskPath + '/viewer/';
  const ready = task.viewer === 'PASS';
  if (ready && viewerBase === null && !viewerCheck) {
    // The old listener serves this script from disk but keeps using its original viewer build until restarted.
    viewerCheck = fetch(path, { signal: AbortSignal.timeout(2500) })
      .then(async response => response.ok && !(await response.text()).includes('name="industrial-viewer-ui" content="workbench"')
        ? 'http://127.0.0.1:55340' : '')
      .catch(() => '')
      .then(base => {
        viewerBase = base;
        renderTasks();
      });
  }
  outputLink('viewer', (viewerBase ?? '') + path + '?product=' + task.id, ready && viewerBase !== null);
}

function renderMediaOutput(task, taskPath) {
  const hasResults = task.results_view === true;
  const videoPath = taskMode(task) ? task.video_url : taskPath + '/video.mp4';
  const videoReady = task.video === 'PASS' && typeof videoPath === 'string' && videoPath.startsWith(taskPath + '/');
  const showPlayer = !hasResults && videoReady;
  get('review-output').hidden = hasResults;
  const modelReady = task.viewer === 'PASS';
  get('results-entry-detail').textContent = modelReady
    ? (videoReady ? '三维查看与产品影片' : taskMode(task) ? '三维已就绪 · 影片进度可在成果页查看' : '三维可查看 · 影片' + task.video_label)
    : (videoReady ? '查看产品影片' : '查看任务处理状态');
  outputLink('results-view', taskPath + '/viewer/?experience=results', hasResults);
  outputLink('video', videoPath, showPlayer);
  player.hidden = !showPlayer;
  if (showPlayer && player.getAttribute('src') !== videoPath) {
    player.src = videoPath;
  } else if (!showPlayer && player.hasAttribute('src')) {
    player.removeAttribute('src');
    player.load();
  }
}

function renderStage(id, state, label) {
  const stage = get(id + '-stage');
  stage.dataset.state = state;
  if (['RUNNING', 'FAIL', 'BLOCKED'].includes(state)) stage.setAttribute('aria-current', 'step');
  else stage.removeAttribute('aria-current');
  const text = stage.querySelector('.stage-state');
  if (text.textContent !== label) text.textContent = label;
}

function renderStatus(cell, state, label) {
  const status = cell.firstElementChild;
  if (status.dataset.state === state && status.textContent === label) return;
  status.dataset.state = state;
  status.textContent = label;
}

function renderPipeline(task) {
  const stages = task.cad?.stages ?? {};
  const qa = stages.qa?.state;
  const exported = stages.export?.state === 'PASS' || task.viewer === 'PASS';
  const busy = Object.values(stages).find(stage => stage.state === 'RUNNING');
  const failed = Object.values(stages).find(stage => ['FAIL', 'BLOCKED'].includes(stage.state));
  const unavailable = ['FAIL', 'BLOCKED'].includes(task.viewer);
  const [glbState, glbLabel] = exported ? ['PASS', '已生成'] : failed || unavailable
    ? [failed?.state ?? task.viewer, failed ? failed.label + '失败' : '转换未完成']
    : task.viewer === 'RUNNING' ? ['RUNNING', '正在' + (busy?.label ?? '准备转换')] : ['QUEUED', '排队等待'];
  const [qaState, qaLabel] = qa === 'PASS' || task.viewer === 'PASS' ? ['PASS', '已通过']
    : ['FAIL', 'BLOCKED'].includes(qa) ? [qa, '检查未通过']
    : qa === 'RUNNING' ? unavailable ? ['FAIL', '检查中断'] : ['RUNNING', '正在检查 GLB']
    : ['QUEUED', unavailable || failed ? '未运行' : '等待 GLB'];
  const ready = task.viewer === 'PASS';
  const [resultState, resultLabel] = ready ? ['PASS', '三维可查看'] : unavailable ? ['QUEUED', '成果未就绪'] : ['QUEUED', '等待 QA 通过'];
  pipeline.style.setProperty('--track-fill', (ready ? 3 : qaState === 'PASS' ? 2 : exported ? 1 : 0) / 3);
  renderStage('viewer', glbState, glbLabel);
  renderStage('qa', qaState, qaLabel);
  renderStage('result', resultState, resultLabel);
  get('viewer-state').textContent = task.viewer_label;
  get('video-state').textContent = task.video_label;
}

function showTask(task) {
  results.hidden = !task;
  const id = task?.id || '';
  if (displayedTask === id) return;
  displayedTask = id;
  reveal?.cancel();
  if (task && !reduceMotion.matches) {
    reveal = results.animate(
      [{ opacity: .45, transform: 'translateY(7px)' }, { opacity: 1, transform: 'translateY(0)' }],
      { duration: 280, easing: 'cubic-bezier(.2,.7,.25,1)' },
    );
  }
}

function renderTasks() {
  const verified = queuePhase === 'verified';
  const checking = queuePhase !== 'loading' && !verified;
  const runningRows = tasks.filter(t => t.history_bucket === 'active');
  const doneRows = tasks.filter(t => t.history_bucket === 'success');
  renderActive(runningRows, verified);
  renderManager();
  get('total').textContent = tasks.length;
  get('running').textContent = checking && tasks.length ? '—' : runningRows.length;
  get('viewers').textContent = checking && tasks.length ? '—' : tasks.filter(task => task.viewer === 'PASS').length;
  get('videos').textContent = checking && tasks.length ? '—' : tasks.filter(task => task.video === 'PASS').length;
  get('queue-empty').hidden = doneRows.length > 0;
  const rows = get('rows');
  rows.dataset.queueState = queuePhase;
  const existing = new Map(Array.from(rows.children, row => [row.dataset.id, row]));
  let before = rows.firstElementChild;
  for (const task of doneRows) {
    let row = existing.get(task.id);
    if (!row) {
      row = document.createElement('tr');
      row.dataset.id = task.id;
      for (let i = 0; i < 5; i++) row.insertCell();
      const choice = document.createElement('button');
      choice.type = 'button';
      choice.className = 'job';
      choice.textContent = task.display_name;
      choice.addEventListener('click', () => selectTask(task.id));
      const quickResult = document.createElement('a');
      quickResult.className = 'job-result';
      quickResult.textContent = '查看成果';
      quickResult.hidden = true;
      row.cells[0].append(choice, quickResult);
      for (const index of [1, 2]) {
        const status = document.createElement('span');
        status.className = 'status';
        row.cells[index].append(status);
      }
      const submitted = document.createElement('time');
      submitted.dateTime = task.created;
      const date = document.createElement('span');
      date.textContent = task.created.slice(0, 10);
      const time = document.createElement('span');
      time.textContent = task.created.slice(11, 19);
      submitted.append(date, ' ', time);
      row.cells[3].append(submitted);
      row.cells[4].append(actionButton(task.id));
    }
    existing.delete(task.id);
    if (row !== before) rows.insertBefore(row, before);
    before = row.nextElementSibling;
    row.cells[0].firstElementChild.setAttribute('aria-current', String(task.id === active));
    const quickResult = row.cells[0].lastElementChild;
    quickResult.hidden = !(verified && task.results_view === true && task.viewer === 'PASS');
    if (!quickResult.hidden) {
      quickResult.href = '/tasks/' + task.id + '/viewer/?experience=results';
      quickResult.setAttribute('aria-label', '查看成果：' + task.display_name);
    }
    for (const [index, kind] of [[1, 'viewer'], [2, 'video']]) {
      renderStatus(row.cells[index], verified ? task[kind] : 'UNCHECKED',
        verified ? task[kind + '_label'] : queuePhase === 'retrying' ? '待核验' : '核验中');
    }
  }
  for (const row of existing.values()) row.remove();
  const task = allProjects.find(row => row.id === active);
  showTask(verified ? task : null);
  const mode = verified ? taskMode(task) : null;
  const modeBadge = get('job-display-mode');
  if (modeBadge) {
    modeBadge.hidden = !mode;
    modeBadge.textContent = mode ? modeNames[mode] : '';
  }
  if (!task || !verified) {
    get('job-caption').textContent = task ? task.display_name + (queuePhase === 'retrying' ? ' · 暂未核验' : ' · 核验中')
      : active ? '正在读取所选任务' : '从队列选择一条任务';
    for (const id of ['viewer', 'results-view', 'video', 'diagnostic']) outputLink(id, '', false);
    if (player.hasAttribute('src')) {
      player.removeAttribute('src');
      player.load();
    }
    player.hidden = true;
    return;
  }
  const url = '/tasks/' + task.id;
  get('job-caption').textContent = task.display_name;
  renderPipeline(task);
  renderViewerLink(task, url);
  renderMediaOutput(task, url);
  const primary = get('results-view');
  primary.dataset.ready = String(task.viewer === 'PASS' || task.video === 'PASS');
  outputLink('diagnostic', url + '/diagnostic', Boolean(task.diagnostic) && !task.results_view);
  const reason = task.cad?.reason;
  const message = reason && /\p{Script=Han}/u.test(reason) ? reason
    : task.message && /\p{Script=Han}/u.test(task.message) ? task.message
    : task.message ? '处理未完成。' : '';
  get('task-message').hidden = !message;
  get('task-message').textContent = message;
}

// Only verified migration owners and test records are hidden from the home queue.
// Keep task routes and assets for published results and test evidence.
const internalQueueIds = new Set([
  'upload-af6491e97f7ff3e6',
  'upload-9e9e18fb5218f253',
  'upload-b9cbd8b150f1e9a3',
  'upload-bf554c4ff53cbde3',
  'upload-f957e0b427329ac7',
  'upload-763a7ccc15cf5323',
  'upload-65891206ff303c6b',
  'upload-1a55c7616c863144',
  'upload-ea0582f14afee3aa',
  // Staged management checks and the protected retention pilot.
  'upload-bf8304c2ab651df9',
  'upload-b2fd4d09b0718825',
  'upload-72f21605226a9119',
  'upload-723be576dd98c393',
  'upload-5ca8b653a509c6f7',
  'upload-5e571d4489013b67', // Release acceptance evidence; keep its task and film.
]);

function applyQueue(rows, phase) {
  allProjects = rows.filter(row => row && typeof row.id === 'string' && !internalQueueIds.has(row.id) && !row.legacy_hidden && row.history_bucket !== 'deleted');
  tasks = allProjects.filter(row => ['success', 'active'].includes(row.history_bucket));
  if (!allProjects.some(row => row.id === active)) active = tasks[0]?.id || '';
  queuePhase = phase;
  get('queue-empty').textContent = phase === 'verified' ? '暂无完整成功的项目。历史与未完成记录可在生产列表查看。' : '等待服务确认队列状态。';
  get('queue-notice').textContent = phase === 'retrying' ? '队列状态暂时无法核验，正在重试。修改操作已暂停。' : '';
  renderTasks();
}

async function requestQueueSnapshot(generation) {
  try {
    const response = await fetch('/api/tasks/history', {cache:'no-store',signal:AbortSignal.timeout(12000)});
    if (!response.ok) throw Error();
    const {items} = await response.json();
    if (!Array.isArray(items)) throw Error();
    if (generation !== refreshSequence) return;
    queueFailures = 0;
    applyQueue(items, 'verified');
  } catch {
    if (generation !== refreshSequence) return;
    queueFailures++;
    applyQueue(allProjects, 'retrying');
  }
}

function refresh(force = false) {
  if (refreshInFlight) {
    if (force) {
      refreshAgain = true;
      refreshSequence++;
    }
    return refreshInFlight;
  }
  clearTimeout(pollTimer);
  refreshInFlight = (async () => {
    do {
      refreshAgain = false;
      await requestQueueSnapshot(++refreshSequence);
    } while (refreshAgain);
  })().finally(() => {
    refreshInFlight = null;
    if (!document.hidden) {
      pollTimer = window.setTimeout(refresh, queueFailures ? Math.min(12000, 1500 * 2 ** Math.min(queueFailures, 3)) : 1500);
    }
  });
  return refreshInFlight;
}

document.addEventListener('visibilitychange', () => {
  if (document.hidden) clearTimeout(pollTimer);
  else void refresh();
});
window.addEventListener('pageshow', event => {
  if (event.persisted) void refresh();
});

get('step').addEventListener('change', event => select(event.target.files));
get('permission').addEventListener('change', pending);
drop.addEventListener('dragenter', event => {
  event.preventDefault();
  if (sending || !event.dataTransfer.types.includes('Files')) return;
  if (++dragDepth === 1) renderDrop();
});
drop.addEventListener('dragover', event => { event.preventDefault(); });
drop.addEventListener('dragleave', () => {
  if (dragDepth && --dragDepth === 0) renderDrop();
});
drop.addEventListener('drop', event => {
  event.preventDefault();
  dragDepth = 0;
  if (!sending && event.dataTransfer.files.length) select(event.dataTransfer.files);
  else renderDrop();
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (sending || !get('permission').checked) return;
  const ready = files.filter(row => row.ready);
  if (!ready.length) return;
  const displayMode = canSelectDisplayMode ? uploadMode() : null;
  for (const item of ready) {
    if (item.displayMode === undefined) item.displayMode = displayMode;
  }
  sending = true;
  uploadPhase = 'sending';
  pending();
  let accepted = 0;
  try {
    for (const item of ready) {
      try {
        const response = await fetch('/upload', { method: 'POST', body: item.file, headers: {
          'Content-Type': 'application/octet-stream',
          'X-File-Name': encodeURIComponent(item.file.name),
          'X-Local-Processing': 'confirmed',
          ...(item.displayMode ? { 'X-IVA-Display-Mode': item.displayMode } : {}),
        } });
        const reply = await response.json();
        if (!response.ok) throw new Error(reply.message);
        item.ready = false;
        item.accepted = true;
        item.status = '已加入队列';
        active = reply.id;
        renderTasks();
        accepted++;
      } catch (error) {
        item.failed = true;
        item.status = error.message || '上传失败，请重试。';
      }
    }
    if (accepted) history.replaceState(null, '', '?task=' + active);
    uploadPhase = accepted === ready.length ? 'accepted' : accepted ? 'partial' : 'rejected';
    const failures = ready.length - accepted;
    get('notice').textContent = failures ? '已登记 ' + accepted + ' 个文件，' + failures + ' 个可重试。' : '已登记 ' + accepted + ' 个文件。';
  } finally {
    sending = false;
    pending();
  }
  if (accepted) await refresh(true);
  else await refresh();
});

async function enableDisplayModes() {
  if (!modeInput) return;
  try {
    const response = await fetch('/api/upload-display-modes', { cache: 'no-store', signal: AbortSignal.timeout(3500) });
    if (!response.ok) return;
    const { modes } = await response.json();
    if (!Array.isArray(modes) || !modes.includes('unified')) return;
    canSelectDisplayMode = true;
    modeInput.hidden = false;
    get('upload-summary').textContent = '上传 STEP，查看三维模型与产品展示影片。';
    pending();
  } catch { /* Legacy listeners retain their original upload choices and request format. */ }
}

async function refreshResourceNotice() {
  const el = document.getElementById('resource-notice');
  if (!el) return;
  try {
    const r = await fetch('/api/resource-status', {cache:'no-store', signal:AbortSignal.timeout(3500)});
    if (!r.ok) return;
    const s = await r.json();
    el.hidden = s.cad === 'ACCEPT' && s.video === 'ACCEPT';
    const cause = s.disk === 'CRITICAL' || s.disk === 'WARNING' || s.legacy_floor ? '磁盘剩余空间不足' :
      s.memory === 'CRITICAL' || s.memory === 'WARNING' ? '可用内存不足' :
      s.early_warning ? '按近期磁盘写入速度，预计 24 小时内将到达保留空间' : '暂时无法确认可用资源';
    el.textContent = el.hidden ? '' : cause + (s.cad === 'ACCEPT' ? '，新影片暂缓，三维任务仍可提交。' :
      '，暂不接受新的三维或影片任务。已有成果不受影响；空间或内存恢复后可重试。');
  } catch { /* banner is supplementary; server admission remains authoritative */ }
}
// Production-queue classification comes from the server, never from colors or a single CAD/video stage.
const tabs = {all:'全部项目',archive:'失败与历史',removed:'已移除'};
const stateNames = {PASS:'已完成',FAIL:'失败',FAILED:'失败',BLOCKED:'被阻断',PARTIAL:'部分成果',REJECTED:'已拒绝',CANCELLED:'已取消',RUNNING:'运行中',QUEUED:'排队中',RETRYING:'重试中'};
let currentTab = 'all', managerKey = '', runningKey = '', actionSequence = 0, mutationPending = false;
function element(tag, text, cls) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = String(text);
  if (cls) el.className = cls;
  return el;
}
function uiButton(label, fn, cls='qh-button') {
  const b=element('button',label,cls); b.type='button'; b.addEventListener('click',fn); return b;
}
function actionButton(id) {
  const b=uiButton('操作',()=>openActions(id));
  b.setAttribute('aria-label','项目操作：'+id); b.setAttribute('aria-haspopup','dialog'); return b;
}
function displayState(t) { return t.history_state==='DELETING'?'删除尚未完成':t.history_bucket === 'removed' ? '已移除' : stateNames[t.history_state] || t.history_state || '未确认'; }
function projectItem(t, verified) {
  const row=element('article',undefined,'qh-item'), text=element('div'), name=element('strong',t.display_name||t.id), id=element('code',t.id), controls=element('div',undefined,'qh-controls');
  text.append(name,id);
  if (t.history_reason) text.append(element('small',t.history_reason));
  controls.append(element('span',verified ? displayState(t) : '待核验','qh-pill'),actionButton(t.id));
  row.append(text,controls);return row;
}
function renderActive(rows, verified) {
  const k=JSON.stringify([verified,rows.map(t=>[t.id,t.display_name,t.history_state,t.history_reason])]);
  if(k===runningKey) return;runningKey=k;
  get('active-projects').hidden=!rows.length;
  get('active-list').replaceChildren(...rows.map(t=>projectItem(t,verified)));
}
function renderManager() {
  const dialog=get('history-manager');
  if(!dialog.open) return;
  const rows=allProjects.filter(t=>currentTab==='all' ? t.history_bucket!=='removed' : t.history_bucket===currentTab);
  const key=JSON.stringify([currentTab,queuePhase,rows.map(t=>[t.id,t.display_name,t.history_state,t.history_bucket,t.history_reason])]);
  if(key===managerKey) return;managerKey=key;
  for(const b of dialog.querySelectorAll('[data-tab]')) b.setAttribute('aria-pressed',String(b.dataset.tab===currentTab));
  get('history-hint').textContent=queuePhase!=='verified'?'等待服务确认状态，修改操作不可用。':rows.length?rows.length+' 个项目':currentTab==='removed'?'暂无已移除项目。':'此分类下暂无项目。';
  get('history-list').replaceChildren(...rows.map(t=>projectItem(t,queuePhase==='verified')));
}
function initializeHistoryUI(){
  const manager=get('history-manager'), action=get('project-action'), bar=manager.querySelector('.qh-tabs');
  for(const [key,label] of Object.entries(tabs)){const b=uiButton(label,()=>{currentTab=key;renderManager()});b.dataset.tab=key;bar.append(b);}
  for(const d of [manager,action])d.querySelector('[data-close]').addEventListener('click',()=>{if(d!==action || !mutationPending)d.close()});
  action.addEventListener('cancel',e=>{if(mutationPending)e.preventDefault()});
  action.addEventListener('close',()=>{actionSequence++;get('action-content').replaceChildren();});
  get('open-history').addEventListener('click',()=>{manager.showModal();renderManager()});
}
function actionView(t, title) {
  const dialog=get('project-action'), container=get('action-content');
  if(!dialog.open)dialog.showModal();
  get('action-heading').textContent=title;
  container.replaceChildren(element('strong',t.display_name||t.id,'qh-name'),element('code','Job ID：'+t.id,'qh-id'));
  get('action-message').textContent='';
  return container;
}
function actionRow(...items){const row=element('div',undefined,'qh-actions');row.append(...items);return row;}
function openActions(id) {
  const t=allProjects.find(x=>x.id===id);if(!t||mutationPending)return;
  ++actionSequence;
  const c=actionView(t,'项目操作');
  if(t.history_reason)c.append(element('p',displayState(t)+' · '+t.history_reason,'qh-note'));
  const row=actionRow();
  if(t.results_view && queuePhase==='verified'){
    const a=element('a','查看成果','qh-button');a.href='/tasks/'+encodeURIComponent(t.id)+'/viewer/?experience=results';row.prepend(a);
  }
  const removed=t.history_bucket==='removed', op=removed?'restore':'remove';
  const change=uiButton(removed?'恢复项目':'从列表移除',()=>confirmList(t,op)),
    purge=uiButton('永久删除项目…',()=>loadPreview(t),'qh-button qh-danger');
  change.disabled = queuePhase!=='verified'||(removed?t.can_restore:t.can_remove)!==true;
  purge.disabled=queuePhase!=='verified'||t.can_preview!==true;
  if(row.childElementCount)c.append(row);
  c.append(actionRow(change,purge));
  if(queuePhase!=='verified')get('action-message').textContent='状态尚未核验，修改操作不可用。';
}
function confirmList(t,op){
  const remove=op==='remove', c=actionView(t,remove?'确认从列表移除？':'恢复这个项目？');
  c.append(element('p',remove?'只改变列表显示，不删除任何实际文件，不释放磁盘空间。之后可以在「已移除」中恢复。':'恢复原列表状态。失败或部分完成的项目仍在历史区域，不会进入成功队列。','qh-note'),
    actionRow(uiButton('返回',()=>openActions(t.id)),uiButton(remove?'确认移除':'确认恢复',e=>mutate(t,op,{confirmed:true},e.currentTarget))));
}
async function requestAction(id,op,body){
  const res=await fetch('/api/tasks/'+encodeURIComponent(id)+'/history/'+op,{
    method:'POST',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const data=await res.json();
  if(!res.ok || data.ok===false)throw Error(data.message||data.reason||data.error||'服务未允许这次操作。');
  return data;
}
const categories={step:'原始 STEP',glb:'GLB',mp4:'MP4',qa:'QA 与日志',other:'其他专属文件',shared:'共享依赖（保留）',protected:'受保护 / 归属待确认（保留）'};
function categoryOf(f) {
  const k=String(f.kind||'').toLowerCase()+' '+String(f.name||'').split('.').pop().toLowerCase();
  if(/step|stp/.test(k))return 'step';
  if(/glb/.test(k))return 'glb';
  if(/mp4|video/.test(k))return 'mp4';
  if(/qa|log|diagnostic/.test(k))return 'qa';
  return 'other';
}
function byteSize(n){if(typeof n!=='number'||!Number.isFinite(n)||n<0)return '无法准确估算';for(const [u,v] of [['GiB',1073741824],['MiB',1048576],['KiB',1024]])if(n>=v)return (n/v).toFixed(2)+' '+u;return n+' B';}
async function loadPreview(t){
  const seq=++actionSequence, c=actionView(t,'永久删除预览');
  c.append(element('p','正在核对文件归属与共享依赖，尚未删除任何文件。','qh-note'));
  let p;
  try{p=await requestAction(t.id,'preview',{});}catch(e){if(seq===actionSequence)get('action-message').textContent='无法获取删除预览：'+e.message;return;}
  if(seq!==actionSequence || !get('project-action').open)return;
  const view=actionView(t,'永久删除预览'),files=Array.isArray(p.files)?p.files:[], groups=Object.fromEntries(Object.keys(categories).map(k=>[k,[]]));
  for(const f of files){
    const k=categoryOf(f),d=String(f.disposition||'').toLowerCase();
    if(k!=='other'||d==='delete')groups[k].push(f);
    if(d.includes('shared'))groups.shared.push(f);else if(d!=='delete')groups.protected.push(f);
  }
  view.append(element('p','预计释放：'+byteSize(p.estimated_bytes)+'。只处理项目独占且核验通过的文件。','qh-note'));
  for(const [key,title] of Object.entries(categories)){
    const group=groups[key], d=element('details'), h=element('summary',title+' · '+group.length);
    d.className='qh-filegroup';d.append(h);
    d.addEventListener('toggle',()=>{if(!d.open||d.children.length>1)return;
      if(!group.length){d.append(element('small','预览中未列出此类文件。'));return;}
      const list=element('ul');
      for(const f of group){const line=element('li',String(f.name||'未命名文件')+' · '+byteSize(f.bytes)+' · '+(f.disposition==='delete'?'可删除':'保留')+(f.reason?' · '+f.reason:''));list.append(line);}
      d.append(list);
    });view.append(d);
  }
  if(p.eligible!==true || !p.token || !Array.isArray(p.files)){
    view.append(element('p','不能永久删除：'+(p.reason||'没有通过完整的删除安全检查。'),'qh-note'));return;
  }
  view.append(element('p','永久删除不能在列表中恢复。若确定继续，请完整输入上方 Job ID。','qh-note'));
  const label=element('label','确认 Job ID','qh-label'),input=element('input');input.type='text';input.autocomplete='off';input.spellcheck=false;label.append(input);view.append(label);
  const go=uiButton('确认永久删除',e=>{if(input.value===t.id)void mutate(t,'purge',{confirmed:true,job_id:input.value,token:p.token},e.currentTarget);},'qh-button qh-danger');
  go.disabled=true;input.addEventListener('input',()=>{go.disabled=input.value!==t.id || mutationPending || queuePhase!=='verified'});
  view.append(actionRow(uiButton('取消',()=>get('project-action').close()),go));
}
async function mutate(t,op,body,b){
  if(mutationPending||queuePhase!=='verified'||b.disabled)return;
  const d=get('project-action'),msg=get('action-message');
  mutationPending=true;
  for(const btn of d.querySelectorAll('button,input'))btn.disabled=true;
  msg.textContent='正在等待服务确认，请勿重复操作。';
  let ok=false;
  try{await requestAction(t.id,op,body);ok=true;}catch(e){msg.textContent='未取得成功回执：'+e.message+'。请关闭并刷新列表后核对。';}
  finally{mutationPending=false;d.querySelector('[data-close]').disabled=false;}
  if(ok){
    get('action-content').replaceChildren(element('strong',t.display_name||t.id,'qh-name'),element('code','Job ID：'+t.id,'qh-id'));
    msg.textContent={remove:'已从列表移除，文件未删除。',restore:'已恢复原列表状态。',purge:'永久删除操作已完成。'}[op];
  }
  await refresh(true);
}
initializeHistoryUI();
void refreshResourceNotice();
setInterval(() => { if (!document.hidden) void refreshResourceNotice(); }, 15000);
void enableDisplayModes();
void refresh();
