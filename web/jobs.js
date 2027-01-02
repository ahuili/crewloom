import {
  x,
  $,
  esc,
  icon,
  btn,
  tag,
  avatar,
  empty,
  field,
  input,
  area,
  check,
  select,
  heading,
  modal,
  close,
  guard,
  body,
  when,
  person,
  findPost,
  member,
  topic,
  room,
  current,
  chosen,
  byTopic,
  acts,
  act,
  call,
  mutate,
  go,
  random,
  local,
  remember,
  context,
  label,
  exists,
} from './core.js';

const stages = {
  pending: '待确认',
  queued: '等候答复',
  answering: '正在查证',
  accepted: '已接下',
  declined: '已退回',
  published: '已回复',
  cancelled: '已取消',
};
const phases = ['开发中', '已提交', '构建通过', '构建失败', '待验证', '已部署', '已回滚'];
const getRequest = (id) => x.state.asks.find((a) => a.id === id);
const jobState = {
  running: '进行中',
  queued: '等待执行',
  interrupted: '已中断',
  done: '待我发布',
  stopped: '已停止',
  error: '运行失败',
  external: '已转入 Orca',
};
const sourceOf = (a) => findPost(a.post);
function inbox() {
  const own = x.state.asks.filter(
    (a) => a.owner === member().id && ['queued', 'answering', 'accepted', 'pending'].includes(a.state),
  );
  const sent = x.state.asks.filter(
    (a) =>
      a.sender === member().id &&
      a.owner !== a.sender &&
      !['cancelled', 'published', 'declined'].includes(a.state),
  );
  const mentions = x.state.posts
    .filter((p) => !p.removed && p.meta.mentions?.includes(member().id) && p.author !== member().id)
    .sort((a, b) => b.seq - a.seq)
    .slice(0, 20);
  const activity = x.private.jobs.filter((j) => !j.published && j.state === 'done');
  const line = (a) =>
    act(
      'listButton',
      label(sourceOf(a)),
      `${room(a.room)?.name} · ${person(a.sender).name} → ${person(a.owner).bot} · ${stages[a.state]}`,
      'request',
      a.id,
      'Bot',
    );
  modal(
    '等我确认',
    heading('给我的搭档 · ' + own.length) +
      (own.map(line).join('') ||
        empty('没有待接请求', '同事 @ 你的搭档做事时，会在这里等你接下。', '', 'Inbox')) +
      (activity.length ? heading('待发布 · 仅我可见') + activity.map(jobItem).join('') : '') +
      (sent.length ? heading('我发出的请求') + sent.map(line).join('') : '') +
      (mentions.length
        ? heading('最近 @ 我') +
          mentions
            .map((p) =>
              act(
                'listButton',
                label(p, 110),
                room(p.room).name + ' · ' + person(p.author).name + ' · ' + when(p.created),
                'locate',
                p.id,
                'AtSign',
              ),
            )
            .join('')
        : ''),
  );
}
async function request(id) {
  const a = getRequest(id);
  if (!a) throw Error('找不到这项请求。');
  const p = sourceOf(a) || (await call('get', { post: a.post }));
  const mine = a.owner === member().id;
  const title = person(a.sender).name + ' · ' + room(a.room).name;
  const existing = x.private.jobs.filter((j) => j.ask === id);
  let controls = '';
  if (mine) {
    if (a.state === 'accepted')
      controls =
        btn('让搭档起草', 'requestDraft', id, 'Bot', 'btn primary') +
        btn('转入开发', 'requestDevelop', id, 'SquareTerminal');
    else if (['queued', 'answering', 'pending'].includes(a.state))
      controls = btn(a.state === 'pending' ? '接下请求' : '本人接管', 'accept', id, 'Check', 'btn primary');
    controls +=
      btn('本人回复', 'humanReply', id, 'MessageCircle') + btn('退回', 'decline', id, 'RotateCcw', 'text');
  } else controls = btn('取消请求', 'cancelRequest', id, 'RotateCcw');
  modal(
    title,
    `<div class="spread"><span class="row">${avatar(a.owner, true)}${esc(person(a.owner).bot)}</span>${tag(stages[a.state])}</div><blockquote>${body(p.body)}</blockquote>${p.reply ? btn('回看引用版本', 'locate', p.reply, 'CornerDownRight', 'text') : ''}${btn('定位原话', 'locate', p.id, 'ArrowUpRight', 'text')}
  ${existing.map(jobItem).join('')}<div class="row wrap spaced">${controls}</div>`,
    '',
    null,
    { back: inbox },
  );
}
async function handle(id, action, body = '') {
  const a = getRequest(id);
  const result = await mutate('handle', { ask: id, version: a.version, action, body });
  if (action === 'accepted') return request(id);
  close();
  if (result.post) await act('locate', result.post);
}
function respond(id, reject = false) {
  modal(
    reject ? '退回请求' : '本人回复',
    area('body', reject ? '可补充原因' : '给对方的回复', '', reject ? '' : 'required'),
    reject ? '退回' : '发送',
    (d) => handle(id, reject ? 'declined' : 'reply', d.body),
  );
}
function jobItem(j) {
  return act(
    'listButton',
    j.title,
    `${act('engine', j.engine)} · ${j.published ? '已发群' : jobState[j.state]} · ${when(j.updated)}`,
    'job',
    j.id,
    j.engine === 'builtin' ? 'Bot' : 'SquareTerminal',
  );
}
function dev() {
  const list = x.private.jobs.filter((j) => j.room === x.room && j.topic === x.topic);
  const folders = x.private.sources.filter((s) => s.room === x.room && s.type === 'code' && s.enabled);
  const releases = byTopic()
    .filter((p) => ['receipt', 'delivery', 'verdict'].includes(p.kind))
    .reverse();
  return `<div class="spread"><h2>开发与验收</h2>${btn('转入开发', 'develop', '', 'SquareTerminal', 'btn primary compact')}</div>
   ${heading('本机工作目录', btn('添加目录', 'addCode', '', 'Plus', 'text mini'))}
   ${folders.map((s) => act('listButton', s.repo, s.path, 'git', s.id, 'GitCompareArrows')).join('') || '<p class="hint">首次转入时可以直接选择工作目录。</p>'}
   ${heading('仅我可见 · 执行记录')}${list.map(jobItem).join('') || '<p class="hint">从一条群消息、实报或成果直接启动本机 Agent。</p>'}
   ${heading('群内交付', btn('回传变更', 'delivery', '', 'ArrowUpRight', 'text mini'))}
   <div class="row wrap">${btn('记录提交 / CI / 部署', 'receipt', '', 'GitCompareArrows', 'chip')}${btn('仓库关联', 'portfolio', '', 'Layers', 'chip')}</div>
   ${releases.map((p) => (p.kind === 'delivery' ? act('assetCard', p) : act('listButton', label(p), [p.meta.phase, p.meta.repo, p.meta.release, when(p.created)].filter(Boolean).join(' · '), 'locate', p.id, 'CheckCheck'))).join('')}`;
}
function engines() {
  const detected = x.state.agents || [];
  const runnable = detected.filter((agent) => agent.runnable).map((agent) => agent.id);
  const current = x.state.ai?.engine;
  const ids = [...new Set([...runnable, ...(current && current !== 'builtin' ? [current] : [])])];
  if (!ids.length) ids.push('codex');
  return ids.map((id) => {
    const agent = detected.find((entry) => entry.id === id);
    const suffix = exists(id) ? '' : agent?.installed ? ' · 桌面应用（需配置命令行）' : ' · 未检测到';
    return [id, act('engine', id) + suffix];
  });
}
async function reviseVerdict(id) {
  const verdict = findPost(id) || (await call('get', { post: id }));
  if (verdict.meta.status !== 'returned') throw Error('这次验收已经通过。');
  const original = await call('get', { post: verdict.reply });
  if (original.removed) throw Error('原先的交付已经撤回。');
  if (x.room !== verdict.room || x.topic !== verdict.topic) go(verdict, 'dev');
  await act('loadPersonal');
  const mine = x.private.jobs.find((j) => j.published === original.id);
  const old = mine ? await call('local.job', { id: mine.id }) : null;
  const resume =
    old?.engine === 'builtin' ||
    old?.parts.every(
      (p) => p.thread && x.private.sources.some((s) => s.enabled && s.id === p.folder && s.path === p.path),
    );
  const builtin = original.kind === 'doc';
  const followup = `根据验收意见修订「${original.meta.title}」v${original.meta.version}，${builtin ? '保留其他内容。' : '重新验证退回的场景与相关回归。'}\n${verdict.body}`;
  await prepare(id, builtin, '', resume ? old : null, null, {
    instruction: followup,
    title: original.meta.title,
  });
}
async function prepare(
  id = '',
  builtin = false,
  ask = '',
  previous = null,
  material = null,
  revision = null,
) {
  let p = id ? findPost(id) : null;
  if (id && !p) p = await call('get', { post: id });
  if (p?.meta.restricted) throw Error('请先选择可交付的项目消息。');
  if (!p && previous && (previous.room !== x.room || previous.topic !== x.topic))
    go(previous, builtin ? 'assets' : 'dev');
  if (p && (p.room !== x.room || p.topic !== x.topic)) go(p, 'dev');
  if (!room()) return;
  if (builtin && x.state.ai.provider === 'offline') {
    const pending = revision || { instruction: $('#f-body')?.value || '' };
    return act('configureDraft', () => prepare(id, true, ask, previous, material, pending));
  }
  const dest = p ? context(p) : current();
  let instruction = $('#f-body')?.value || '';
  await act('loadPersonal');
  const { sources } = x.private;
  const dirs = sources.filter((s) => s.enabled && s.type === 'code' && s.room === dest.room);
  const notes = sources.filter((s) => s.enabled && s.type === 'note' && s.room === dest.room);
  const folderKey = 'dirs.' + dest.room + '.' + dest.topic;
  const saved = local(folderKey, local('dirs.' + dest.topic, []));
  const selected =
    previous?.parts.map((p) => p.folder) || saved.filter((id) => dirs.some((s) => s.id === id));
  const engine = builtin ? 'builtin' : previous?.engine || x.state.ai.engine || 'codex';
  const why = p ? `${person(p.author).name} · ${label(p, 150)}` : topic().title;
  const askText = ask ? p.body.replace(/^[@＠]\S+\s*/, '') : '';
  const initial =
    revision?.instruction ||
    (previous ? '' : askText || (builtin ? instruction : '按选定依据完成本轮改动，并验证验收条件。'));
  const title =
    revision?.title ||
    previous?.title ||
    p?.meta.title ||
    topic().title + (builtin ? ' · 方案' : ' · 开发交付');
  const titleLabel = builtin ? '我的搭档 · 私下工作' : '转入本机开发';
  const scope = `<div class="contextBox"><small>${esc(room().name)} · ${esc(topic().title)}</small><p>${esc(why)}</p><small>自动带入相关群讨论、决定和验收依据</small></div>`;
  const plan = previous?.plan || {};
  const planCard = builtin
    ? ''
    : `<details class="planCard" open><summary>开工前计划</summary><p class="hint">先把目标、依据、验收和执行边界写清楚，Agent 会把这份计划带进工作目录。</p>${field('goal', '目标', area('goal', '这轮要解决什么问题', plan.goal || initial, 'required maxlength=2400 rows=2'))}${field('evidence', '依据', area('evidence', '哪些群消息、文件或决定支持本轮工作', plan.evidence || (p ? label(p, 360) : '当前群讨论、决定和验收依据'), 'required maxlength=2400 rows=2'))}${field('acceptance', '验收条件', area('acceptance', '完成后如何证明已经达到目标', plan.acceptance || '运行相关测试，说明实际结果并保留验证证据。', 'required maxlength=2400 rows=2'))}${field('limits', '执行边界', area('limits', '允许改动和必须避免的动作', plan.limits || '只改选定工作目录，不提交、推送、发布或部署。', 'required maxlength=2400 rows=2'))}</details>`;
  const folderLine = (s) =>
    check(
      'folders',
      s.repo + '　' + s.path,
      selected.includes(s.id) || (!selected.length && dirs.length === 1),
      s.id,
    );
  const recent =
    !builtin && !previous ? act('recentFolders', 'code').filter((s) => topic().repos.includes(s.repo)) : [];
  const reuse = recent.length
    ? `<div id="recentFolders">${heading('其他群用过的同名仓库')}
    <p class="hint">可复用本机工作目录，答疑授权按群独立设置。</p>
    ${recent.map((s) => act('listButton', '复用 ' + s.repo + ' · ' + room(s.room).name, s.path, 'attachExisting', s.id, 'FolderOpen')).join('')}
  </div>`
    : '';
  const draftProvider =
    x.state.ai.provider === 'offline'
      ? '本地摘录'
      : x.state.ai.provider === 'api'
        ? x.state.ai.model || '兼容接口'
        : act('engine', x.state.ai.provider);
  const configuration = builtin
    ? `<p class="hint">通过 ${esc(draftProvider)} 生成私人草稿。</p>`
    : `<div class="twocol">${field('engine', '开发工具', select('engine', engines(), engine, previous ? 'disabled' : ''))}${field('model', '模型', input('model', '使用工具默认值', previous?.model || ''))}</div>${heading('工作目录', !previous ? btn('选择目录', 'jobFolder', '', 'FolderOpen', 'text mini') : '')}<div id="jobFolders">${dirs
        .filter((s) => !previous || selected.includes(s.id))
        .map(folderLine)
        .join('')}</div>
     ${reuse}
     <p class="hint">每个选定的目录会单独运行。${ask ? '群里可看到关联仓库的进度，结果由你审核后发布。' : '可在开发侧栏为仓库新建工作树。'}</p>`;
  const req = random();
  const form = modal(
    previous ? '继续同一会话' : titleLabel,
    scope +
      field(
        'task',
        builtin ? '想让搭档做什么' : '本轮要求',
        area(
          'task',
          previous ? '接着做什么？' : '补充产出要求或验证条件',
          initial,
          'required maxlength="10000" rows="3"',
        ),
      ) +
      planCard +
      configuration +
      (material?.localFile ? `<p class="hint">附上 ${esc(material.localFile)}</p>` : '') +
      `<details ${material?.note ? 'open' : ''}><summary>标题和个人参考资料</summary>${field('title', '成果标题', input('title', '', title.slice(0, 145), 'required maxlength="150"'))}${notes.map((s) => check('notes', s.name, s.id === material?.note, s.id)).join('')}</details>`,
    builtin ? '开始起草' : previous ? '继续开发' : '交给 ' + act('engine', engine) + ' 开发',
    async (d, f) => {
      const worker = builtin ? 'builtin' : previous?.engine || d.engine;
      let folders = chosen(f, 'folders');
      if (!builtin && !folders.length) {
        const folder = await chooseFolder();
        if (!folder) return false;
        folders = [folder.id];
      }
      const created = await call('local.start', {
        ...dest,
        ...d,
        library: material?.library,
        localFile: material?.localFile,
        folders,
        engine: worker,
        notes: chosen(f, 'notes'),
        plan: builtin ? {} : { goal: d.goal, evidence: d.evidence, acceptance: d.acceptance, limits: d.limits },
        ask,
        previous: previous?.id || '',
        request: req,
      });
      if (folders.length) remember(folderKey, folders);
      await act('loadPersonal');
      close();
      act('panel', builtin ? 'assets' : 'dev');
      await job(created.id);
    },
    { left: !builtin ? btn('导出任务说明', 'exportTask', id, 'Download', 'text mini') : '', wait: '启动中…' },
  );
  async function chooseFolder() {
    const { path } = await call('local.choose', { type: 'code' });
    if (!path) return;
    const repo =
      topic().repos.find((n) => path.split('/').at(-1) === n) ||
      (topic().repos.length === 1 ? topic().repos[0] : path.split('/').at(-1));
    const saved = await call('local.source', { type: 'code', room: dest.room, path, repo });
    appendFolder(saved);
    return saved;
  }
  function appendFolder(saved) {
    const group = $('#jobFolders', form);
    if (!group || !form.isConnected) return;
    group.insertAdjacentHTML('beforeend', check('folders', saved.repo + '　' + saved.path, true, saved.id));
    form.onchange?.();
  }
  acts({
    jobFolder: chooseFolder,
    attachExisting: async (id, button) => {
      const source = await act('linkDirectory', id);
      appendFolder(source);
      button.remove();
      if (!$('#recentFolders button', form)) $('#recentFolders', form)?.remove();
    },
  });
  if (!builtin && !previous) {
    const update = () => {
      $('button[type=submit]', form).textContent =
        ($('[name=folders]:checked', form) ? '交给 ' : '选目录并交给 ') +
        act('engine', form.elements.engine.value) +
        ' 开发';
    };
    form.onchange = update;
    update();
  }
}
function canRetryParts(info) {
  return (
    info.materialHash &&
    info.engine !== 'orca' &&
    ['error', 'stopped', 'interrupted'].includes(info.state) &&
    info.parts.some((p) => p.state === 'done') &&
    info.parts.some((p) => p.state !== 'done')
  );
}
async function retryParts(id) {
  const j = await call('local.job', { id });
  if (!canRetryParts(j)) throw Error('请重新打开任务，核对完成情况。');
  const done = j.parts.filter((p) => p.state === 'done').map((p) => p.repo);
  const todo = j.parts.filter((p) => p.state !== 'done');
  const request = random();
  modal(
    '仅重试未完成的仓库',
    `<p class="hint">沿用 ${esc(done.join('、'))} 的上次结果。其余仓库会带上最新讨论，使用 ${esc(act('engine', j.engine))} 继续。</p>
    <blockquote>${esc(j.task)}</blockquote>
    ${todo.map((p) => `<div class="box"><b>${esc(p.repo)} · ${p.thread ? '续接会话' : '重新执行'}</b><small>${esc(p.path)}</small></div>`).join('')}`,
    '重试 ' + todo.length + ' 个仓库',
    async () => {
      const next = await call('local.start', { retry: id, request });
      go(next, 'dev');
      await act('loadPersonal');
      await job(next.id);
    },
    { back: () => job(id) },
  );
}
async function job(id) {
  const j = await call('local.job', { id });
  let timer = null;
  const form = modal(j.title, `<div id="status"></div>`, '', null, {
    wide: true,
    cleanup: () => clearTimeout(timer),
  });
  const draw = (info) => {
    if (!form.isConnected) return;
    const active = ['running', 'queued'].includes(info.state);
    const finished = info.state === 'done';
    const continued = info.engine === 'builtin' || info.parts.every((p) => p.thread);
    const localParts = info.parts
      .map((p) => {
        const r = p.after || p.before || {};
        const readable =
          r.git &&
          r.changes &&
          x.private.sources.some((s) => s.id === p.folder && s.path === p.path && s.enabled);
        const inspect = readable
          ? btn(
              '查看本机改动',
              'jobChanges',
              p.folder,
              'GitCompareArrows',
              'text mini',
              'data-job="' + esc(id) + '"',
            )
          : '';
        const status = p.reused ? '沿用上次结果' : jobState[p.state] || p.state;
        return `<details class="part"${readable && !active ? ' open' : ''}><summary>${esc(p.repo)} · ${esc(status)} ${esc(r.branch || '')}</summary><small>${esc(p.path)}</small><pre>${esc(r.head?.slice(0, 12))} ${esc(p.before?.head && p.before.head !== r.head ? ' ← ' + p.before.head.slice(0, 12) : '')}</pre><pre>${esc(r.changes)}</pre>${inspect}${p.usage ? `<small>输入 ${esc(p.usage.input_tokens || 0)} · 输出 ${esc(p.usage.output_tokens || 0)} tokens</small>` : ''}</details>`;
      })
      .join('');
    const tools = active
      ? btn('停止执行', 'stopJob', id, 'X', 'btn danger')
      : info.state === 'external'
        ? btn('读取 Orca 回执', 'readOrca', id, 'History') +
          btn('回传变更', 'delivery', info.reply, 'ArrowUpRight')
        : (finished && !info.published
            ? btn(
                info.engine === 'builtin' ? '审阅并发到群里' : '发到群里验收',
                'sendJob',
                id,
                'Send',
                'btn primary',
              )
            : '') +
          (info.published
            ? btn('查看已发布版本', 'locate', info.published, 'ArrowUpRight', 'btn primary')
            : '') +
          (canRetryParts(info)
            ? btn('仅重试未完成的仓库', 'retryParts', id, 'RotateCcw', 'btn primary')
            : '') +
          (continued
            ? btn('继续会话', 'continueJob', id, 'CornerDownRight')
            : btn('重开任务', 'restartJob', id, 'RotateCcw'));
    $('#status', form).innerHTML =
      `<div class="spread"><span class="row">${icon('ShieldCheck')} 仅我可见 · ${esc(act('engine', info.engine))}</span>${tag(info.published ? '已发布' : jobState[info.state], info.state === 'error' ? 'risk' : finished ? 'good' : '')}</div><blockquote>${esc(info.task)}</blockquote>${localParts}<div class="row spaced ${active ? 'pulse' : ''}">${active ? icon('Sparkles') : ''}<b>${esc(info.detail)}</b></div>${info.result ? `<div class="preview pre">${body(info.result)}</div>` : ''}<div class="row wrap spaced">${tools}</div>`;
    if (active)
      timer = setTimeout(
        () =>
          guard(async () => {
            const upd = await call('local.job', { id });
            draw(upd);
            if (!['running', 'queued'].includes(upd.state)) await act('loadPersonal');
          }),
        1300,
      );
  };
  draw(j);
}
function gitFields(data = {}) {
  return `<div class="twocol">${field('repo', '仓库', input('repo', '仓库名', data.repo || topic()?.repos[0] || ''))}${field('branch', '分支', input('branch', '', data.branch || ''))}${field('commit', '本次提交 / PR', input('commit', '尚未提交可留空', data.commit || ''))}${field('release', '版本', input('release', '如 v1.4.1'))}${field('environment', '环境', input('environment', '如 测试环境'))}${field('phase', '仓库状态', select('phase', phases, data.phase || '待验证'))}</div>${field('url', '预览或合并请求地址', input('url', 'https://…', '', 'type="url" maxlength="2000"'))}${field('tests', '测试回执', area('tests', '实际验证命令和结果', data.tests || '', 'rows="2" maxlength="2400"'))}`;
}
function feedbackFields(bugs, reply) {
  if (!bugs.length) return '';
  const origin = reply?.kind === 'verdict' ? findPost(reply.reply) : reply;
  const linked = bugs.find((b) => b.id === origin?.meta.bug || b.sources.some((e) => e.post === origin?.id));
  const menu = [['', '单独交付'], ...bugs.map((b) => [b.id, `#${b.id} · ${b.title}`])];
  return (
    field('bug', '相关反馈', select('bug', menu, linked?.id || '')) +
    `<div id="requestRetest" hidden>
    ${check('retest', '同时通知各来源群复测')}
    <div id="retestNote" hidden>
      ${field('fix', '发给各来源群的说明', area('fix', '请说明复测步骤和预期结果', '', 'rows="2" maxlength="4000"'))}
      <small>各来源群和订阅群能看到复测说明与版本号。提交记录和交付正文仅在当前群可见。</small>
    </div></div>`
  );
}
function bindFeedback(form, bugs) {
  const controls = form.elements;
  if (!controls.bug) return;
  const update = () => {
    const bug = bugs.find((b) => b.id === Number(controls.bug.value));
    const mine = bug?.owner === member().id;
    $('#requestRetest', form).hidden = !mine;
    if (!mine) controls.retest.checked = false;
    const notify = controls.retest.checked;
    $('#retestNote', form).hidden = !notify;
    controls.fix.required = notify;
    controls.release.required = notify;
    controls.release.maxLength = notify ? 120 : 300;
    if (notify) controls.release.closest('details').open = true;
  };
  controls.bug.onchange = () => {
    controls.retest.checked = false;
    controls.fix.value = '';
    update();
  };
  controls.retest.onchange = update;
  update();
}
async function delivery(id = '', j = null, mode = 'delivery', fromRepo = null) {
  const old = findPost(id);
  const dest = j ? { room: j.room, topic: j.topic, reply: j.reply } : context(old);
  if (dest.room !== x.room || dest.topic !== x.topic) go(dest, 'dev');
  const revision = mode === 'revise';
  const isDoc = j?.engine === 'builtin';
  const isReceipt = mode === 'receipt';
  const r = room(dest.room);
  const prev = revision ? old : null;
  const pinfo = fromRepo || prev?.meta || {};
  const bugs =
    isReceipt || isDoc
      ? []
      : x.state.bugs.filter(
          (b) =>
            b.state !== 'closed' &&
            b.sources.some((e) => e.room === r.id && findPost(e.post)?.topic === dest.topic),
        );
  const repo = j?.parts.map((p) => p.repo).join(', ') || pinfo.repo;
  const branch =
    j?.parts
      .map((p) => p.after?.branch)
      .filter(Boolean)
      .join(', ') || pinfo.branch;
  const commit =
    j?.parts
      .filter((p) => p.after?.head && p.after.head !== p.before?.head)
      .map((p) => p.after.head.slice(0, 12))
      .join(', ') ||
    fromRepo?.commit ||
    '';
  const title = j?.title || prev?.meta.title || topic().title + ' · 开发交付';
  const value = j?.result || prev?.body || fromRepo?.description || '';
  const a = j?.ask ? getRequest(j.ask) : null;
  const accepted =
    !j && !isReceipt
      ? x.state.asks.filter(
          (a) =>
            a.room === r.id &&
            a.owner === member().id &&
            a.state === 'accepted' &&
            findPost(a.post)?.topic === dest.topic,
        )
      : [];
  const match = accepted.find((a) => a.post === id) || (accepted.length === 1 ? accepted[0] : null);
  const link = accepted.length
    ? field(
        'ask',
        '一并办结的请求',
        select(
          'ask',
          [['', '独立交付'], ...accepted.map((a) => [a.id, label(findPost(a.post), 84)])],
          match?.id || '',
        ),
      )
    : '';
  const changed = j
    ? byTopic(j.topic).filter(
        (p) =>
          ['decision', 'baseline', 'correction', 'verdict'].includes(p.kind) &&
          !(j.originalIndex || j.index).includes(p.id),
      )
    : [];
  const request = random();
  const form = modal(
    isReceipt ? '记录提交、CI 或部署' : isDoc ? '审阅搭档草稿' : '发回群里验收',
    `<p class="hint">可见范围 · ${esc(r.name)} 的 ${r.members.length} 位成员。只发布以下内容。</p>` +
      (changed.length
        ? `<div class="warn box">此任务开始后有新依据${changed.map((p) => `<p>${esc(label(p, 150))}</p>`).join('')}</div>`
        : '') +
      link +
      (isReceipt ? '' : field('title', '标题', input('title', '', title, 'required maxlength="150"'))) +
      field(
        'body',
        isReceipt ? '变更说明' : '群里可见的内容',
        area('body', '写下本轮产出和实际验证情况', value, 'required rows="7" maxlength="64000"'),
      ) +
      feedbackFields(bugs, prev || findPost(dest.reply)) +
      (isDoc
        ? field('category', '归类', select('category', act('cats') || [], '需求方案'))
        : `<details ${j ? '' : 'open'}><summary>仓库、提交、版本与测试</summary>${gitFields({ repo, branch, commit, phase: fromRepo ? '已提交' : '待验证' })}</details>`) +
      (j ? check('asBot', '以 ' + member().bot + ' 的身份发布', true) : ''),
    isReceipt ? '记录到群里' : isDoc ? '确认发布' : '提交验收',
    async (d) => {
      const payload = {
        ...dest,
        ...d,
        kind: isReceipt ? 'receipt' : isDoc ? 'doc' : 'delivery',
        previous: revision ? id : '',
        asBot: !!d.asBot,
        request,
      };
      if (j) {
        payload.id = j.id;
        if (a) payload.version = a.version;
      }
      if (d.ask) payload.version = getRequest(d.ask).version;
      payload.bug = Number(d.bug) || 0;
      payload.retest = !!d.retest;
      if (payload.retest) {
        payload.bugUpdated = bugs.find((b) => b.id === payload.bug).updated;
        if (!d.release.trim()) throw Error('请填写复测版本。');
      } else delete payload.fix;
      const result = await mutate(j ? 'local.sendJob' : isReceipt ? 'post' : 'publish', payload);
      await act('loadPersonal');
      await act('locate', result.post);
      act('panel', isDoc ? 'assets' : 'dev');
    },
    { wide: true },
  );
  bindFeedback(form, bugs);
}
acts({
  inbox,
  request,
  dev,
  job,
  engines,
  prepare,
  reviseVerdict,
  retryParts,
  accept: (id) => handle(id, 'accepted'),
  cancelRequest: (id) => handle(id, 'cancelled'),
  humanReply: (id) => respond(id),
  decline: (id) => respond(id, true),
  requestDraft: (id) => prepare(getRequest(id).post, true, id),
  requestDevelop: (id) => prepare(getRequest(id).post, false, id),
  develop: (id) => prepare(id),
  personal: (id) => prepare(id, true),
  stopJob: async (id) => {
    await call('local.stop', { id });
    await job(id);
  },
  continueJob: async (id) => {
    const j = await call('local.job', { id });
    await prepare(j.reply, j.engine === 'builtin', j.published ? '' : j.ask, j);
  },
  restartJob: async (id) => {
    const j = await call('local.job', { id });
    if (j.room !== x.room || j.topic !== x.topic) go(j);
    await prepare(j.reply, j.engine === 'builtin', j.ask, null, null, {
      title: j.title,
      instruction: j.task,
    });
  },
  sendJob: async (id) => delivery('', await call('local.job', { id })),
  delivery: (id) => delivery(id),
  reviseDelivery: (id) => delivery(id, null, 'revise'),
  receipt: () => delivery('', null, 'receipt'),
  receiptFromRepo: (meta) => delivery('', null, 'receipt', meta),
  readOrca: async (id) => {
    const r = await call('local.orca', { id });
    modal(
      'Orca 回执',
      `<pre>${esc(JSON.stringify(r.results, null, 2))}</pre>${btn('回传变更', 'delivery', '', 'ArrowUpRight')}`,
    );
  },
  exportTask: (id) => {
    const text = [
      '# ' + topic().title,
      $('#f-task').value,
      room().goal,
      findPost(id)?.body,
      ...byTopic()
        .filter((p) => !p.meta.restricted)
        .slice(-20)
        .map((p) => `${person(p.author).name} · ${p.body || p.meta.title || ''}`),
    ].join('\n\n');
    act('saveBlob', new Blob([text]), 'Crewloom-开发任务.md');
  },
});
