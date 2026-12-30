import {
  x,
  $,
  esc,
  btn,
  tag,
  empty,
  field,
  input,
  area,
  check,
  select,
  heading,
  modal,
  body,
  when,
  person,
  personLabel,
  findPost,
  member,
  topic,
  room,
  team,
  product,
  current,
  chosen,
  acts,
  act,
  call,
  mutate,
  go,
  random,
  context,
  busy,
  label,
  comma,
  formValue,
} from './core.js';

const stages = { open: '待受理', working: '处理中', retest: '待复测', closed: '已通过' };
const result = { open: '待处理', retest: '等待复测', pass: '本群已通过', fail: '已退回', watch: '协同跟进' };
const find = (id) => x.state.bugs.find((b) => b.id === +id);
const groups = () => x.state.bugs.filter((b) => b.team === x.team);
const products = () => [
  ...new Set([
    ...product().map((p) => p.name),
    ...groups()
      .map((b) => b.product)
      .filter(Boolean),
  ]),
];
const optionsList = (selected = '') =>
  field(
    'product',
    '负责产品',
    input('product', '待归类', selected, 'list="availableProducts" maxlength="90"') +
      `<datalist id="availableProducts">${products()
        .map((p) => `<option value="${esc(p)}"></option>`)
        .join('')}</datalist>`,
  );
const line = (b) =>
  act(
    'listButton',
    '#' + b.id + '　' + b.title,
    [b.product || '待归类', stages[b.state], b.owner ? personLabel(b.owner) : '待认领', b.version]
      .filter(Boolean)
      .join(' · '),
    'bug',
    b.id,
    'Bug',
  );
function bugs(value = '') {
  if (!team()) return act('newTeam');
  const sub = room()?.subscriptions.includes(value),
    can = value && topic()?.products.includes(value) && act('owner');
  const list = groups();
  const users = [...new Set(list.map((b) => b.owner).filter(Boolean))];
  const f = modal(
    'Bug 反馈',
    `<div class="spread"><span class="muted">${esc(team().name)} · ${list.length} 条可见问题</span>${room() ? btn('反馈 Bug', 'newBug', '', 'Plus', 'btn primary compact') : ''}</div><div class="twocol spaced">${select('product', [['', '全部产品'], ['?', '待归类'], ...products()], value)}${select('state', [['', '所有状态'], ...Object.entries(stages)])}${select('owner', [['', '全部负责人'], ['?', '未认领'], ...users.map((id) => [id, personLabel(id)])])}${input('q', '标题、版本或编号')}</div><div id="subArea"></div><div id="bugRows" class="spaced"></div>`,
    '',
    null,
    { wide: true },
  );
  function draw() {
    const d = formValue(f);
    const matches = list.filter(
      (b) =>
        (!d.product || (b.product || '?') === d.product) &&
        (!d.state || d.state === b.state) &&
        (!d.owner || d.owner === (b.owner || '?')) &&
        (!d.q || [b.title, b.version, '#' + b.id].join(' ').toLowerCase().includes(d.q.toLowerCase())),
    );
    $('#bugRows', f).innerHTML =
      matches.map(line).join('') ||
      empty('暂无匹配的问题', '可以从任意群的消息、截图或文件创建反馈。', '', 'Bug');
    $('#subArea', f).innerHTML =
      d.product && topic()?.products.includes(d.product) && act('owner')
        ? btn(
            room().subscriptions.includes(d.product) ? '取消本群订阅' : '允许将此产品问题摘要发到本群',
            'subscribe',
            d.product,
            'Inbox',
            'text spacedTop',
          )
        : '';
  }
  draw();
  f.oninput = draw;
}
function newBug(id = '') {
  const p = findPost(id);
  if (p && p.room !== x.room) go(p);
  const dest = context(p);
  const t = topic(dest.topic);
  const title = p ? (p.body || p.meta.title || '').slice(0, 250) : '';
  const guess =
    t.products.find(
      (s) =>
        title.toLowerCase().includes(s.toLowerCase()) ||
        (s.toLowerCase() === 'reachbuddy' && /\bRB\b/i.test(title)),
    ) || (t.products.length === 1 ? t.products[0] : '');
  const matches = groups().filter((b) => !['closed'].includes(b.state));
  const request = random();
  const f = modal(
    '反馈 Bug',
    `<p class="hint">${esc(room(dest.room).name)}${p ? ' · 原话和附件保留在来源群' : ''}</p>` +
      field(
        'title',
        '问题描述',
        area('title', '发生了什么，如何复现？', title, 'required rows="3" maxlength="250"'),
      ) +
      optionsList(guess) +
      `<div class="row">${x.state.ai.provider !== 'offline' ? btn('判断归属与相似问题', 'similar', '', 'Sparkles', 'text') : ''}</div><div id="bugSuggestion"></div>` +
      field(
        'bug',
        '已有相同问题？',
        select('bug', [[0, '创建新编号'], ...groups().map((b) => [b.id, '#' + b.id + ' · ' + b.title])]),
      ) +
      check('notify', '将标题、版本状态和复测说明同步给订阅该产品的群') +
      `<small>关联同一编号后，已有来源群将收到统一的标题与复测说明。</small>`,
    '提交反馈',
    async (d) => {
      const v = await mutate('bug', {
        ...d,
        ...dest,
        bug: +d.bug,
        notify: !!d.notify,
        request,
        products: t.products,
        repos: t.repos,
      });
      bug(v.bug);
    },
  );
  acts({
    similar: (_, b) =>
      busy(
        b,
        async () => {
          const title = f.elements.title.value.trim();
          if (!title) throw Error('请先填一条反馈。');
          const r = await call('local.similar', { ...dest, title });
          if (!f.isConnected || title !== f.elements.title.value.trim()) return;
          const found = matches.filter((b) => Array.isArray(r.matches) && r.matches.includes(b.id));
          $('#bugSuggestion', f).innerHTML =
            `<div class="box"><p>${esc(r.missing || '')}</p><div class="row wrap">${t.products.includes(r.product) ? btn('采用 ' + r.product, 'useProduct', r.product, 'Layers', 'chip') : ''}${found.map((b) => btn('关联 #' + b.id, 'useBug', b.id, 'Bug', 'chip')).join('')}</div></div>`;
        },
        '检索中…',
      ),
    useProduct: (v) => (f.elements.product.value = v),
    useBug: (v) => (f.elements.bug.value = v),
  });
}
function bug(id) {
  const b = find(id);
  if (!b) throw Error('此反馈已不可见。');
  const assigned = b.owner === member().id;
  const manager = assigned || b.author === member().id || team().owner === member().id;
  const source = b.sources.find((s) => s.room === x.room) || b.sources[0];
  const details = b.sources
    .map((s) => {
      const p = findPost(s.post);
      const verify = b.state === 'retest' && s.result === 'retest';
      return `<div class="box"><div class="spread"><b>${esc(room(s.room).name)}</b>${tag(result[s.result])}</div>${btn(label(p, 95), 'locate', s.post, 'ArrowUpRight', 'text spacedTop')}${s.note ? `<p class="hint">${esc(s.note)}</p>` : ''}<div class="row wrap spacedTop">${verify ? btn('验证通过', 'bugPass', s.room, 'CheckCheck') + btn('仍有问题', 'bugFail', s.room, 'RotateCcw') : ''}${s.result !== 'watch' && b.sources.length > 1 && (manager || s.reported === member().id) ? btn('拆分反馈', 'splitBug', s.post, '', 'text mini') : ''}</div></div>`;
    })
    .join('');
  const history = x.state.posts
    .filter((p) => p.room === source.room && p.meta.bug === b.id && !p.removed)
    .reverse();
  modal(
    'Bug #' + b.id,
    `<div class="spread">${tag(stages[b.state], b.state === 'closed' ? 'good' : 'risk')}<small>${esc(b.product || '待归类')} · ${esc(b.owner ? personLabel(b.owner) : '待认领')}</small></div><h2 class="spaced">${esc(b.title)}</h2><small>${esc([...b.detail.products, ...b.detail.repos].join(' · '))}</small>
    ${b.version ? `<blockquote>${esc(b.version)}　${esc(b.detail.commit)}<br>${body(b.fix)}</blockquote>` : ''}
    <div class="row wrap spaced">${!b.owner && b.state !== 'closed' ? btn('我来跟进', 'claimBug', b.id, 'UserRoundCheck', 'btn primary') : ''}${assigned && b.state !== 'closed' ? btn('提交修复', 'bugFix', b.id, 'Check', 'btn primary') : ''}${b.state === 'closed' ? btn('重新打开', 'reopenBug', b.id, 'RotateCcw') : ''}${btn('转入开发', 'develop', source.post, 'SquareTerminal')}${btn('开排查群', 'investigate', b.id, 'MessageSquarePlus')}${manager ? btn('调整归属', 'routeBug', b.id, 'Settings2', 'text') : ''}</div>${heading('我可见的反馈来源')}${details}${heading('处理记录')}${history.map((p) => act('listButton', label(p, 160), person(p.author).name + ' · ' + when(p.created), 'locate', p.id, 'History')).join('')}`,
    '',
    null,
    { wide: true, back: () => bugs(b.product) },
  );
  const update = async (action, details = {}) => {
    const result = await mutate('bugAction', { ...details, action, bug: b.id, updated: b.updated });
    if (action === 'investigate') go(result);
    else bug(result.bug);
  };
  const verify = (rid, pass) =>
    modal(
      (pass ? '验证通过' : '退回处理') + ' · ' + room(rid).name,
      field(
        'note',
        '本群复测结果',
        area('note', '验证了哪个场景、结果怎样？', '', 'required maxlength="2000"'),
      ),
      '确认复测',
      (d) => update(pass ? 'pass' : 'fail', { room: rid, note: d.note }),
    );
  acts({
    claimBug: () => update('claim'),
    routeBug: () =>
      modal(
        '调整归属',
        optionsList(b.product) +
          (b.detail.canEditLinks
            ? field('products', '涉及产品', input('products', '用逗号分隔', b.detail.products.join('，'))) +
              field('repos', '涉及仓库', input('repos', '用逗号分隔', b.detail.repos.join('，')))
            : ''),
        '保存',
        (d) =>
          update(
            'route',
            b.detail.canEditLinks
              ? { product: d.product, products: comma(d.products), repos: comma(d.repos) }
              : { product: d.product },
          ),
      ),
    bugFix: () =>
      modal(
        '提交修复',
        field('version', '复测版本', input('version', '版本或构建编号', '', 'required')) +
          field(
            'commit',
            '提交或合并请求',
            input('commit', '可选'),
            '仅「' + room(source.room).name + '」成员可见',
          ) +
          field(
            'fix',
            '发给所有来源群的复测说明',
            area('fix', '如何验证修复？', '', 'required maxlength="4000"'),
          ),
        '通知复测',
        (d) => update('fix', { ...d, room: source.room }),
      ),
    bugPass: (rid) => verify(rid, true),
    bugFail: (rid) => verify(rid, false),
    reopenBug: () =>
      modal(
        '重新打开',
        field(
          'note',
          '需要重新排查的原因',
          area('note', '例如，版本回滚后再次出现', '', 'required maxlength="500"'),
        ),
        '重新打开',
        (d) => update('reopen', d),
      ),
    splitBug: (pid) =>
      modal(
        '拆成独立问题',
        field('title', '新问题标题', input('title', '', label(findPost(pid), 160), 'required')),
        '拆分',
        (d) => update('split', { post: pid, title: d.title }),
      ),
    investigate: () =>
      modal(
        '新建排查群',
        `<p class="hint">新群将看到问题标题与复测说明。</p>` + act('peopleChecks', [], member().id),
        '创建',
        (_, f) => update('investigate', { people: chosen(f, 'people') }),
      ),
  });
}
acts({
  bugs,
  newBug,
  bug,
  bugLabel: (state) => stages[state],
  subscribe: async (product) => {
    await mutate('subscribe', { ...current(), product, enabled: !room().subscriptions.includes(product) });
    bugs(product);
  },
});
