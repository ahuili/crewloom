import {
  x,
  $,
  $$,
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
  message,
  guard,
  ask,
  copy,
  when,
  person,
  personLabel,
  member,
  topic,
  room,
  team,
  product,
  current,
  chosen,
  byRoom,
  byTopic,
  findPost,
  acts,
  act,
  call,
  mutate,
  refresh,
  go,
  label,
  comma,
} from './core.js';

const owner = () => room()?.owner === member().id || team()?.owner === member().id;
const listButton = (text, hint, action, id, glyph = 'MessageSquareText', selected = false) =>
  `<button type="button" class="row item full ${selected ? 'sel' : ''}" data-action="${action}" data-id="${esc(id)}">${icon(glyph, 17)}<div class="flex"><b>${esc(text)}</b>${hint ? `<small>${esc(hint)}</small>` : ''}</div>${icon(selected ? 'Check' : 'ChevronRight', 14)}</button>`;
const names = (kind, values = []) =>
  field(
    kind,
    kind === 'products' ? '关联产品' : '代码仓库',
    input(
      kind,
      kind === 'products' ? '例如 ReachBuddy，数据服务' : '例如 rb-web，insights-mcp',
      values.join('，'),
      `list="${kind}-list"`,
    ) +
      `<datalist id="${kind}-list">${product(kind)
        .map((p) => `<option value="${esc(p.name)}"></option>`)
        .join('')}</datalist>`,
    '可留空，用逗号分隔多个名称',
  );
const peopleChecks = (selected = [], exclude = '', key = 'people') =>
  `<div class="choices">${team()
    .members.filter((id) => id !== exclude)
    .map((id) => check(key, personLabel(id), selected.includes(id), id))
    .join('')}</div>`;
function teams() {
  modal(
    '我的团队',
    x.state.teams
      .map((t) =>
        listButton(t.name, t.members.length + ' 位成员', 'openTeam', t.id, 'UsersRound', x.team === t.id),
      )
      .join('') +
      `<div class="row wrap spaced">${btn('创建团队', 'newTeam', '', 'Plus')}${btn('接受邀请', 'join', '', 'UserPlus')}${btn('登录其他主机', 'logout', '', 'UserRound', 'text')}</div>`,
  );
}
function newTeam() {
  modal(
    '创建团队',
    field('name', '团队名称', input('name', '例如，产品研究组', '', 'required maxlength="60"')) +
      field('first', '第一个项目群', input('first', '项目讨论', '', 'maxlength="60"')),
    '创建团队',
    async (d) => go(await mutate('team', d)),
    { focus: '#f-name' },
  );
}
function join() {
  modal(
    '接受邀请',
    field('invite', '同事发来的邀请', area('invite', 'crewloom://join/…', '', 'required')),
    '加入团队',
    async (d) => go(await mutate('join', d)),
    { left: btn('切换主机', 'logout', '', 'UserRound', 'text') },
  );
}
function newRoom(mode = '') {
  if (!team()) return newTeam();
  const same = mode === 'related';
  modal(
    same ? '围绕这项需求另开群' : '新建项目群',
    field('name', '项目群名称', input('name', '例如，客户数据接入', '', 'required maxlength="60"')) +
      field(
        'goal',
        '想解决什么',
        area(
          'goal',
          '一句话就好，也可以直接进群聊。',
          same ? room()?.goal || '' : '',
          'rows="2" maxlength="1000"',
        ),
      ) +
      (same
        ? `<p class="hint">共用需求「${esc(topic().title)}」和产品、仓库关联。每个群保留自己的消息可见范围。</p>`
        : `<details><summary>关联产品和代码仓库</summary>${names('products')}${names('repos')}</details>`) +
      (team().members.length > 1
        ? heading('一起参与的同事') + peopleChecks(same ? room().members : [], member().id)
        : ''),
    '创建并进入',
    async (d, f) => {
      const links = same
        ? { link: x.topic, sourceRoom: x.room }
        : { products: comma(d.products), repos: comma(d.repos) };
      const loc = await mutate('room', { ...d, ...links, team: x.team, people: chosen(f, 'people') });
      go(loc, 'report');
    },
    { focus: '#f-name' },
  );
}
async function invite() {
  if (!team()) return newTeam();
  const r = await call('local.network');
  const allowed = x.state.rooms.filter(
    (t) => t.team === x.team && (t.owner === member().id || team().owner === member().id),
  );
  const open = !!r.peer.ip;
  const network = r.admin
    ? `<div class="box"><div class="spread"><div><b>${open ? '协作已开启' : '邀请其他电脑加入'}</b><small>${open ? esc(r.peer.ip) + ' · 请保持本机服务在线' : '选择同事也能访问的本机内网地址。'}</small></div>${open ? btn('关闭共享', 'network', 'disable', '', 'text') : ''}</div>${open ? '' : `<div class="row spaced">${select('ip', r.addresses.length ? r.addresses : ['未找到内网地址'])}${btn('开启协作', 'network', 'enable', '', 'btn', r.addresses.length ? '' : 'disabled')}</div>`}</div>`
    : '';
  if (!allowed.length && team().owner !== member().id)
    return modal('邀请同事', network + empty('请联系项目群负责人', '负责人可以邀请同事加入指定项目群。'));
  const outstanding = x.state.invites.filter((i) => i.team === x.team);
  modal(
    '邀请加入 ' + team().name,
    network +
      `<p class="hint">${open ? '同事在自己的 Mac 打开 Crewloom，在「接受邀请」粘贴邀请即可。' : '当前邀请仅适用于这台 Mac 上的另一个账号。'}每份邀请限一人，48 小时内有效。</p>` +
      heading('同时加入这些项目群') +
      allowed
        .map((g) => check('rooms', g.name + (g.id === x.room ? ' · 当前群' : ''), g.id === x.room, g.id))
        .join('') +
      (outstanding.length
        ? `<details class="spaced"><summary>${outstanding.length} 份未使用的邀请</summary>${outstanding
            .map(
              (i) =>
                `<div class="spread item"><span>${esc(
                  i.rooms
                    .map((id) => room(id)?.name)
                    .filter(Boolean)
                    .join('、') || '仅团队',
                )}<small>${when(i.expires)} 到期</small></span>${btn('撤销', 'revoke', i.hash, '', 'text')}</div>`,
            )
            .join('')}</details>`
        : ''),
    '生成一次性邀请',
    async (d, f) => {
      const token = await mutate('invite', { team: x.team, rooms: chosen(f, 'rooms') });
      modal(
        '邀请已生成',
        `<p class="hint">${open ? '在同一内网或虚拟组网中使用' : '仅当前 Mac 上的账号可以使用'} · ${when(token.expires)} 到期</p>${area('inviteToken', '', token.code, 'readonly rows="5"')}<div class="row spaced">${btn('复制邀请', 'copyInvite', '', 'Copy', 'btn primary')}${btn('再邀请一人', 'invite', '', 'UserPlus')}</div>`,
      );
    },
  );
}
function people() {
  if (!team()) return newTeam();
  const r = room();
  const admin = member().id === team().owner;
  const list = team()
    .members.map((id) => {
      const p = person(id);
      const present = r?.members.includes(id);
      return `<div class="item spread"><div class="row flex">${avatar(id)}<div class="flex"><h3>${esc(p.name)} ${admin && id === member().id ? tag('团队负责人') : id === r?.owner ? tag('群主') : ''} <small>${esc(p.role)}</small></h3><small>${icon('Bot', 14)} ${esc(p.bot)} · ${present ? (p.mode === 'off' || r.policies[id] === 'off' ? '暂停中' : p.mode === 'manual' || r.policies[id] === 'manual' ? '需本人确认' : '提问自动答') : '未进本群'}</small></div></div><div class="row">${present && p.mode !== 'off' && r.policies[id] !== 'off' ? btn('@ 搭档', 'mentionBot', id, '', 'text') : ''}${id === member().id ? ico('Settings2', '我的搭档', 'profile') : admin || (owner() && present) ? ico('Ellipsis', '成员管理', 'manageUser', id) : ''}</div></div>`;
    })
    .join('');
  modal(
    '成员与 Bot',
    `<div class="spread"><p class="hint">${esc(team().name)} · ${team().members.length} 人</p>${btn('邀请同事', 'invite', '', 'UserPlus')}</div>${list}<div class="row wrap spaced">${r && owner() ? btn('管理本群成员', 'roomSettings', '', 'UsersRound') : ''}${!admin ? btn('退出团队', 'leaveTeam', '', '', 'text') : ''}${r && r.owner !== member().id ? btn('退出项目群', 'leaveRoom', '', '', 'text') : ''}</div>`,
  );
}
function manageUser(id) {
  const admin = team().owner === member().id;
  modal(
    '管理 ' + personLabel(id),
    `<div class="stack">${owner() && room()?.members.includes(id) ? btn('转让项目群', 'handover', id, 'UserRoundCheck') : ''}${admin ? btn('转让团队', 'handoverTeam', id, 'UsersRound') + btn('移出团队', 'removeMember', id, 'Trash2', 'btn danger') : ''}</div>`,
  );
}
function roomSettings() {
  const r = room();
  if (!r) return;
  if (!owner())
    return modal(
      r.name,
      `<p class="para">${esc(r.goal || '暂无目标')}</p>${heading('群负责人')}<p>${esc(person(r.owner).name)}</p>${heading('会议录音')}<p>${r.recording === 'auto' ? '会议开始时录制' : '手动录制'} · 保存 ${r.keep} 天</p><div class="row spaced">${btn('成员与 Bot', 'people', '', 'UsersRound')}${btn('查看需求', 'topics', '', 'Layers')}</div>`,
    );
  modal(
    '项目群设置',
    field('name', '项目群名称', input('name', '', r.name, 'required maxlength="60"')) +
      field('goal', '项目目标', area('goal', '一句话说明目标', r.goal, 'rows="2" maxlength="1000"')) +
      heading('群成员', btn('邀请同事', 'invite', '', 'UserPlus', 'text')) +
      `<p class="hint">群主 ${esc(person(r.owner).name)} · 新成员能查看本群历史，受限查询仍按授权显示。</p>` +
      peopleChecks(r.members, r.owner) +
      `<div class="twocol">${field(
        'recording',
        '会议录音',
        select(
          'recording',
          [
            ['manual', '手动录制'],
            ['auto', '群会议开始时录制'],
          ],
          r.recording,
        ),
      )}${field('keep', '会议记录保留天数', input('keep', '', r.keep, 'type="number" min="1" max="3650" required'))}</div>` +
      `<p class="hint">自动录制在参会人知情同意且录制端允许麦克风后开始。到期清除录音、转写与会议报告。</p>`,
    '保存设置',
    async (d, f) => {
      await mutate('roomSettings', {
        ...d,
        room: r.id,
        keep: +d.keep,
        people: chosen(f, 'people'),
        previous: r.members,
      });
    },
  );
}
function profile() {
  const m = member();
  const r = room();
  const policy = [
    ['auto', '问答自动回复，做事由我确认'],
    ['manual', '全部先由我确认'],
    ['off', '暂停搭档'],
  ];
  modal(
    '我与我的搭档',
    `<div class="spread"><div class="row">${avatar(m.id)}<div><h3>${esc(m.login)}</h3><small>${esc(x.state.admin ? '本机团队管理员' : x.state.peer?.ip || '本机账号')}</small></div></div>${btn('退出登录', 'logout', '', 'UserRound', 'text')}</div>` +
      `<div class="twocol">${field('name', '显示姓名', input('name', '', m.name, 'required maxlength="36"'))}${field('role', '团队角色', input('role', '业务、研究、开发…', m.role, 'maxlength="32"'))}</div>` +
      field('bot', '搭档名字', input('bot', '同事可以 @ 它', m.bot, 'required maxlength="36"')) +
      field('mode', '默认响应', select('mode', policy, m.mode)) +
      (r
        ? field(
            'policy',
            '本群响应',
            select('policy', [['auto', '沿用默认'], ...policy.slice(1)], r.policies[m.id] || 'auto'),
            '本群可以进一步限制搭档的响应范围。',
          )
        : '') +
      `<div class="row wrap spaced">${btn('模型与 Agent', 'ai', '', 'Sparkles')}${btn('录音与转写', 'speechSettings', '', 'AudioLines')}${btn('我的连接', 'sources', '', 'FolderOpen')}${btn('本机记录', 'audit', '', 'History')}${btn('关于', 'about', '', 'CircleHelp', 'text')}</div>`,
    '保存',
    async (d) => {
      await call('profile', d);
      if (r) await call('policy', { room: r.id, mode: d.policy });
      await refresh(true);
    },
  );
}
function topics() {
  const r = room();
  if (!r) return;
  const alternatives = x.state.topics.filter((t) => t.team === x.team && !r.topics.includes(t.id));
  const links = x.state.rooms.filter((v) => v.topics.includes(x.topic));
  const list = r.topics
    .map((id) =>
      listButton(
        topic(id).title,
        topic(id).products.join(' · ') || '独立需求',
        'focusTopic',
        id,
        'Layers',
        id === x.topic,
      ),
    )
    .join('');
  modal(
    '需求与项目群',
    heading('本群需求', btn('新需求', 'changeTopic', 'new', 'Plus', 'text')) +
      list +
      `<div class="row spaced wrap">${owner() || topic().owner === member().id ? btn('修改关联', 'changeTopic', 'edit', 'Pencil') : ''}${btn('开下一轮', 'changeTopic', 'next', 'ArrowRight')}${owner() ? btn('整理讨论', 'movePosts', '', 'GitCompareArrows') : ''}</div>` +
      heading('共同推进「' + topic().title + '」', btn('另开项目群', 'newRoom', 'related', 'Plus', 'text')) +
      links
        .map((g) => listButton(g.name, g.goal, 'focusRelated', g.id, 'MessageSquareText', g === r))
        .join('') +
      (alternatives.length && owner()
        ? `<details class="spaced"><summary>关联已有需求</summary><p class="hint">只共享需求名称和产品、仓库关联。跨群实报按每人能看的消息生成。</p>${alternatives.map((t) => listButton(t.title, t.products.join(' · '), 'linkTopic', t.id, 'Plus')).join('')}</details>`
        : ''),
  );
}
function changeTopic(mode) {
  const t = topic();
  const edit = mode === 'edit',
    next = mode === 'next';
  modal(
    edit ? '调整当前需求' : next ? '开下一轮' : '新增需求',
    field(
      'title',
      '需求名称',
      input(
        'title',
        '希望实现什么',
        edit ? t.title : next ? t.title + ' · 后续迭代' : '',
        'required maxlength="100"',
      ),
    ) +
      names('products', edit || next ? t.products : []) +
      names('repos', edit || next ? t.repos : []) +
      (next ? `<p class="hint">实报和开发会带上你可见的上轮决定与验收依据。</p>` : ''),
    edit ? '保存关联' : '创建并切换',
    async (d) => {
      const result = await mutate(edit ? 'updateTopic' : 'topic', {
        ...current(),
        ...d,
        products: comma(d.products),
        repos: comma(d.repos),
        parent: next ? t.id : '',
        changed: t.changed,
      });
      go({ room: x.room, topic: result.topic }, 'report');
    },
    { focus: '#f-title' },
  );
}
function movePosts() {
  const r = room();
  if (r.topics.length < 2) return changeTopic('new');
  const posts = byRoom().filter((p) => p.topic === x.topic && !p.removed);
  const targets = r.topics.filter((id) => id !== x.topic).map((id) => [id, topic(id).title]);
  const body =
    field('topic', '目标需求', select('topic', targets)) +
    check('all', '选择当前加载的全部讨论') +
    posts.map((p) => check('posts', when(p.created) + '　' + label(p, 68), false, p.id)).join('');
  let version = '',
    sequence = 0;
  const form = modal(
    '将讨论归到另一项需求',
    body,
    '移动原消息',
    async (d, f) => {
      const selected = chosen(f, 'posts');
      if (!selected.length || !version) throw Error('请选择消息');
      const result = await mutate('move', { room: r.id, topic: d.topic, posts: selected, version });
      go({ room: r.id, topic: d.topic });
      message(`已移动 ${result.count} 条讨论与关联记录。`);
    },
    { left: '<small id="moveCount">回复、批注、版本和验收一同移动。</small>' },
  );
  const button = $('button[type=submit]', form);
  button.disabled = true;
  form.onchange = (e) =>
    guard(async () => {
      if (e.target === form.elements.all)
        $$('[name=posts]', form).forEach((v) => (v.checked = e.target.checked));
      const selected = chosen(form, 'posts');
      const key = ++sequence;
      const count = $('#moveCount', form);
      version = '';
      button.disabled = true;
      if (!selected.length) {
        count.textContent = '请选择消息。';
        return;
      }
      count.textContent = '正在核对关联记录…';
      const result = await call('movePlan', {
        room: r.id,
        topic: form.elements.topic.value,
        posts: selected,
      });
      if (key !== sequence || !form.isConnected) return;
      count.textContent = `共 ${result.count} 条，含 ${result.count - selected.length} 条关联记录。`;
      version = result.version;
      button.disabled = false;
    });
}
function portfolio(key = '') {
  const all = x.state.topics.filter((t) => t.team === x.team);
  const item = x.state.resources.find((r) => r.id === key);
  const shown = item ? all.filter((t) => t[item.kind].includes(item.name)) : all;
  const group = (kind, title) =>
    heading(title) +
    `<div class="row wrap">${
      product(kind)
        .map((p) =>
          btn(
            p.name + ' · ' + all.filter((t) => t[kind].includes(p.name)).length,
            'portfolio',
            p.id,
            kind === 'products' ? 'Layers' : 'GitCompareArrows',
            key === p.id ? 'chip sel' : 'chip',
          ),
        )
        .join('') || '<small>随需求关联</small>'
    }</div>`;
  const changes = shown
    .map((t) => {
      const groups = x.state.rooms.filter((g) => g.topics.includes(t.id));
      const receipts = byTopic(t.id).filter((p) =>
        ['receipt', 'delivery', 'verdict', 'baseline'].includes(p.kind),
      );
      const related = t.repos.filter((n) => all.some((other) => other !== t && other.repos.includes(n)));
      return `<section class="box">${listButton(t.title, t.products.join(' · ') || '独立需求', 'openTopic', t.id, 'Layers')}<div class="row wrap">${groups.map((g) => btn(g.name, 'selectGroup', g.id, 'MessageSquareText', 'chip', `data-topic="${t.id}"`)).join('')}</div><small>${esc(t.repos.join(' / ') || '未关联仓库')}</small>${related.length ? `<p class="hint warn">共同修改 ${esc(related.join('、'))}</p>` : ''}${receipts
        .slice(-4)
        .reverse()
        .map((p) =>
          listButton(
            p.meta.phase ||
              { review: '待验收', passed: '验收通过', returned: '退回修改' }[p.meta.status] ||
              label(p, 32),
            [p.meta.repo, p.meta.release, p.meta.environment, p.meta.commit?.slice(0, 10)]
              .filter(Boolean)
              .join(' · ') || label(p),
            'locate',
            p.id,
            'History',
          ),
        )
        .join('')}</section>`;
    })
    .join('');
  modal(
    item?.name || '产品与仓库',
    group('products', '产品') +
      group('repos', '代码仓库') +
      heading('可见的需求 · ' + shown.length, item ? btn('全部', 'portfolio', '', '', 'text') : '') +
      changes +
      (item?.kind === 'products' ? btn('查看相关反馈', 'bugs', item.name, 'Bug') : ''),
    '',
    null,
    { wide: true },
  );
}
function workbench() {
  const rooms = x.state.rooms.filter((r) => r.team === x.team);
  const roomName = (id) => room(id)?.name || '项目群';
  const jump = (title, hint, roomId, topicId, glyph = 'MessageSquareText', tab = 'report') =>
    '<button class="workbenchItem" type="button" data-action="selectGroup" data-id="' + esc(roomId) + '" data-topic="' + esc(topicId || '') + '" data-tab="' + esc(tab) + '">' + icon(glyph, 16) + '<span class="flex"><b>' + esc(title) + '</b><small>' + esc(hint) + '</small></span>' + icon('ChevronRight', 15) + '</button>';
  const jumpJob = (title, hint, job) =>
    '<button class="workbenchItem" type="button" data-action="workbenchJob" data-id="' + esc(job.id) + '">' + icon('SquareTerminal', 16) + '<span class="flex"><b>' + esc(title) + '</b><small>' + esc(hint) + '</small></span>' + icon('ChevronRight', 15) + '</button>';
  const latestAsset = (post) =>
    !post.meta.family ||
    !byRoom(post.room).some((other) => !other.removed && other.seq > post.seq && other.meta.family === post.meta.family);
  const pendingRequests = x.state.asks
    .filter((a) => a.owner === member().id && ['accepted', 'pending', 'answering', 'queued'].includes(a.state))
    .slice(0, 5)
    .map((a) => {
      const post = findPost(a.post);
      return post
        ? jump(
            a.state === 'pending' ? '等待你的确认' : a.state === 'accepted' ? '你已接下的工作' : '搭档正在处理',
            roomName(a.room) + ' · ' + label(post, 46),
            a.room,
            post.topic,
            a.state === 'pending' ? 'CircleHelp' : 'Bot',
          )
        : '';
    })
    .join('');
  const pendingJobs = x.private.jobs
    .filter((j) => j.state === 'done' && !j.published && rooms.some((r) => r.id === j.room) && j.engine !== 'builtin')
    .slice(0, 5)
    .map((j) => jumpJob('待发布开发交付', roomName(j.room) + ' · ' + j.title, j))
    .join('');
  const pendingDeliveries = rooms
    .flatMap((r) => byRoom(r.id).filter((p) => p.kind === 'delivery' && p.meta.status === 'review' && !p.meta.verdict && latestAsset(p)))
    .slice(-5)
    .map((p) => jump('待验收交付', roomName(p.room) + ' · ' + label(p, 50), p.room, p.topic, 'CheckCheck', 'dev'))
    .join('');
  const returned = rooms
    .flatMap((r) =>
      byRoom(r.id).filter(
        (p) =>
          p.kind === 'verdict' &&
          p.meta.status === 'returned' &&
          !byRoom(p.room).some((other) => other.seq > p.seq && other.kind === 'verdict' && other.reply === p.reply),
      ),
    )
    .slice(-5)
    .map((p) => jump('交付被退回', roomName(p.room) + ' · ' + label(p, 50), p.room, p.topic, 'RotateCcw', 'dev'))
    .join('');
  const retests = x.state.bugs
    .filter((b) => b.team === x.team && b.state === 'retest')
    .map((b) => {
      const source = b.sources.find((item) => item.result === 'retest');
      const post = source && findPost(source.post);
      return post ? jump('等待复测结果', roomName(post.room) + ' · #' + b.id + ' · ' + b.title, post.room, post.topic, 'Bug', 'dev') : '';
    })
    .join('');
  const pending = pendingRequests + pendingJobs + pendingDeliveries + returned + retests;
  const latest = rooms
    .flatMap((r) => byRoom(r.id).filter((p) => !p.removed).map((p) => ({ ...p, roomName: r.name })))
    .sort((a, b) => b.seq - a.seq)
    .slice(0, 5)
    .map((p) => jump(label(p, 54), p.roomName + ' · ' + when(p.created), p.room, p.topic, p.bot ? 'Bot' : 'MessageSquareText'))
    .join('');
  const risks = rooms
    .flatMap((r) => byRoom(r.id).filter((p) => !p.removed).map((p) => ({ ...p, roomName: r.name })))
    .filter((p) => /卡在|阻塞|风险|待确认|退回|失败/.test(p.body || ''))
    .sort((a, b) => b.seq - a.seq)
    .slice(0, 5)
    .map((p) => jump(label(p, 54), p.roomName + ' · 需要继续跟进', p.room, p.topic, 'CircleAlert'))
    .join('');
  const section = (title, text, content, glyph) =>
    '<section class="workbenchCard"><div class="workbenchHead">' + icon(glyph, 17) + '<div><h3>' + title + '</h3><p>' + text + '</p></div></div>' + (content || '<div class="workbenchEmpty">这里暂时没有需要处理的内容。</div>') + '</section>';
  modal(
    '工作台',
    '<p class="hint workbenchIntro">把多个项目群里需要你回到现场的工作放在一起。点击任意一项即可回到对应群聊和需求。</p><div class="workbenchGrid">' +
      section('待我决定', '把执行、交付、退回和复测集中到一处，逐项查看证据再拍板。', pending, 'Inbox') +
      section('风险与阻塞', '从近期群消息中识别需要继续追踪的事项。', risks, 'CircleAlert') +
      section('最近动态', '团队最新产生的讨论、成果和交付。', latest, 'History') +
      '</div>',
    '',
    null,
    { wide: true },
  );
}
function teamSearch() {
  const item = (title, hint, action, id, glyph) =>
    '<button class="workbenchItem" type="button" data-action="' + esc(action) + '" data-id="' + esc(id) + '">' + icon(glyph, 16) + '<span class="flex"><b>' + esc(title) + '</b><small>' + esc(hint) + '</small></span>' + icon('ChevronRight', 15) + '</button>';
  const form = modal(
    '搜索整个团队',
    input('query', '搜索消息、成果、录音原话或发言人', '', 'required maxlength="200"') + '<div id="teamMatches"></div>',
    '搜索',
    async (data) => {
      const result = await call('search', { team: x.team, query: data.query });
      if (!form.isConnected) return;
      const posts = result.posts.map((p) => item(label(p, 120), (room(p.room)?.name || '项目群') + ' · ' + person(p.author).name + ' · ' + when(p.created), 'locate', p.id, 'MessageSquareText'));
      const moments = result.moments.map((p) => item(p.body.slice(0, 120) || p.speaker, (room(p.room)?.name || '项目群') + ' · 会议 · ' + p.speaker + ' · ' + when(p.started), 'recordedWords', p.meeting + '.' + p.id, 'Headphones'));
      $('#teamMatches', form).innerHTML = posts.length || moments.length ? heading('消息与录音') + moments.concat(posts).join('') : empty('没有匹配的内容', '换一个关键词试试。');
      return false;
    },
    { focus: '#f-query', wide: true },
  );
  return form;
}
function openTopic(id) {
  const g =
    x.state.rooms.find((g) => g.id === x.room && g.topics.includes(id)) ||
    x.state.rooms.find((g) => g.topics.includes(id));
  if (g) go({ room: g.id, topic: id }, 'report');
}
acts({
  owner,
  teams,
  openTeam: (id) => go({ team: id, room: '' }),
  newTeam,
  join,
  newRoom,
  invite,
  copyInvite: () => copy($('#f-inviteToken').value),
  people,
  profile,
  roomSettings,
  manageUser,
  revoke: async (hash) => {
    await mutate('revokeInvite', { hash });
    return invite();
  },
  network: async (action) => {
    await call('local.network', { action, ip: $('#f-ip')?.value });
    await refresh(true);
    return invite();
  },
  handover: (user) =>
    ask('转让项目群', '将群管理权限交给 ' + personLabel(user) + '。', '确认转让', () =>
      mutate('transfer', { user, room: x.room }),
    ),
  handoverTeam: (user) =>
    ask('转让团队', '由 ' + personLabel(user) + ' 管理本团队。', '确认转让', () =>
      mutate('transfer', { user, team: x.team }),
    ),
  removeMember: (user) =>
    ask(
      '移出团队',
      personLabel(user) + ' 将失去所有项目群的访问权。',
      '移出',
      () => mutate('removeMember', { user, team: x.team }),
      { danger: true },
    ),
  leaveTeam: () => act('removeMember', member().id),
  leaveRoom: () =>
    ask('退出项目群', room().name, '退出', () => mutate('leaveRoom', { room: x.room }), { danger: true }),
  topics,
  changeTopic,
  movePosts,
  focusTopic: (id) => go({ room: x.room, topic: id }, 'report'),
  focusRelated: (rid) => go({ room: rid, topic: x.topic }, 'report'),
  linkTopic: async (id) => {
    const sourceRoom = x.state.rooms.find((r) => r.topics.includes(id)).id;
    const loc = await mutate('topic', { room: x.room, link: id, sourceRoom });
    go(loc, 'report');
  },
  portfolio,
  workbench,
  teamSearch,
  openTopic,
  selectGroup: (id, b) => go({ room: id, topic: b.dataset.topic }, b.dataset.tab || 'report'),
  workbenchJob: async (id) => {
    const job = x.private.jobs.find((item) => item.id === id);
    if (!job) throw Error('找不到这项本机交付。');
    go(job, 'dev');
    await act('job', id);
  },
  listButton,
  peopleChecks,
  about: () =>
    modal(
      'Crewloom · ' + x.boot.version,
      `<p>每个人带着自己的 AI，在同一个项目里共同交付。</p>${heading('本机听写')}<p class="hint">SenseVoiceSmall，作者为阿里巴巴集团 FunAudioLLM / FunASR 团队。使用 sherpa-onnx 转换的 INT8 版本和 3D-Speaker CAM++。</p><p><a href="https://huggingface.co/FunAudioLLM/SenseVoiceSmall" target="_blank">原始模型</a>　<a href="https://github.com/QwenAudio/SenseVoice/blob/main/MODEL_LICENSE.md" target="_blank">FunASR Model License v1.1</a></p>${heading('本机数据')}<p class="hint">团队数据、个人设置和开发会话分别保存在本机。离线原型的消息可选择性导入当前群。</p>${btn('导入原型记录', 'importLegacy', '', 'History')}`,
    ),
});
