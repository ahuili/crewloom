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
  close,
  message,
  guard,
  person,
  member,
  topic,
  room,
  team,
  byRoom,
  acts,
  act,
  call,
  refresh,
  paint,
  go,
  local,
  remember,
  busy,
  label,
  formValue,
} from './core.js';
import './workspace.js';
import './chat.js';
import './board.js';
import './files.js';
import './tools.js';
import './jobs.js';
import './meet.js';
import './feedback.js';
import './channels.js';
const mark = `<span class="loom" aria-label="Crewloom"><i></i><i></i><i></i></span>`;
const brand = `${mark}<div class="flex"><strong>Crewloom</strong><small class="ell">`;
const engines = {
  codex: 'Codex',
  claude: 'Claude Code',
  agy: 'Antigravity',
  workbuddy: 'WorkBuddy',
  orca: 'Orca',
  builtin: '内置 Agent',
  deepseek: 'DeepSeek Harness',
};
let accountType = '',
  mounted = '',
  priorFeed = '',
  priorRail = '',
  syncing = false,
  lastLocal = 0,
  viewSeq = 0;
function welcome(view = 'register') {
  const join = view === 'join',
    login = view === 'login';
  const peers = x.boot.peers || [];
  const invited = join || accountType === 'invite';
  const create = !login && !join;
  const known = localStorage.getItem('crewloom.lastLogin') || '';
  const host = localStorage.getItem('crewloom.lastHost') || '';
  const needSignIn = login || (join && accountType === 'known');
  const agents = x.boot.agents || [];
  const runnableAgents = agents.filter((agent) => agent.runnable);
  const defaultEngine = runnableAgents.find((agent) => agent.id === 'codex')?.id || runnableAgents[0]?.id || '';
  const agentSummary = agents
    .map((agent) => agent.label + (agent.runnable ? ' · 可直接使用' : ' · 已安装桌面应用'))
    .join('，');
  $('#app').innerHTML =
    `<main class="welcome"><div class="onboard"><section class="welcomeArt"><div class="row wordmark">${mark}<strong>Crewloom</strong></div>
    <div class="artBody"><h1>从一句客户原话，<br>到团队交付。</h1>
    <div class="sample"><div class="spread"><b>${icon('MessageSquareText')} 客户数据接入</b><small>示例</small></div>
    <div class="sampleLine row"><span class="avatar tint1">陈</span><div><h3>陈悦 <small>业务</small></h3>客户希望能按门店核对订单。</div></div>
    <div class="sampleLine row"><span class="avatar robot">${icon('Bot', 18)}</span><div><h3>阿拓 <small>周宁的搭档</small></h3>3 家样本中有 1 家退款金额不符。</div></div>
    <section class="miniBrief"><b>${icon('Sparkles')} 项目实报</b><p>联调通过，仍需核对退款口径</p><small>${icon('SquareTerminal', 14)} 转入 ${esc(engines[defaultEngine] || '本机 Agent')}　 ${icon('ArrowRight', 12)}　发回群里验收</small></section></div></div>
    <small class="credits">Crewloom for Mac　${esc(x.boot.version || '')}</small></section>
    <section class="welcomeForm"><div class="row wordmark mobile">${mark}<strong>Crewloom</strong></div><div class="toggle">${[
      ['register', '创建团队'],
      ['join', '接受邀请'],
      ['login', '登录'],
    ]
      .map(([id, n]) => btn(n, 'welcome', id, '', view === id ? 'selected' : ''))
      .join('')}</div>
    <h2>${create ? '创建你的团队' : join ? '和同事一起工作' : '欢迎回来'}</h2>
    <form id="signup">
    ${invited ? field('invite', '团队邀请', area('invite', '粘贴同事发来的 crewloom:// 邀请', '', 'required rows="2"')) : ''}
    ${join ? `<div class="row">${btn(needSignIn ? '使用新账号加入' : '我在这台团队主机上已有账号', 'switchJoin', '', '', 'text')}</div>` : ''}
    ${login && !invited && peers.length ? field('pin', '团队主机', select('pin', [['', '这台 Mac'], ...peers.map((p) => [p.pin, p.ip])], host)) : ''}
    ${create ? field('team', '团队名称', input('team', '例如，客户洞察组', '', 'required maxlength="60" autofocus')) : ''}
    ${!needSignIn ? `<div class="twocol">${field('name', '你的姓名', input('name', '怎么称呼你', '', 'required maxlength="32" autocomplete="name"'))}${field('bot', '搭档名字', input('bot', '默认用姓名 + 助手', '', 'maxlength="36"'))}</div>` : ''}
    ${field('login', '登录账号', input('login', '可用中文、英文或邮箱', needSignIn ? known : '', 'required minlength="2" maxlength="80" autocomplete="username"'))}
    ${field('password', '密码', input('password', '至少 8 位', '', 'type="password" required minlength="8" autocomplete="' + (needSignIn ? 'current-password' : 'new-password') + '"'))}
    ${create && runnableAgents.length ? field('engine', '默认开发 Agent', select('engine', runnableAgents.map((agent) => [agent.id, agent.label]), defaultEngine), agentSummary) : ''}
    ${create && agents.some((agent) => agent.runnable && agent.canAnswer) ? check('auto', '启用所选 Agent 自动整理群资料、生成实报和答疑', false) : ''}
    ${create && !runnableAgents.length ? '<p class="help">暂未检测到可直接运行的本机 Agent。创建后可以在设置里接入兼容接口，或安装本机 Agent。</p>' : ''}
    <div id="signError" role="alert"></div>
    <button type="submit" class="btn primary full">${join ? '加入团队' : login ? '登录' : '创建并进入项目群'}${icon('ArrowRight')}</button>
    </form><p class="help">${create ? '这台 Mac 将保存团队数据。邀请同事时可以开启局域网协作。' : join ? '邀请将连接到同事的团队主机，你的搭档和私人资料留在本机。' : '登录注册时使用的团队主机。'}</p>
    </section></div></main>`;
  if (!needSignIn)
    $('#f-name').onchange = (e) => {
      if (!$('#f-login').value && e.target.value.length >= 2)
        $('#f-login').value = e.target.value.trim().replaceAll(' ', '');
    };
  $('#signup').onsubmit = async (event) => {
    event.preventDefault();
    const form = event.target,
      data = formValue(form);
    $('#signError').textContent = '';
    try {
      await busy(
        $('[type="submit"]', form),
        async () => {
          const auth = await call(needSignIn ? 'login' : 'register', { ...data, offline: !data.auto });
          localStorage.setItem('crewloom.lastLogin', auth.user.login);
          await refresh(true);
          localStorage.setItem('crewloom.lastHost', !x.state.admin ? x.state.peer?.pin || '' : '');
          if (auth.location?.team) go(auth.location);
          await loadPersonal();
        },
        '连接中…',
      );
    } catch (e) {
      if ($('#signError')) $('#signError').textContent = e.message;
      else message(e.message);
    }
  };
}
function reset() {
  close();
  x.state = null;
  x.team = '';
  x.room = '';
  x.topic = '';
  x.reply = '';
  x.old = [];
  x.historyFrom = 0;
  x.drafts = {};
  x.brief = null;
  x.pending = false;
  x.uploads = [];
  x.meeting = null;
  x.private = { sources: [], jobs: [], rules: [], log: [], usage: [], channels: [], computer: [] };
  mounted = '';
  lastLocal = 0;
  act('clearAccess');
  accountType = '';
  welcome('login');
}
async function loadPersonal() {
  const n = ++viewSeq;
  if (!x.state) return;
  const p = await call('local.personal');
  if (n !== viewSeq || !x.state) return;
  lastLocal = Date.now();
  const changed = JSON.stringify(x.private) !== JSON.stringify(p);
  x.private = p;
  if (changed) paint();
  return p;
}
function nav() {
  const queues = x.state.asks.filter(
    (a) => a.owner === member().id && ['accepted', 'pending', 'answering', 'queued'].includes(a.state),
  );
  const unread =
    queues.filter((a) => a.state === 'accepted' || a.state === 'pending').length +
    x.private.jobs.filter((j) => !j.ask && !j.published && j.state === 'done').length;
  const all = x.state.rooms.filter((r) => r.team === x.team);
  const projects = all
    .map((r) => {
      const posts = byRoom(r.id).filter((p) => !p.removed);
      const last = posts.at(-1);
      const unseen = posts.filter((p) => p.seq > r.seen && p.author !== member().id);
      const count = unseen.length;
      const mentioned = unseen.some((p) => p.meta.mentions?.includes(member().id));
      const active = x.state.meetings.some((m) => !m.ended && m.room === r.id);
      return `<button class="nav project ${r.id === x.room ? 'sel' : ''}" data-action="openRoom" data-id="${r.id}">${icon(active ? 'AudioLines' : 'MessageSquareText', 16)}<span class="flex"><b class="ell">${esc(r.name)}</b><small class="ell">${active ? '会议进行中' : last ? esc(label(last, 36)) : esc(r.goal || '还没有消息')}</small></span>${count && r.id !== x.room ? `<i class="count">${mentioned ? '@' : count}</i>` : ''}</button>`;
    })
    .join('');
  return `<button class="brand row full" data-action="teams">${brand}${esc(team()?.name || '我的团队')}</small></div>${icon('ChevronsUpDown')}</button>
  <div class="shortcuts"><button class="nav ${unread ? 'needsAction' : ''}" data-action="inbox">${icon('Inbox', 17)}<span class="flex">等我确认</span>${unread ? `<i class="count">${unread}</i>` : ''}</button>
  ${btn('工作台', 'workbench', '', 'ListTodo', 'nav')}
  ${btn('搜索', 'teamSearch', '', 'Search', 'nav')}
  ${btn('成员与 Bot', 'people', '', 'UsersRound', 'nav')}${btn('我的连接', 'sources', '', 'FolderOpen', 'nav')}${btn('产品与仓库', 'portfolio', '', 'Layers', 'nav')}${btn('Bug 反馈', 'bugs', '', 'Bug', 'nav')}</div>
  <div class="spread groupHead"><span>项目群</span>${ico('Plus', '新建项目群', 'newRoom')}</div><div class="projects">${projects || btn('新建项目群', 'newRoom', '', 'Plus', 'nav')}</div>
  ${x.offline ? tag('连接已中断 · 正在重连', 'risk') : ''}
  <button class="nav invite" data-action="invite">${icon('UserPlus')}邀请同事</button>
  <button class="who row" data-action="profile">${avatar(member().id)}<span class="flex"><b class="ell">${esc(member().name)} <small>${esc(member().role)}</small></b><small class="ell">${esc(member().bot)} · ${member().mode === 'off' ? '已暂停' : member().mode === 'manual' ? '先确认' : '我的搭档'}</small></span>${icon('Settings2')}</button>`;
}
function presence(r) {
  const inRoom = r.members.map((id) => person(id));
  const bots = inRoom.filter((p) => p.mode !== 'off' && r.policies[p.id] !== 'off');
  const active = x.state.asks.filter(
    (a) => a.room === r.id && ['queued', 'answering', 'pending', 'accepted'].includes(a.state),
  );
  const title = active.length
    ? active
        .map(
          (a) =>
            `${person(a.owner).bot} · ${a.state === 'accepted' ? '已接下' : a.state === 'pending' ? '待确认' : '答疑中'}`,
        )
        .join('，')
    : '查看群成员与搭档';
  return `<button class="row faces" title="${esc(title)}" data-action="people">${r.members
    .slice(0, 3)
    .map((id) => avatar(id, false, true))
    .join(
      '',
    )}<small>${r.members.length} 人</small><span class="botCount ${active.length ? 'active' : ''}">${icon('Bot', 15)}${bots.length}</span></button>`;
}
function header() {
  const r = room();
  return `<div class="top spread"><div class="row flex">${ico('PanelLeft', '切换团队和群', 'nav', '', 'data-mobile="true"')}<button class="title ell" data-action="roomSettings">${esc(r.name)}</button>${ico('ChevronDown', '项目群设置', 'roomSettings')}</div>
  <div class="row headActions">${presence(r)}${ico('Search', '搜索群消息', 'search')}${ico('AudioLines', '群会议与录音', 'meeting')}${ico('Bug', '反馈 Bug', 'newBug')}
  ${btn('实报', 'panel', 'report', 'PanelRight', 'btn compact panelOpen')}</div></div>
  <div class="context row"><button class="row flex" data-action="topics">${icon('Pin', 14)}<span class="ell">${esc(r.goal || topic()?.title || r.name)}</span></button>
   ${r.topics.length > 1 ? btn(x.filter ? '仅此需求' : '全部消息', 'filter', '', '', 'text mini') : ''}
   <button class="row topicSelect" data-action="topics"><span class="ell">${esc(r.topics.length > 1 ? topic()?.title : r.topics.length + ' 项需求')}</span>${icon('ChevronDown', 13)}</button></div>`;
}
function rail() {
  const tabs = [
    ['report', '项目实报'],
    ['assets', '成果库'],
    ['decisions', '共识'],
    ['dev', '开发'],
  ];
  const number = act('assetCount');
  return `<div class="top spread"><div class="tabs">${tabs.map(([id, t]) => `<button class="${id === x.tab ? 'sel' : ''}" data-action="panel" data-id="${id}">${id === 'report' ? icon('Sparkles', 15) : ''}${t}${id === 'assets' && number ? `<span>${number}</span>` : ''}</button>`).join('')}</div><div class="row tools">${ico(x.wide ? 'PanelLeftOpen' : 'PanelLeftClose', x.wide ? '恢复宽度' : '加宽侧栏', 'widen')}${ico('X', '收起侧栏', 'hidePanel')}</div></div><div class="railContent">${act('sideContent', x.tab)}</div>`;
}
function updateHTML(el, content) {
  if (el._last !== content) {
    el.innerHTML = content;
    el._last = content;
  }
}
function render() {
  if (!x.state) return;
  const key = [x.state.scope, x.team, x.room].join(':');
  const init = mounted !== key;
  if (init) {
    mounted = key;
    priorFeed = '';
    priorRail = '';
    x.scroll = true;
    $('#app').innerHTML =
      `<main id="desk"><nav></nav><button class="shade" data-action="away" aria-label="收起"></button>${room() ? `<section class="chat"><header></header><div id="liveBar"></div><div id="feed" role="log"></div><div id="compose">${act('composer')}</div></section><aside></aside>` : `<section class="alone">${btn('菜单', 'nav', '', 'PanelLeft', 'text')}${empty(team() ? '你还没有加入项目群' : '开始一次协作', '', btn(team() ? '新建项目群' : '创建团队', team() ? 'newRoom' : 'newTeam', '', 'Plus', 'btn primary') + btn('接受邀请', 'join', '', 'UserPlus'), 'UsersRound')}</section>`}</main>`;
    if (room()) act('bindComposer');
  }
  $('#desk').className = [x.panel ? 'panel' : '', x.wide ? 'wide' : '', x.nav ? 'reveal' : ''].join(' ');
  const menu = $('nav');
  const prev = $('.projects', menu)?.scrollTop || 0;
  updateHTML(menu, nav());
  $('.projects', menu).scrollTop = prev;
  if (!room()) return;
  updateHTML($('header'), header());
  updateHTML($('#liveBar'), act('liveBar'));
  const feed = $('#feed');
  const scroll = x.scroll || feed.scrollHeight - feed.scrollTop - feed.clientHeight < 64;
  const stream = act('feed');
  if (stream !== priorFeed) {
    const old = feed.scrollTop;
    priorFeed = stream;
    feed.innerHTML = stream;
    feed.scrollTop = old;
  }
  if (scroll) feed.scrollTop = feed.scrollHeight;
  x.scroll = false;
  act('composeState');
  if (x.panel) {
    if (x.tab === 'report') act('scheduleBrief');
    const content = rail();
    if (content !== priorRail) {
      const at = $('.railContent')?.scrollTop || 0;
      const filter = x.tab === 'assets' ? act('assetFilter') : null;
      priorRail = content;
      $('aside').innerHTML = content;
      if (x.tab === 'assets') act('bindAssets', filter);
      $('.railContent').scrollTop = at;
    }
  }
  if (document.visibilityState === 'visible' && feed.scrollHeight - feed.scrollTop - feed.clientHeight < 64)
    act('seen');
}
function restore() {
  x.focus = local('focus.' + x.topic, '全局');
  x.wide = local('wide', false);
  act('restoreBrief');
}
function panel(tab) {
  x.nav = false;
  x.panel = true;
  x.tab = tab || 'report';
  priorRail = '';
  paint();
  if ($('.railContent')) $('.railContent').scrollTop = 0;
  if (x.tab === 'dev') guard(loadPersonal);
}
function away() {
  x.nav = false;
  if (innerWidth <= 980) x.panel = false;
  paint();
}
async function tick() {
  if (syncing || !x.state) return;
  syncing = true;
  try {
    await refresh();
    if (
      Date.now() - lastLocal >
      (x.private.jobs.some((j) => ['running', 'queued'].includes(j.state)) ? 1400 : 15000)
    )
      await loadPersonal();
  } catch (e) {
    if (x.state && !x.offline) {
      x.offline = true;
      paint();
      message(e.message);
    }
  } finally {
    syncing = false;
  }
}
acts({
  welcome: (view) => {
    accountType = '';
    welcome(view);
  },
  switchJoin: () => {
    const i = $('#f-invite').value;
    accountType = accountType ? '' : 'known';
    welcome('join');
    $('#f-invite').value = i;
  },
  reset,
  render,
  restore,
  panel,
  away,
  loadPersonal,
  openRoom: (id) => {
    go({ room: id });
    if (innerWidth <= 980) away();
  },
  filter: () => {
    x.filter = !x.filter;
    x.scroll = true;
    paint();
  },
  engine: (k) => engines[k] || k,
  nav: () => {
    x.nav = !x.nav;
    paint();
  },
  widen: () => {
    x.wide = !x.wide;
    remember('wide', x.wide);
    paint();
  },
  hidePanel: () => {
    x.panel = false;
    paint();
  },
  logout: async () => {
    if (act('recording')) {
      message('请先暂停本机录音。');
      return;
    }
    await call('logout');
    reset();
  },
  clearAccess: () => {
    act('clearBrief');
    act('clearMedia');
    act('clearChat');
  },
});
async function boot() {
  try {
    x.boot = await call('boot');
    if (x.boot.hasSession) {
      await refresh(true);
      await loadPersonal();
    } else welcome(x.boot.registered || localStorage.getItem('crewloom.lastLogin') ? 'login' : 'register');
  } catch (e) {
    if (e.status === 401) welcome('login');
    else
      $('#app').innerHTML = empty(
        '暂时无法连接',
        e.message,
        btn('重试', 'boot', '', 'RotateCcw') + btn('切换账号', 'welcome', 'login'),
      );
  }
}
acts({ boot });
let desktop = innerWidth > 980;
window.addEventListener('resize', () => {
  if (desktop !== innerWidth > 980) {
    desktop = !desktop;
    x.panel = desktop;
    x.nav = false;
    paint();
  }
});
window.addEventListener('focus', tick);
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !$('#modal').open) away();
});
setInterval(() => {
  if (!document.hidden || act('recording')) tick();
}, 1600);
boot();
