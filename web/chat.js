import {
  x,
  $,
  esc,
  icon,
  btn,
  ico,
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
  message,
  guard,
  ask,
  body,
  fmt,
  when,
  person,
  personLabel,
  mentionLabel,
  findPost,
  member,
  topic,
  room,
  current,
  chosen,
  byRoom,
  acts,
  act,
  call,
  mutate,
  refresh,
  paint,
  go,
  random,
  local,
  remember,
  today,
  context,
  label,
} from './core.js';

const names = {
  doc: '成果',
  delivery: '交付',
  report: '会议报告',
  decision: '决定',
  hypothesis: '待验证',
  baseline: '验收依据',
  correction: '更正',
  comment: '批注',
  receipt: '仓库记录',
  verdict: '验收',
  observation: '进展',
  import: '引用',
  forward: '转发',
};
const stages = {
  queued: '等待搭档上线',
  answering: '正在查证',
  pending: '等本人确认',
  accepted: '已接下',
  cancelled: '已取消',
  declined: '已退回',
  published: '已回复',
};
const closed = ['published', 'declined', 'cancelled'];
let lastRead = {},
  sendLock = false,
  mentionItems = [],
  readTimer;
const key = () => x.room + '.' + x.topic;
function quote(p) {
  if (!p) return '';
  return `<button class="quoted" data-action="locate" data-id="${esc(p.id)}"><b>${esc(p.bot || person(p.author).name)}</b><span class="ell">${esc(label(p, 140))}</span></button>`;
}
const progressNames = {
  queued: '排队中',
  running: '开发中',
  done: '待发布',
  stopped: '已停止',
  error: '待处理',
  external: '已转出',
};
function requestRow(a) {
  if (closed.includes(a.state)) {
    if (a.kind !== 'task' || !a.result) return '';
    const result = findPost(a.result);
    if (result?.removed) return '';
    const name = a.state === 'published' ? (result?.kind === 'delivery' ? '查看交付' : '查看回复') : '已退回';
    return btn(
      person(a.owner).bot + ' · ' + name,
      'locate',
      a.result,
      'CornerDownRight',
      'text mini spacedTop',
    );
  }
  const owner = person(a.owner);
  const mine = a.owner === member().id;
  const pending = a.state === 'pending';
  let title = pending ? '待确认' : stages[a.state];
  const parts = a.parts || [];
  if (parts.length) {
    const ready = parts.filter((p) => p.state === 'done').length;
    if (ready === parts.length) title = '待发布';
    else if (parts.some((p) => p.state === 'running')) title = `已完成 ${ready}/${parts.length}`;
    else if (parts.some((p) => p.state === 'error' || p.state === 'stopped')) title = '待处理';
    else if (parts.some((p) => p.state === 'external')) title = '已转至 Orca';
  }
  const operations = mine
    ? btn(
        a.state === 'accepted' ? '继续处理' : pending ? '查看请求' : '本人接管',
        'request',
        a.id,
        '',
        'text mini',
      )
    : a.sender === member().id
      ? btn('取消请求', 'cancelRequest', a.id, '', 'text mini')
      : '';
  return `<div class="requestBlock ${mine && pending ? 'needsMe' : ''}"><div class="row wrap"><span class="botFace">${avatar(owner.id, true, true)}${avatar(owner.id, false, true)}</span><b class="ell">${esc(owner.bot)}</b><small>${esc(mine ? '我的搭档' : owner.name + ' 的搭档')}</small><span>${esc(title)}</span>${operations}</div>
    ${parts.length ? `<div class="row wrap workStages">${parts.map((p) => `<span class="stage ${esc(p.state)}"><i></i>${esc(p.name)} · ${esc(progressNames[p.state])}</span>`).join('')}</div>` : ''}</div>`;
}
function messageCard(p) {
  const id = p.id,
    meta = p.meta;
  if (p.removed) return `<div class="removed" id="p-${id}">此消息已撤回或受限</div>`;
  const owner = person(p.author);
  const sample = p.kind === 'import' && meta.from?.startsWith('示例 · ');
  const author = sample ? meta.from.split(' · ')[1] : p.bot || personLabel(p.author, room().members);
  const isAsset = ['doc', 'delivery', 'report', 'file'].includes(p.kind);
  const requests = x.state.asks.filter((a) => a.post === p.id);
  const refs = meta.refs?.filter((id) => findPost(id) && !findPost(id).removed) || [];
  const bug = x.state.bugs.find((b) => b.id === meta.bug || b.sources.some((s) => s.post === p.id));
  const suspected =
    !meta.restricted && !bug && /白屏|崩溃|错误|报错|没反应|异常|打不开|故障|\bbug\b/i.test(p.body);
  const badges =
    p.kind === 'verdict'
      ? tag(meta.status === 'passed' ? '验收通过' : '验收退回', meta.status === 'passed' ? 'good' : 'risk')
      : names[p.kind]
        ? tag(names[p.kind])
        : '';
  const showBody = !isAsset || p.kind === 'file';
  const face = sample
    ? '<span class="avatar tint' +
      ['周宁', '陈悦', '林沐', '方琪', '苏哲', '叶清'].indexOf(author) +
      '">' +
      esc(author.slice(0, 1)) +
      '</span>'
    : p.bot
      ? `<span class="botFace" title="${esc(owner.name)} 的搭档">${avatar(p.author, true)}${avatar(p.author, false, true)}</span>`
      : avatar(p.author);
  const visibility = sample
    ? esc(meta.from.split(' · ')[2] || '')
    : p.bot
      ? `${esc(owner.name)} 的搭档`
      : esc(owner.role);
  return `<article class="post row ${p.bot ? 'fromBot' : ''}" id="p-${id}">${face}<div class="flex content"><div class="spread postTop"><div class="row wrap"><b>${esc(author)}</b><small>${visibility}</small><time title="${esc(new Date(p.created).toLocaleString())}">${when(p.created)}</time>${sample ? tag('示例 · ' + owner.name + ' 导入') : badges}${meta.mentions?.includes(member().id) && p.author !== member().id ? tag('@ 我', 'good') : ''}${room().topics.length > 1 ? btn(topic(p.topic)?.title, 'openTopic', p.topic, '', 'topicTag') : ''}</div>
  <div class="row postTools">${ico('CornerDownRight', '回复', 'reply', id)}${!meta.restricted && p.kind !== 'forward' ? ico('Forward', '转发', 'forward', id) : ''}${!meta.restricted ? ico('SquareTerminal', '转入开发', 'develop', id) : ''}${ico('Ellipsis', '更多操作', 'postMenu', id)}</div></div>
  ${p.reply ? (findPost(p.reply) ? quote(findPost(p.reply)) : btn('查看所引消息', 'locate', p.reply, 'CornerDownRight', 'text mini')) : ''}
  ${meta.anchor ? `<small>批注于 ${esc(meta.anchor)}</small>` : ''}${meta.from && !sample ? `<small>${esc(meta.from)}</small>` : ''}
  ${showBody && p.body ? `<div class="msg">${body(p.body.slice(0, 2200))}${p.body.length > 2200 ? btn('展开全文', 'fullPost', id, '', 'text') : ''}</div>` : ''}
  ${p.kind === 'forward' ? `<div class="forwardQuote"><small>${icon('Forward', 14)} ${esc(meta.originRoom)} · ${esc(meta.by)} · ${when(meta.when)}</small><div class="msg">${body(meta.quote?.slice(0, 600))}</div>${meta.title || meta.file || meta.quote?.length > 600 ? act('assetCard', p) : ''}<div>${btn('查看来源', 'origin', id, 'ArrowUpRight', 'text mini')}</div></div>` : ''}
  ${isAsset ? act('assetCard', p) : ''}
  ${p.kind === 'verdict' && meta.status === 'returned' && findPost(p.reply)?.author === member().id && act('isLatest', findPost(p.reply)) ? btn('按退回意见继续', 'reviseVerdict', id, 'CornerDownRight', 'chip strong spacedTop') : ''}
  ${meta.basis ? `<div class="row wrap citation"><small>${icon(meta.restricted ? 'ShieldCheck' : 'BookOpen', 13)} ${esc(meta.basis)}</small>${refs.map((id) => btn(when(findPost(id).created), 'locate', id, 'ArrowUpRight', 'cite')).join('')}</div>` : ''}
  ${p.kind === 'receipt' ? `<small>${esc([meta.phase, meta.repo, meta.branch, meta.commit?.slice(0, 10), meta.release, meta.environment].filter(Boolean).join(' · '))}</small>` : ''}
  ${bug ? btn('#' + bug.id + ' · ' + act('bugLabel', bug.state), 'bug', bug.id, 'Bug', 'chip spacedTop') : suspected ? btn('记为 Bug', 'newBug', id, 'Bug', 'text mini spacedTop') : ''}
  ${requests.length ? `<div class="row wrap requestLinks">${requests.map(requestRow).join('')}</div>` : ''}
  </div></article>`;
}
function feed() {
  const all = byRoom(),
    rid = x.room;
  const posts = [...x.old.filter((p) => p.room === rid && !all.some((v) => v.id === p.id)), ...all].sort(
    (a, b) => a.seq - b.seq,
  );
  const visible = x.filter ? posts.filter((p) => p.topic === x.topic) : posts;
  let date = '';
  return `<div class="thread">${posts.length < room().count ? btn('加载更早的消息', 'older', '', 'History', 'historyBtn') : ''}${
    visible.length
      ? visible
          .map((p) => {
            const d = today(p.created),
              separator = date !== d && d !== today() ? `<div class="dateLine">${d}</div>` : '';
            date = d;
            return separator + messageCard(p);
          })
          .join('')
      : empty(
          x.filter ? '这项需求还没有讨论' : '从第一条消息开始',
          '把客户原话、会议摘录或资料直接发到群里。',
          `<div class="row wrap">${btn('邀请同事', 'invite', '', 'UserPlus')}${btn('发资料', 'chooseFile', '', 'Paperclip')}${btn('试一个案例', 'sample', '', 'Lightbulb', 'text')}</div>`,
          'MessageSquareText',
        )
  }</div>`;
}
function composer() {
  return `<div class="composeWrap"><div id="sending"></div><div class="editor"><div id="reply"></div><div id="mentions" hidden></div><textarea id="human" aria-label="群消息" placeholder="发消息、@ 搭档或拖入文件…" rows="2" maxlength="32000"></textarea><div class="spread"><div class="row tools">${ico('Paperclip', '添加资料', 'chooseFile')}${ico('AtSign', '提及成员或搭档', 'mention')}${ico('AudioLines', '群会议与录音', 'meeting')}<i class="divider"></i>${btn(member().bot, 'personal', '', 'Bot', 'plain ell')}${ico('Plus', '更多工作', 'composeActions')}</div><div class="row endSend"><span id="composeTopic"></span>${ico('ArrowUp', '发送消息', 'send')}</div></div></div></div>`;
}
function composeState() {
  if (!$('#human')) return;
  $('[data-action=personal]', $('#compose')).lastChild.textContent = member().bot;
  const activeKey = key();
  const box = $('#human');
  if (box.dataset.key !== activeKey) {
    box.dataset.key = activeKey;
    box.value = x.drafts[activeKey] ?? local('draft.' + activeKey, '');
    resize(box);
  }
  $('#reply').innerHTML =
    x.reply && findPost(x.reply)
      ? `<div class="spread">${quote(findPost(x.reply))}${ico('X', '取消引用', 'unreply')}</div>`
      : '';
  $('#composeTopic').innerHTML =
    room().topics.length > 1 ? btn(topic().title, 'topics', '', 'Layers', 'topicTag') : '';
  const out = local('outbox', []).filter((item) => item.room === x.room);
  $('#sending').innerHTML =
    x.uploads
      .filter((u) => u.room === x.room)
      .map(
        (u) =>
          `<div class="row upload"><span class="ell flex">${esc(u.name)}</span>${u.error ? btn('重试', 'retryUpload', u.id, 'RotateCcw', 'text mini') : `<small>${esc(u.progress)}</small>`}${ico('X', '取消', 'cancelUpload', u.id)}</div>`,
      )
      .join('') +
    out
      .map(
        (t) =>
          `<div class="row upload"><span class="ell flex">待重发 · ${esc(t.body)}</span>${btn('重试', 'retrySend', t.request, 'RotateCcw', 'text mini')}${ico('X', '移除', 'removeSend', t.request)}</div>`,
      )
      .join('');
  updateSend();
}
function updateSend() {
  const b = $('[data-action="send"]');
  if (b) b.disabled = sendLock || !$('#human').value.trim();
}
function resize(box) {
  box.style.height = 'auto';
  box.style.height = Math.min(170, Math.max(49, box.scrollHeight)) + 'px';
}
function bindComposer() {
  const box = $('#human');
  box.oninput = () => {
    x.drafts[key()] = box.value;
    remember('draft.' + key(), box.value);
    resize(box);
    suggest();
    updateSend();
  };
  box.onpaste = (e) => {
    if (e.clipboardData.files.length) {
      e.preventDefault();
      guard(() => act('upload', [...e.clipboardData.files]));
    }
  };
  box.onkeydown = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (!$('#mentions').hidden) {
      if (e.key === 'Escape') {
        e.preventDefault();
        $('#mentions').hidden = true;
        return;
      }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        x.mention =
          (x.mention + (e.key === 'ArrowDown' ? 1 : -1) + mentionItems.length) % mentionItems.length;
        drawMentions();
        return;
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault();
        selectMention(x.mention);
        return;
      }
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      guard(send);
    }
  };
  $('#feed').onscroll = () => {
    const el = $('#feed');
    if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 36) seen();
  };
}
function suggest() {
  const b = $('#human'),
    m = b.value.slice(0, b.selectionStart).match(/[@＠]([^\s@＠]*)$/);
  if (!m) {
    $('#mentions').hidden = true;
    return;
  }
  const r = room();
  mentionItems = r.members
    .flatMap((id) => {
      const u = person(id);
      const options = [{ id, value: mentionLabel(u), desc: u.role || '本人' }];
      if (u.mode !== 'off' && r.policies[id] !== 'off')
        options.unshift({ id, bot: true, value: mentionLabel(u, true), desc: u.name + ' 的搭档' });
      return options;
    })
    .filter((u) => (u.value + u.desc).toLowerCase().includes(m[1].toLowerCase()));
  x.mention = 0;
  drawMentions();
}
function drawMentions() {
  const list = $('#mentions');
  list.hidden = !mentionItems.length;
  list.innerHTML = mentionItems
    .map(
      (item, i) =>
        `<button type="button" class="row nav ${x.mention === i ? 'sel' : ''}" data-action="selectMention" data-id="${i}">${avatar(item.id, item.bot, true)}${esc(item.value)} <small>${esc(item.desc)}</small></button>`,
    )
    .join('');
  $('.sel', list)?.scrollIntoView({ block: 'nearest' });
}
function selectedPeople(text) {
  return local('mentions.' + key(), []).filter((entry) => text.includes('@' + entry.value));
}
function insert(name, replace = false, selected = null) {
  const b = $('#human');
  if (!b) return;
  const head = b.value.slice(0, b.selectionStart);
  const start = replace ? head.replace(/[@＠][^\s@＠]*$/, '') : head;
  const text = start + (start && !/\s$/.test(start) ? ' ' : '') + '@' + name + (name ? ' ' : '');
  b.value = text + b.value.slice(b.selectionEnd);
  if (selected) {
    const choices = selectedPeople(b.value).filter((entry) => entry.value !== name);
    choices.push({ value: name, identity: (selected.bot ? 'bot.' : 'person.') + selected.id });
    remember('mentions.' + key(), choices);
  }
  b.focus();
  b.setSelectionRange(text.length, text.length);
  b.oninput();
}
function selectMention(index) {
  const candidate = mentionItems[Number(index)];
  if (candidate) insert(candidate.value, true, candidate);
}
function reply(id) {
  const p = findPost(id);
  if (!p || p.removed) return message('找不到可引用的原话。');
  if (p.room !== x.room || p.topic !== x.topic) go(p);
  close();
  x.reply = id;
  composeState();
  $('#human').focus();
}
async function send() {
  if (sendLock) return;
  const b = $('#human'),
    text = b.value.trim();
  if (!text) return;
  const active = key();
  const payload = {
    ...current(),
    body: text,
    reply: x.reply,
    request: random(),
    selectedMentions: selectedPeople(text).map((item) => item.identity),
  };
  sendLock = true;
  updateSend();
  $('#mentions').hidden = true;
  try {
    await call('post', payload);
    if (b.value.trim() === text) remember('mentions.' + active, []);
    if (active === key() && text === b.value.trim()) {
      b.value = '';
      b.oninput();
      x.reply = '';
      x.scroll = true;
    } else if (active !== key() && x.drafts[active]?.trim() === text) {
      x.drafts[active] = '';
      remember('draft.' + active, '');
    }
    await refresh(true);
  } catch (e) {
    if (!e.status || e.status >= 500) {
      remember('outbox', [...local('outbox', []), payload]);
      if (b.value.trim() === text) {
        b.value = '';
        b.oninput();
      }
    }
    throw e;
  } finally {
    sendLock = false;
    if (x.state) composeState();
  }
}
function removeSend(id) {
  remember(
    'outbox',
    local('outbox', []).filter((item) => item.request !== id),
  );
  composeState();
}
async function retrySend(id) {
  const item = local('outbox', []).find((t) => t.request === id);
  await call('post', item);
  removeSend(id);
  await refresh(true);
}
function seen() {
  if (!room() || x.filter || document.hidden) return;
  const rid = x.room,
    last = byRoom().at(-1)?.seq;
  if (!last || last <= Math.max(room().seen, lastRead[rid] || 0)) return;
  clearTimeout(readTimer);
  readTimer = setTimeout(async () => {
    if (!room() || x.room !== rid) return;
    try {
      await call('seen', { room: rid, seq: last });
      lastRead[rid] = last;
      room(rid).seen = last;
    } catch {}
  }, 450);
}
async function older() {
  const rid = x.room;
  const posts = byRoom().sort((a, b) => b.seq - a.seq);
  const before = x.historyFrom || posts[Math.min(posts.length - 1, 149)]?.seq;
  const content = await call('history', { room: rid, before });
  if (!content.posts.length || x.room !== rid) return;
  const feed = $('#feed');
  const height = feed.scrollHeight;
  const offset = feed.scrollTop;
  x.historyFrom = content.posts[0].seq;
  const ids = new Set(x.old.map((p) => p.id));
  x.old.push(...content.posts.filter((p) => !ids.has(p.id)));
  paint();
  feed.scrollTop = offset + feed.scrollHeight - height;
}
async function locate(id) {
  const p = findPost(id) || (await call('get', { post: id }));
  if (p.removed) return message('此消息已撤回。');
  if (p.room !== x.room || p.topic !== x.topic) go(p);
  else close();
  if (!findPost(id)) x.old.push(p);
  if (innerWidth <= 980) x.panel = false;
  paint();
  const node = $('#p-' + id);
  if (node) {
    node.scrollIntoView({ block: 'center', behavior: 'smooth' });
    node.classList.remove('flash');
    requestAnimationFrame(() => node.classList.add('flash'));
  }
}
function postMenu(id) {
  const p = findPost(id);
  const me = p.author === member().id;
  const item = (title, fn, glyph) => btn(title, fn, id, glyph, 'menuItem');
  modal(
    '消息操作',
    `<p class="hint snippet">${esc(label(p, 140))}</p><div class="menuGrid">${item('回复', 'reply', 'CornerDownRight')}${p.meta.restricted ? '' : item('转入开发', 'develop', 'SquareTerminal')}${p.kind !== 'forward' && !p.meta.restricted ? item('转发', 'forward', 'Forward') : ''}${p.meta.restricted ? '' : item('反馈 Bug', 'newBug', 'Bug')}${item('补充更正', 'correct', 'Pencil')}${!p.meta.restricted ? item('形成文档', 'writeDoc', 'FilePlus2') : ''}${!p.meta.restricted && act('owner') ? item('记入共识', 'decide', 'CheckCheck') : ''}${item('请搭档处理', 'askWithSource', 'Bot')}${!p.meta.restricted ? item('存入资料仓库', 'exportGit', 'GitCompareArrows') + item('发到外部群', 'shareChannel', 'Send') : ''}${item('查看全文', 'fullPost', 'FileText')}${(me || act('owner')) && !['bug', 'report', 'verdict'].includes(p.kind) ? item('撤回', 'retract', 'RotateCcw') : ''}</div>`,
  );
}
function forward(id) {
  const p = findPost(id);
  if (!p || p.meta.restricted || p.kind === 'forward') return message('请从可共享的原件转发。');
  const targets = x.state.rooms.filter((r) => r.team === x.team && r.id !== p.room);
  if (!targets.length)
    return modal(
      '转发',
      empty('还没有其他项目群', '在同一团队内新建群后即可转发。', btn('新建项目群', 'newRoom', '', 'Plus')),
    );
  const checks = targets
    .map(
      (r) =>
        `<section class="target">${check('rooms', r.name + ' · ' + r.members.length + ' 人', false, r.id)}<small>${esc(r.members.map((id) => person(id).name).join('、'))}</small>${
          r.topics.length > 1
            ? select(
                't' + r.id,
                r.topics.map((id) => [id, topic(id).title]),
                p.topic,
              )
            : ''
        }</section>`,
    )
    .join('');
  const request = random();
  modal(
    '转发到项目群',
    `<blockquote>${esc(label(p, 160))} ${p.meta.version ? ' · v' + p.meta.version : ''}</blockquote><p class="hint">所选群成员能查看这条消息和本版附件。原件撤回时引用同步消失。</p>${checks}${field('body', '附言', area('body', '可以留空', '', 'rows="2"'))}`,
    '转发',
    async (d, f) => {
      const ids = chosen(f, 'rooms');
      if (!ids.length) throw Error('请先选择项目群。');
      await mutate('forward', {
        post: id,
        request,
        body: d.body,
        targets: ids.map((roomId) => ({ room: roomId, topic: d['t' + roomId] || room(roomId).topics[0] })),
      });
      close();
      message('已转发至 ' + ids.length + ' 个群');
    },
    { posts: [id] },
  );
}
function search() {
  const rid = x.room;
  const f = modal(
    '搜索本群',
    input('query', '搜索消息、成果、录音原话或发言人', '', 'required maxlength="200"') +
      `<div id="matches"></div>`,
    '搜索',
    async (d) => {
      const res = await call('search', { room: rid, query: d.query });
      if (!f.isConnected) return;
      const posts = res.posts.map((p) =>
        act(
          'listButton',
          label(p, 120),
          person(p.author).name + ' · ' + when(p.created),
          'locate',
          p.id,
          'MessageSquareText',
        ),
      );
      const moments = res.moments.map((p) =>
        act(
          'listButton',
          p.body.slice(0, 120) || p.speaker,
          `${p.speaker} · ${when(p.started)} · ${fmt(p.offset)}`,
          'recordedWords',
          p.meeting + '.' + p.id,
          p.duration ? 'Headphones' : 'AudioLines',
        ),
      );
      const section = (title, list) => (list.length ? heading(title) + list.join('') : '');
      $('#matches', f).innerHTML =
        section('录音与发言', moments) + section('消息与成果', posts) || empty('没有匹配的消息或发言');
      return false;
    },
    { focus: '#f-query' },
  );
  return f;
}
const sample = () =>
  ask(
    '创建一个独立的项目群',
    '用 5 条标有「示例」的讨论体验门店接入。案例仅对你可见，可自行邀请同事。',
    '创建案例',
    async () => {
      const target = await call('room', {
        team: x.team,
        name: '客户数据接入',
        title: '客户数据接入 ReachBuddy',
        goal: '让研究员在 ReachBuddy 里按门店查询客户数据，并能核对来源。',
        products: ['ReachBuddy', '数据服务'],
        repos: ['customer-etl', 'insights-mcp', 'rb-web'],
      });
      for (const [name, body] of [
        ['陈悦 · 业务', '客户原话：“我们想直接在 RB 里按门店看订单，最好能对上原始报表。”'],
        ['叶清 · 研究', 'Hologres 的脱敏样本已核对通过，门店和订单两张表都能用了。'],
        ['周宁 · 开发', 'MCP 接口联调卡在门店编码，客户表和样本里的字段名不一致。下一步我来确认字段映射。'],
        ['林沐 · 产品', 'RB 查询页正在接入筛选条件，先用样本演示。'],
        ['方琪 · 测试', '等接口联通后，我来核对 3 家门店的订单数。'],
      ])
        await call('post', { ...target, kind: 'import', from: '示例 · ' + name, body });
      await refresh(true);
      go(target, 'report');
    },
  );
acts({
  feed,
  composer,
  bindComposer,
  composeState,
  seen,
  send,
  removeSend,
  retrySend,
  reply,
  unreply: () => {
    x.reply = '';
    composeState();
  },
  older,
  locate,
  search,
  postMenu,
  forward,
  sample,
  mention: () => insert(''),
  selectMention,
  mentionBot: (id) => {
    close();
    insert(mentionLabel(person(id), true), false, { id, bot: true });
  },
  askWithSource: (id) => {
    reply(id);
    insert('');
  },
  fullPost: (id) => {
    const p = findPost(id);
    modal(p.meta.title || '消息全文', `<div class="pre">${body(p.body || p.meta.quote)}</div>`, '', null, {
      posts: [id],
    });
  },
  retract: (id) =>
    ask('撤回消息', '消息及其转发引用将一并撤回。', '撤回', () => mutate('retract', { post: id }), {
      danger: true,
    }),
  origin: async (id) => {
    const p = findPost(id);
    try {
      await locate(p.meta.origin);
    } catch {
      modal(
        '转发原文',
        `<p class="hint">${esc(p.meta.originRoom)} · ${esc(p.meta.by)} · 仅可查看所转发的版本</p><div class="pre">${body(p.meta.quote)}</div>`,
        '',
        null,
        { posts: [id] },
      );
    }
  },
  correct: (id) =>
    modal(
      '补充更正',
      quote(findPost(id)) + area('body', '说明需要更正的地方', '', 'required'),
      '发到群里',
      (d) => mutate('post', { ...context(findPost(id)), body: d.body, kind: 'correction' }),
    ),
  composeActions: () =>
    modal(
      '在项目群工作',
      `<div class="menuGrid">${[
        ['发资料', 'chooseFile', 'Paperclip'],
        ['写文档', 'writeDoc', 'FilePlus2'],
        ['转入开发', 'develop', 'SquareTerminal'],
        ['回传变更', 'delivery', 'GitCompareArrows'],
        ['反馈 Bug', 'newBug', 'Bug'],
        ['新需求', 'changeTopic', 'Plus'],
        ['会议与录音', 'meeting', 'AudioLines'],
        ['关联资料', 'sources', 'FolderOpen'],
        ['导入原型记录', 'importLegacy', 'History'],
        ['体验案例', 'sample', 'Lightbulb'],
      ]
        .map(([t, a, i]) => btn(t, a, '', i, 'menuItem'))
        .join('')}</div>`,
    ),
  clearChat: () => {
    lastRead = {};
    mentionItems = [];
    clearTimeout(readTimer);
  },
});
