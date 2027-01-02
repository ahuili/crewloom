import {
  x,
  esc,
  icon,
  btn,
  ico,
  tag,
  empty,
  field,
  area,
  check,
  select,
  heading,
  modal,
  close,
  body,
  stamp,
  when,
  person,
  findPost,
  member,
  topic,
  room,
  product,
  current,
  byTopic,
  acts,
  act,
  call,
  mutate,
  paint,
  local,
  remember,
  context,
  label,
} from './core.js';

let timer = null,
  view = '',
  scheduled = false,
  pending = '',
  loaded = '',
  lastError = '',
  seq = 0;
const presets = ['全局', '客户影响', '研发风险', '验收条件'];
const priority = { risk: 'CircleHelp', next: 'Clock3', fact: 'MessageCircle', done: 'CircleCheck' };
function permitted() {
  return byTopic().filter((p) => !p.meta.restricted);
}
function currentView() {
  const ai = x.state.ai;
  return JSON.stringify([x.state.scope, x.room, x.topic, x.focus, ai.provider, ai.url, ai.model, ai.auto]);
}
function key() {
  const list = permitted();
  const ids = new Set(list.map((p) => p.id));
  const bugs = x.state.bugs.filter((b) => b.sources.some((e) => ids.has(e.post)));
  const work = x.state.asks
    .filter((a) => a.kind === 'task' && ids.has(a.post))
    .map((a) => [a.id, a.state, a.parts]);
  const parent = topic()?.parent;
  const prior = parent
    ? byTopic(parent)
        .filter((p) => ['baseline', 'decision', 'verdict'].includes(p.kind))
        .map((p) => p.id)
    : [];
  return JSON.stringify([
    member().id,
    x.room,
    x.topic,
    x.focus,
    topic()?.changed,
    room()?.goal,
    x.state.ai.provider,
    x.state.ai.model,
    prior,
    work,
    list.map((p) => [p.id, p.meta.label, p.meta.category, p.meta.summary, p.meta.revised, p.meta.status]),
    bugs.map((b) => b.updated),
  ]);
}
const refs = (ids) =>
  `<span class="refs">${(ids || [])
    .map((id) => {
      const p = findPost(id);
      if (!p || p.removed) return '';
      return btn(
        when(p.created) + ' ↗',
        'locate',
        id,
        '',
        'cite',
        `title="${esc(person(p.author).name + ' · ' + label(p, 65))}"`,
      );
    })
    .join('')}</span>`;
function sourceAction(id) {
  if (!findPost(id)) return '';
  const messages = permitted();
  const current = messages.at(-1);
  const row = (actions) => `<div class="row wrap briefActions">${actions}</div>`;
  if (current?.kind === 'verdict') {
    if (current.meta.status === 'passed') {
      return row(
        btn('回看验收', 'locate', current.id, 'CheckCheck', 'chip strong') +
          btn('转发结论', 'forward', current.id, 'Forward', 'plain') +
          btn('开下一轮', 'changeTopic', 'next', 'ArrowRight', 'plain'),
      );
    }
    const original = findPost(current.reply);
    if (!original || original.removed || !act('isLatest', original))
      return row(btn('回看验收', 'locate', current.id, 'CheckCheck', 'chip strong'));
    if (original.author !== member().id)
      return row(
        btn('查看退回原因', 'locate', current.id, 'ArrowUpRight', 'chip strong') +
          btn('在群里追问', 'reply', current.id, 'CornerDownRight', 'plain'),
      );
    return row(
      btn('按退回意见继续', 'reviseVerdict', current.id, 'SquareTerminal', 'chip strong') +
        btn('查看退回原因', 'locate', current.id, 'ArrowUpRight', 'plain'),
    );
  }
  if (current?.kind === 'delivery' && !current.meta.verdict) {
    return row(
      btn('验收交付', 'verify', current.id, 'CheckCheck', 'chip strong') +
        btn('查看变更', 'asset', current.id, 'GitCompareArrows', 'plain'),
    );
  }
  if (current?.kind === 'bug') {
    const issue = x.state.bugs.find((b) => b.id === current.meta.bug);
    if (issue) {
      const needsTest =
        issue.state === 'retest' && issue.sources.some((e) => e.room === x.room && e.result === 'retest');
      const caption = needsTest ? '反馈复测结果' : issue.state === 'closed' ? '回看修复记录' : '跟进反馈';
      return row(
        btn(caption + ' #' + issue.id, 'bug', issue.id, 'Bug', 'chip strong') +
          btn('查看原话', 'locate', current.reply || current.id, 'ArrowUpRight', 'plain'),
      );
    }
  }
  const open = x.state.asks.filter(
    (a) => [id, current?.id].includes(a.post) && ['pending', 'accepted'].includes(a.state),
  );
  const mine = open.find((a) => a.owner === member().id);
  if (mine)
    return row(
      btn(mine.state === 'accepted' ? '继续处理' : '查看请求', 'request', mine.id, 'Inbox', 'chip strong') +
        btn('查看原话', 'locate', mine.post, 'CornerDownRight', 'plain'),
    );
  if (open.length) {
    const active = open.find((a) => a.parts?.length) || open[0];
    return row(
      btn(
        active.parts?.length ? '查看执行进度' : '查看负责人',
        'locate',
        active.post,
        'SquareTerminal',
        'chip strong',
      ) + btn('在群里追问', 'reply', active.post, 'CornerDownRight', 'plain'),
    );
  }
  return row(
    btn(
      '转入 ' + act('engine', x.state.ai.engine || 'codex'),
      'develop',
      id,
      'SquareTerminal',
      'chip strong',
    ) + btn('在群里追问', 'reply', id, 'CornerDownRight', 'plain'),
  );
}
function quick() {
  const items = permitted().slice(-36);
  if (!items.length)
    return empty(
      '等第一条项目消息',
      '有了讨论、文件或交付，实报会跟着更新。',
      btn('发资料', 'chooseFile', '', 'Paperclip'),
      'Sparkles',
    );
  const p = items.at(-1);
  const reviewer = p.bot || person(p.author).name;
  const verdict = p.kind === 'verdict';
  const status = verdict
    ? p.meta.status === 'passed'
      ? '验收通过'
      : '退回修改'
    : p.kind === 'delivery'
      ? '待验收'
      : '';
  const header = status ? `${status} · ${p.meta.title} v${p.meta.version}` : label(p, 84);
  const caption = status ? reviewer + ' · ' + p.body : act('assetExcerpt', p);
  const patterns = {
    全局: /受阻|卡在|下一步|决定|验收|退款|完成|待确认|风险|进度/,
    客户影响: /客户|业务|反馈|试点|投诉|影响|访谈|用户|演示/,
    研发风险: /阻塞|卡在|问题|故障|报错|未通过|异常|风险|依赖|回滚|冲突|失败/,
    验收条件: /验证|验收|测试|复测|通过|退回|回归|核对/,
  };
  const related = (m) => {
    if (m.id === p.id || (m.id === p.reply && verdict)) return false;
    if (x.focus === '验收条件' && ['baseline', 'verdict'].includes(m.kind)) return true;
    if (
      x.focus === '全局' &&
      ['decision', 'baseline', 'delivery', 'verdict', 'bug', 'report', 'receipt'].includes(m.kind)
    )
      return true;
    const text = m.body + ' ' + (m.meta.summary || '');
    return patterns[x.focus]?.test(text) ?? text.includes(x.focus);
  };
  const lines = items
    .filter(related)
    .slice(-3)
    .reverse()
    .map((m) => {
      const personLabel = m.meta.from || m.bot || person(m.author).name;
      const type =
        m.kind === 'verdict'
          ? m.meta.status === 'passed'
            ? '验收通过'
            : '退回修改'
          : titles[m.kind] || { delivery: '交付', receipt: '仓库', bug: '反馈', report: '会议' }[m.kind];
      const title = [personLabel, type, m.meta.version ? 'v' + m.meta.version : '']
        .filter(Boolean)
        .join(' · ');
      return `<div class="summaryPart"><b>${esc(title)} ${refs([m.id])}</b><p>${esc((m.meta.summary || m.body || label(m, 120)).slice(0, 140))}</p></div>`;
    });
  return `<div class="summary"><h2>${esc(header)}${refs([p.id])}</h2>${caption ? `<p>${esc(caption.slice(0, 180))}</p>` : ''}${sourceAction(p.id)}${lines.join('')}</div>`;
}
function generated(report, history = false) {
  const b = report.brief;
  const graphic = b.visual;
  const first =
    [...(graphic?.items || []), ...b.sections].find((item) => item.tone === 'risk' && item.sources.length)
      ?.sources[0] ||
    b.sources[0] ||
    report.index.at(-1);
  return `<div class="summary"><h2>${esc(b.headline)}</h2><p>${esc(b.summary)} ${refs(b.sources)}</p>${history ? '' : sourceAction(first)}
  ${graphic ? `<div class="figure"><h4>${esc(graphic.title)}</h4><div class="graph ${graphic.layout}">${graphic.items.map((i) => `<button class="figureRow ${i.tone}" data-action="${i.sources.length ? 'locate' : 'evidence'}" data-id="${esc(i.sources[0] || '')}"><span class="pin">${icon(priority[i.tone], 15)}</span><strong>${esc(i.label)}</strong><span class="figureValue">${esc(i.value)}</span></button>`).join('')}</div></div>` : ''}
  ${b.sections.map((part) => `<div class="summaryPart ${part.tone}"><b><i></i>${esc(part.title)} ${refs(part.sources)}</b><p>${esc(part.text)}</p></div>`).join('')}</div>`;
}
function board() {
  const t = topic();
  if (!t) return '';
  const list = permitted();
  const r = x.brief?.topic === x.topic && x.brief?.focus === x.focus ? x.brief : null;
  const provider =
    x.state.ai.provider === 'offline'
      ? '本地'
      : x.state.ai.provider === 'api'
        ? x.state.ai.model || '兼容接口'
        : act('engine', x.state.ai.provider);
  const isCustom = !presets.includes(x.focus);
  const items = product().filter((v) => t.products.includes(v.name));
  const repos = product('repos').filter((v) => t.repos.includes(v.name));
  const groups = x.state.rooms.filter((r) => r.topics.includes(x.topic));
  const bugs = x.state.bugs.filter((b) => b.sources.some((e) => findPost(e.post)?.topic === x.topic));
  return `<div class="spread"><button class="row flex railTitle" data-action="topics"><b>${esc(t.title)}</b>${icon('ChevronDown', 14)}</button>${ico('Settings2', '需求与实报设置', 'reportSettings')}</div>
  <div class="row wrap relations">${items.map((p) => btn(p.name, 'portfolio', p.id, 'Layers', 'chip')).join('')}${repos.length ? btn(repos.length + ' 个仓库', 'portfolio', '', 'GitCompareArrows', 'chip') : ''}${groups.length > 1 ? btn(groups.length + ' 个群', 'topics', '', 'MessageSquareText', 'chip') : ''}${!items.length && !repos.length ? btn('关联产品与仓库', 'changeTopic', 'edit', 'Plus', 'text mini') : ''}</div>
  ${act('liveSummary')}
  <section class="brief"><div class="focus">${presets.map((v) => btn(v, 'perspective', v, '', v === x.focus ? 'sel' : '')).join('')}${btn('自定义', 'custom', '', '', isCustom ? 'sel' : '')}</div>
  ${isCustom ? `<button data-action="custom" class="custom row full">${icon('Lightbulb', 14)}${esc(x.focus)}</button>` : ''}
  <div class="spread indicator"><span class="row ${pending || scheduled ? 'pulse' : ''}">${icon('Sparkles', 15)} ${pending || scheduled ? '正在重新梳理…' : r ? esc(provider) + ' 生成' : x.state.ai.provider === 'offline' ? '群聊速览' : !x.state.ai.auto ? '自动更新已暂停' : '群聊速览'} <time>${r ? stamp(r.updated) : list.length ? stamp(list.at(-1).created) : ''}</time></span><div class="row tools">${x.state.ai.provider === 'offline' ? btn('连接模型', 'ai', '', '', 'text mini') : ico('RotateCcw', '重新生成', 'regenerate')}</div></div>
  ${lastError ? `<p class="hint issue">${esc(lastError)}</p>` : ''}
  ${r ? generated(r) : quick()}</section>
  <div class="spread wrap underBrief"><div class="row">${btn('进展依据 · ' + list.length, 'evidence', '', 'ListTodo', 'text mini')}${btn('更新记录', 'briefHistory', '', 'History', 'text mini')}</div>${list.at(-1)?.kind === 'verdict' && list.at(-1)?.meta.status === 'passed' ? '' : btn('开下一轮', 'changeTopic', 'next', 'Plus', 'text mini')}</div>
  <div class="row wrap relations">${repos.map((p) => btn(p.name + ' ↗', 'portfolio', p.id, 'GitCompareArrows', 'chip')).join('')}</div>
  ${bugs.length ? heading('相关 Bug', btn('全部', 'bugs', '', '', 'text mini')) + bugs.map((b) => act('listButton', '#' + b.id + ' ' + b.title, act('bugLabel', b.state), 'bug', b.id, 'Bug')).join('') : ''}
  ${t.parent && topic(t.parent) ? btn('回看上轮 · ' + topic(t.parent).title, 'openTopic', t.parent, 'History', 'text spacedTop') : ''}`;
}
function restoreBrief() {
  if (!topic() || !permitted().length || x.state.ai.provider === 'offline') return clearBrief();
  if (view !== currentView()) clearBrief();
  view = currentView();
  const k = key();
  if (k !== loaded) {
    x.brief = null;
    lastError = '';
  } else if (!x.brief && !lastError) loaded = '';
}
function clearBrief() {
  seq++;
  clearTimeout(timer);
  view = '';
  pending = '';
  scheduled = false;
  loaded = '';
  lastError = '';
  x.brief = null;
}
function scheduleBrief(force = false) {
  if (!topic() || !permitted().length || x.state.ai.provider === 'offline' || (!force && !x.state.ai.auto))
    return;
  // One request per view. A burst of posts during generation schedules one fresh pass on completion.
  if (pending || (!force && (scheduled || loaded === key()))) return;
  view = currentView();
  clearTimeout(timer);
  scheduled = true;
  const n = ++seq;
  lastError = '';
  timer = setTimeout(
    async () => {
      if (!x.state || !topic() || n !== seq) return;
      scheduled = false;
      if (!force && (!x.panel || x.tab !== 'report')) return;
      const k = key();
      pending = k;
      paint();
      try {
        const report = await call('local.brief', { ...current(), focus: x.focus, refresh: force });
        if (seq === n && key() === k) x.brief = report;
      } catch (e) {
        if (n === seq && key() === k) lastError = e.message;
      } finally {
        if (seq === n) {
          pending = '';
          loaded = k;
          paint();
        }
      }
    },
    force ? 20 : 1750,
  );
}
function perspective(value) {
  clearBrief();
  x.focus = value;
  remember('focus.' + x.topic, value);
  scheduleBrief(true);
  paint();
}
function custom() {
  const saved = local('favorites', []);
  modal(
    '这次想判断什么',
    area(
      'focus',
      '例如，周五可以向客户演示到哪一步？',
      presets.includes(x.focus) ? '' : x.focus,
      'required maxlength="300" rows="3"',
    ) +
      check('keep', '存为常用关注点', true) +
      saved
        .map(
          (s) =>
            `<div class="row item"><button type="button" class="flex" data-action="pickFocus" data-id="${esc(s)}">${esc(s)}</button>${ico('X', '移除', 'forgetFocus', s)}</div>`,
        )
        .join(''),
    '按此生成',
    (d) => {
      if (d.keep) remember('favorites', [...new Set([d.focus, ...saved])].slice(0, 12));
      perspective(d.focus);
    },
    { focus: '#f-focus' },
  );
}
function reportSettings() {
  modal(
    '项目实报',
    `<div class="stack">${btn('管理需求和关联', 'topics', '', 'Layers')}${btn('配置模型与自动更新', 'ai', '', 'Sparkles')}${btn('选择自定义关注点', 'custom', '', 'Lightbulb')}</div>` +
      heading('范围') +
      `<p class="hint">根据你可见的同一需求最近 36 条讨论、决定、验收、更正和已接下的任务生成。新一轮会参考上一轮共识。点时间回到原话。</p>`,
  );
}
function evidence() {
  modal(
    '进展依据',
    permitted()
      .slice()
      .reverse()
      .map((p) =>
        act(
          'listButton',
          label(p, 160),
          `${room(p.room).name} · ${person(p.author).name} · ${when(p.created)}`,
          'locate',
          p.id,
          'MessageSquareText',
        ),
      )
      .join('') || empty('暂无讨论'),
  );
}
async function briefHistory() {
  const history = await call('local.history', current());
  modal(
    '实报更新记录',
    history.history
      .map(
        (r, i) =>
          `<details class="history" ${i === 0 ? 'open' : ''}><summary>${esc(r.focus)} · ${when(r.updated)}　${esc(r.brief.headline)}</summary>${generated(r, true)}</details>`,
      )
      .join('') || empty('暂无可回看的实报', '每次 AI 更新后保留一版，可展开多个版本对照。'),
    '',
    null,
    { wide: true },
  );
}
const titles = {
  decision: '已决定',
  hypothesis: '待验证',
  baseline: '验收依据',
  verdict: '验收结果',
  correction: '更正',
};
function decisions() {
  const list = byTopic();
  const replaced = new Set(list.map((p) => p.meta.replaces).filter(Boolean));
  const currentDecisions = list.filter((p) => titles[p.kind] && !replaced.has(p.id)).reverse();
  const prior = topic().parent && topic(topic().parent);
  const base = prior
    ? byTopic(prior.id).filter((p) => ['decision', 'baseline', 'verdict'].includes(p.kind))
    : [];
  return (
    `<div class="spread"><h2>项目共识</h2>${act('owner') ? btn('记一条', 'decide', '', 'Plus', 'text') : ''}</div>` +
    (currentDecisions
      .map(
        (p) =>
          `<section class="box"><div class="spread">${tag(titles[p.kind], p.kind === 'hypothesis' ? 'risk' : '')}<small>${esc(person(p.author).name)} · ${when(p.created)}</small></div><div class="pre">${body(p.body)}</div><div class="row wrap">${btn('回到原话', 'locate', p.reply || p.id, 'ArrowUpRight', 'text mini')}${act('owner') && p.room === x.room && ['decision', 'baseline', 'hypothesis'].includes(p.kind) ? btn('修订', 'amend', p.id, 'Pencil', 'text mini') : ''}${p.meta.replaces ? btn('上个版本', 'locate', p.meta.replaces, 'History', 'text mini') : ''}</div></section>`,
      )
      .join('') ||
      empty('还没有共识', '项目负责人可以从消息或会议报告记录决定、假设与验收依据。', '', 'CheckCheck')) +
    (prior
      ? heading('上一轮 · ' + prior.title, btn('打开', 'openTopic', prior.id, 'History', 'text mini')) +
        base.map((p) => act('listButton', label(p, 120), titles[p.kind], 'locate', p.id)).join('')
      : '')
  );
}
function decide(id, edit = false, selection = '') {
  const p = findPost(id);
  const where = context(p);
  modal(
    edit ? '修订共识' : '记入共识',
    field(
      'kind',
      '类型',
      select(
        'kind',
        [
          ['decision', '已决定'],
          ['hypothesis', '待验证的假设'],
          ['baseline', '验收依据'],
        ],
        p?.kind,
        edit ? 'disabled' : '',
      ),
    ) +
      field(
        'body',
        '内容',
        area(
          'body',
          '说明采用的结论、理由或验收条件',
          selection || p?.body || p?.meta?.summary || '',
          'required rows="6" maxlength="8000"',
        ),
      ),
    '确认并发布',
    async (d) => {
      await mutate('decide', { ...where, ...d, kind: edit ? p.kind : d.kind, replaces: edit ? id : '' });
      act('panel', 'decisions');
    },
  );
}
acts({
  restoreBrief,
  clearBrief,
  scheduleBrief,
  perspective,
  custom,
  evidence,
  briefHistory,
  reportSettings,
  decide: (id) => decide(id),
  decideSelection: (id, text) => decide(id, false, text),
  amend: (id) => decide(id, true),
  regenerate: () => {
    scheduleBrief(true);
    paint();
  },
  pickFocus: (id) => {
    close();
    perspective(id);
  },
  forgetFocus: (id) => {
    remember(
      'favorites',
      local('favorites', []).filter((v) => v !== id),
    );
    custom();
  },
  sideContent: (tab) =>
    ({ report: board, assets: () => act('assets'), decisions, dev: () => act('dev') })[tab](),
});
