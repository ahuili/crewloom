import { shapes } from './icons.js';
const $ = (q, el = document) => el.querySelector(q);
const $$ = (q, el = document) => [...el.querySelectorAll(q)];
const x = {
  state: null,
  private: { sources: [], jobs: [], rules: [], channels: [], log: [], usage: [], computer: [] },
  team: '',
  room: '',
  topic: '',
  tab: 'report',
  nav: false,
  wide: false,
  panel: innerWidth > 980,
  reply: '',
  mention: -1,
  drafts: {},
  old: [],
  historyFrom: 0,
  loading: false,
  offline: false,
  brief: null,
  pending: false,
  focus: '全局',
  filter: false,
  meeting: null,
  boot: {},
  scroll: false,
  uploads: [],
  syncing: false,
};
const actions = new Map();
const acts = (map) => Object.entries(map).forEach(([name, fn]) => actions.set(name, fn));
function act(name, ...args) {
  if (!actions.has(name)) throw new Error(`操作不可用 · ${name}`);
  return actions.get(name)(...args);
}
const html = (value) => String(value ?? '');
const esc = (v) =>
  html(v).replace(
    /[<>&"']/g,
    (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;', "'": '&#39;' })[c],
  );
const random = () => crypto.randomUUID().replaceAll('-', '');
const icon = (name, size = 16) =>
  `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${shapes[name] || shapes.MessageSquareText}</svg>`;
const btn = (text, action, id = '', glyph = '', cls = 'btn', attrs = '') =>
  `<button type="button" class="${cls}" data-action="${esc(action)}" data-id="${esc(id)}" ${attrs}>${glyph ? icon(glyph) : ''}${esc(text)}</button>`;
const ico = (glyph, title, action, id = '', attrs = '') =>
  btn('', action, id, glyph, 'ico', `aria-label="${esc(title)}" title="${esc(title)}" ${attrs}`);
const tag = (text, cls = '') => `<span class="tag ${cls}">${esc(text)}</span>`;
const person = (id) =>
  x.state?.people.find((p) => p.id === id) || { id, name: '原成员', role: '', bot: '搭档' };
const member = () => x.state?.user;
const team = (id = x.team) => x.state?.teams.find((t) => t.id === id);
const room = (id = x.room) => x.state?.rooms.find((r) => r.id === id);
function personLabel(id, members = team()?.members || []) {
  const u = person(id);
  const duplicate = members.some((other) => other !== id && person(other).name === u.name);
  return duplicate ? u.name + '（' + u.bot + ' 的主人）' : u.name;
}
function mentionLabel(u, bot = false, r = room()) {
  const name = bot ? u.bot : u.name;
  const duplicate = r.members.some((id) => id !== u.id && [person(id).name, person(id).bot].includes(name));
  if (!duplicate) return name;
  return name + (bot ? '（Bot）' : '（本人·' + u.bot + '）');
}
const topic = (id = x.topic) => x.state?.topics.find((t) => t.id === id);
const product = (kind = 'products') => x.state.resources.filter((r) => r.team === x.team && r.kind === kind);
const avatar = (id, bot = false, small = false) =>
  `<span class="avatar ${bot ? 'robot' : ''} ${small ? 'sm' : ''} tint${parseInt((id || 'a').slice(0, 2), 16) % 6}">${bot ? icon('Bot', small ? 14 : 18) : esc(Array.from(person(id).name)[0])}</span>`;
const findPost = (id) => x.state?.posts.find((p) => p.id === id) || x.old.find((p) => p.id === id);
const byRoom = (id = x.room) => x.state.posts.filter((p) => p.room === id);
const byTopic = (id = x.topic) =>
  x.state.posts.filter((p) => p.topic === id && !p.removed).sort((a, b) => a.seq - b.seq);
const current = () => ({ room: x.room, topic: x.topic });
const context = (p) => (p ? { room: p.room, topic: p.topic, reply: p.id } : current());
const chosen = (f, k) => new FormData(f).getAll(k);
const exists = (key) => x.state?.tools.includes(key);
const comma = (value) => [
  ...new Set(
    (value || '')
      .split(/[,，\n、]/)
      .map((s) => s.trim())
      .filter(Boolean),
  ),
];
const formValue = (form) => Object.fromEntries(new FormData(form));
const empty = (title, text = '', extra = '', glyph = 'MessageSquareText') =>
  `<section class="empty">${icon(glyph, 26)}<h3>${esc(title)}</h3>${text ? `<p>${esc(text)}</p>` : ''}${extra}</section>`;
const input = (name, placeholder = '', v = '', attrs = '') =>
  `<input id="f-${name}" name="${name}" placeholder="${esc(placeholder)}" value="${esc(v)}" ${attrs}>`;
const area = (name, placeholder = '', v = '', attrs = '') =>
  `<textarea id="f-${name}" name="${name}" placeholder="${esc(placeholder)}" ${attrs}>${esc(v)}</textarea>`;
const field = (name, title, inner, hint = '') =>
  `<div class="field"><label for="f-${name}">${esc(title)}</label>${inner}${hint ? `<small>${esc(hint)}</small>` : ''}</div>`;
const check = (name, title, checked = false, value = '1', attrs = '') =>
  `<label class="check"><input type="checkbox" name="${name}" value="${esc(value)}" ${checked ? 'checked' : ''} ${attrs}><span>${esc(title)}</span></label>`;
const options = (items, value) =>
  items
    .map((item) => {
      const [id, name] = Array.isArray(item) ? item : [item, item];
      return `<option value="${esc(id)}" ${String(id) === String(value) ? 'selected' : ''}>${esc(name)}</option>`;
    })
    .join('');
const select = (name, items, value, attrs = '') =>
  `<select id="f-${name}" name="${name}" ${attrs}>${options(items, value)}</select>`;
const heading = (title, extra = '') => `<div class="spread heading"><h3>${esc(title)}</h3>${extra}</div>`;
const label = (p, limit = 80) =>
  p?.removed
    ? '消息已撤回'
    : (p?.meta?.label || p?.meta?.title || p?.body || p?.meta?.quote || '查看来源').slice(0, limit);
const today = (ts = Date.now()) =>
  new Date(ts - 60000 * new Date(ts).getTimezoneOffset()).toISOString().slice(0, 10);
const stamp = (t) =>
  new Date(t).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
const when = (t) =>
  t ? (today(t) === today() ? stamp(t) : today(t).slice(5).replace('-', '/') + ' ' + stamp(t)) : '';
const fileSize = (n) =>
  n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(1) + ' KB' : (n / 1048576).toFixed(1) + ' MB';
function fmt(ms) {
  let n = Math.floor(ms / 1000);
  return (
    Math.floor(n / 60)
      .toString()
      .padStart(2, '0') +
    ':' +
    (n % 60).toString().padStart(2, '0')
  );
}
function body(text) {
  const simple = esc(text)
    .replace(/\*\*([^*\n]{1,180})\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`\n]{1,180})`/g, '<code>$1</code>');
  return simple
    .replace(/^#{1,4} (.*)$/gm, '<b>$1</b>')
    .replace(
      /https?:\/\/[^<>\s，。！？、）]+/g,
      (s) => `<a target="_blank" rel="noreferrer noopener" href="${s}">${s}</a>`,
    );
}
let messageTimer;
function message(text) {
  const el = $('#notice');
  clearTimeout(messageTimer);
  if ($('#modal').open) $('#modal').append(el);
  else document.body.append(el);
  el.hidden = false;
  el.textContent = text;
  messageTimer = setTimeout(() => {
    el.hidden = true;
  }, 4100);
}
async function guard(fn) {
  try {
    return await fn();
  } catch (e) {
    message(e.message || '操作未完成，请重试。');
    if (e.status === 409) refresh(true).catch(() => {});
    return undefined;
  }
}
async function busy(button, fn, title = '处理中…') {
  if (button?.disabled) return;
  const original = button?.innerHTML;
  if (button) {
    button.disabled = true;
    button.textContent = title;
  }
  try {
    return await fn();
  } finally {
    if (button) {
      button.disabled = false;
      button.innerHTML = original;
    }
  }
}
let onClose = null;
function close() {
  if ($('#notice')) document.body.append($('#notice'));
  const dialog = $('#modal');
  if (dialog.open) dialog.close();
  dialog.innerHTML = '';
  const cleanup = onClose;
  onClose = null;
  cleanup?.();
}
function modal(title, content, submit = '', save = null, opts = {}) {
  const el = $('#modal');
  if ($('#notice')) document.body.append($('#notice'));
  onClose?.();
  onClose = opts.cleanup || null;
  el.className = opts.wide ? 'wide' : '';
  el.innerHTML = `<form id="dialogForm" autocomplete="off"><div class="modalTop spread"><div class="row flex">${opts.back ? ico('ArrowLeft', '返回', 'back') : ''}<h2 id="dialogtitle" class="ell">${esc(title)}</h2></div>${ico('X', '关闭', 'close')}</div><div class="modalBody">${content}</div>${submit ? `<div class="modalFoot spread"><div class="flex">${opts.left || ''}</div><div class="row">${btn('取消', 'close')}<button class="btn ${opts.danger ? 'danger' : 'primary'}" type="submit">${esc(submit)}</button></div></div>` : ''}</form>`;
  if (opts.back) acts({ back: opts.back });
  if (!el.open) el.showModal();
  const form = $('#dialogForm');
  if (opts.posts) {
    form.syncSources = () => {
      const sources = opts.posts.map(findPost);
      if (sources.some((item) => !item || item.removed)) {
        close();
        message('原消息已撤回或访问权限已变化。');
        return;
      }
      opts.onUpdate?.(...sources);
    };
  }
  form.onsubmit = (e) => {
    e.preventDefault();
    if (!save) return;
    guard(async () => {
      const submitButton = $('button[type=submit]', form);
      const outcome = await busy(submitButton, () => save(formValue(form), form), opts.wait || '处理中…');
      if (outcome !== false && form.isConnected) close();
    });
  };
  if (opts.focus) $(opts.focus, form)?.focus();
  return form;
}
const ask = (title, text, submit, fn, opts = {}) =>
  modal(title, `<p class="para">${esc(text)}</p>`, submit, fn, opts);
async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    message('已复制');
  } catch {
    modal('选中后复制', area('copy', '', text, 'readonly'));
    $('#f-copy').select();
  }
}
const storageKey = (k) => 'crewloom.' + (x.state?.scope || 'desktop') + '.' + k;
const local = (k, d) => {
  try {
    return JSON.parse(localStorage.getItem(storageKey(k)) || 'null') ?? d;
  } catch {
    return d;
  }
};
const remember = (k, v) => {
  try {
    localStorage.setItem(storageKey(k), JSON.stringify(v));
  } catch {}
};
async function call(op, data = {}, attempt = 0) {
  if (op === 'local.choose' && window.webkit?.messageHandlers?.chooseSource) {
    return { path: await window.webkit.messageHandlers.chooseSource.postMessage(data.type) };
  }
  const payload = { request: random(), ...data };
  const scope = x.state?.scope || '';
  let r;
  try {
    r = await fetch('/api', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Crewloom': $('meta[name=crewloom-token]').content,
        'X-Crewloom-Scope': scope,
      },
      body: JSON.stringify({ op, data: payload }),
    });
  } catch (err) {
    if (
      !attempt &&
      [
        'post',
        'attach',
        'forward',
        'upload',
        'chunk',
        'segment',
        'review',
        'bug',
        'publish',
        'local.start',
      ].includes(op)
    ) {
      await new Promise((done) => setTimeout(done, 650));
      if (scope === x.state?.scope) return call(op, payload, 1);
    }
    throw new Error('暂时连不上 Crewloom，内容已保留，请检查本机服务。');
  }
  const result = await r.json();
  if (!r.ok) {
    if (r.status === 401 && x.state && scope === x.state.scope) act('reset');
    const error = new Error(result.error || '请求失败');
    error.status = r.status;
    throw error;
  }
  if (scope && scope !== x.state?.scope) throw new Error('账号已切换。');
  return result;
}
let sequence = 0;
async function refresh(force = false) {
  const seq = ++sequence;
  const snapshot = await call('sync', {
    revision: force ? -1 : (x.state?.revision ?? -1),
    historyRoom: x.room,
    historyFrom: x.historyFrom,
  });
  if (seq !== sequence) return;
  const wasOffline = x.offline;
  x.offline = false;
  if (!snapshot.user) {
    if (wasOffline) paint();
    return;
  }
  const prior = x.state;
  x.state = snapshot;
  const loc = local('active', {});
  if (!team()) x.team = team(loc.team)?.id || x.state.teams[0]?.id || '';
  if (room()?.team !== x.team)
    x.room =
      room(loc.room)?.team === x.team ? loc.room : x.state.rooms.find((r) => r.team === x.team)?.id || '';
  if (!room()?.topics.includes(x.topic))
    x.topic = room()?.topics.includes(loc.topic) ? loc.topic : room()?.topics[0] || '';
  if (
    !prior ||
    prior.scope !== snapshot.scope ||
    !room() ||
    prior.rooms.find((r) => r.id === x.room)?.joined !== room()?.joined
  ) {
    x.old = [];
    x.historyFrom = 0;
  }
  if (prior && prior.revision !== snapshot.revision) x.old = [];
  if (prior && prior.rooms.some((r) => !room(r.id) || room(r.id).joined !== r.joined)) {
    close();
    x.brief = null;
    x.private = { sources: [], jobs: [], rules: [], channels: [], log: [], usage: [], computer: [] };
    act('clearAccess');
  }
  if (!prior || prior.scope !== snapshot.scope) guard(() => act('restoreRecordings'));
  $('#dialogForm')?.syncSources?.();
  act('restore');
  paint();
}
function paint() {
  if (x.state) act('render');
}
async function mutate(op, data = {}, then = null) {
  const result = await call(op, data);
  await refresh(true);
  if (then) await then(result);
  return result;
}
function go(loc, tab) {
  if (!x.state) return;
  const target = room(loc.room);
  const targetTeam = target?.team || loc.team || x.team;
  x.team = targetTeam;
  x.room = target?.id || x.state.rooms.find((r) => r.team === x.team)?.id || '';
  x.topic = room()?.topics.includes(loc.topic) ? loc.topic : room()?.topics[0] || '';
  x.old = [];
  x.historyFrom = 0;
  x.reply = '';
  x.filter = false;
  x.nav = false;
  x.scroll = true;
  x.brief = null;
  if (tab) {
    x.tab = tab;
    x.panel = true;
  }
  remember('active', { team: x.team, ...current() });
  close();
  act('restore');
  paint();
}
acts({ close });
$('#modal').addEventListener('cancel', (e) => {
  e.preventDefault();
  close();
});
document.addEventListener('click', (e) => {
  const b = e.target.closest('[data-action]');
  if (!b || b.disabled || b.dataset.lock) return;
  e.preventDefault();
  b.dataset.lock = '1';
  guard(() => act(b.dataset.action, b.dataset.id || '', b, e)).finally(() => delete b.dataset.lock);
});

export {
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
  close,
  message,
  guard,
  ask,
  copy,
  body,
  fmt,
  stamp,
  when,
  person,
  personLabel,
  mentionLabel,
  findPost,
  member,
  topic,
  room,
  team,
  product,
  current,
  chosen,
  byRoom,
  byTopic,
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
  busy,
  label,
  fileSize,
  options,
  exists,
  comma,
  formValue,
};
