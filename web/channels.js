import {
  x,
  $,
  esc,
  btn,
  field,
  input,
  area,
  select,
  heading,
  modal,
  close,
  message,
  person,
  findPost,
  topic,
  room,
  current,
  acts,
  act,
  call,
  random,
} from './core.js';

const kinds = { feishu: '飞书', wecom: '企业微信' };
const channelsFor = (id) => x.private.channels.filter((c) => c.room === id);
function channelCard(entry) {
  const input = entry.direction === 'receive';
  const label = input ? `收取文字 · ${topic(entry.topic)?.title || ''} · ${entry.status}` : '发送至群机器人';
  return `<div class="item spread"><div class="flex"><b>${esc(entry.name)} · ${kinds[entry.kind]}</b><small>${esc(label)}</small></div><div class="row tools">${input ? btn(entry.enabled ? '暂停' : '启用', entry.enabled ? 'pauseChannel' : 'resumeChannel', entry.id, '', 'text mini') : ''}${btn('解除', 'dropChannel', entry.id, 'Trash2', 'text mini')}</div></div>`;
}
async function channels() {
  await act('loadPersonal');
  const list = channelsFor(x.room);
  const dest = room();
  modal(
    '外部群渠道',
    `<p class="hint">${esc(dest.name)} · 飞书与企业微信</p>` +
      (list.length ? heading('已关联', btn('刷新', 'channels', '', 'RotateCcw', 'text mini')) : '') +
      list.map(channelCard).join('') +
      `<div class="stack spaced">${btn('接收外部群文字', 'inboundSetup', '', 'MessageSquarePlus')}${btn('添加发送目标', 'outboundSetup', '', 'Send')}</div>` +
      `<p class="hint">接收的文字作为引用进入选定需求。发往外部群前，由你核对内容和接收群。</p>`,
    '',
    null,
    { back: () => act('sources') },
  );
}
function settings() {
  return (
    field('kind', '平台', select('kind', Object.entries(kinds))) +
    field('name', '群名称', input('name', '例如，门店对接群', '', 'required maxlength="60"'))
  );
}
function inboundSetup() {
  const target = current();
  const form = modal(
    '接收外部群文字',
    settings() +
      field('appId', 'App ID / Bot ID', input('appId', '平台分配的标识', '', 'required autocomplete="off"')) +
      field(
        'secret',
        'App Secret / Secret',
        input('secret', '保存在本机系统钥匙串', '', 'required type="password" autocomplete="new-password"'),
      ) +
      field('chat', '来源群 ID', input('chat', 'chat_id 或 chatid', '', 'required')) +
      `<div class="box spaced"><b>${esc(room().name)} · ${esc(topic().title)}</b><p class="hint" id="channelHint"></p><p class="hint">仅导入该机器人实际收到的指定群文字，群内可见。外部 @ 作为原文保留。</p></div>`,
    '开始接收',
    async (d) => {
      await call('local.channel', { ...d, ...target, action: 'receive' });
      await channels();
    },
    { back: channels },
  );
  const info = () => {
    $('#channelHint', form).textContent =
      form.elements.kind.value === 'feishu'
        ? '在飞书后台启用长连接和「接收消息」事件，开通群消息权限。'
        : '在企业微信启用智能机器人 API 长连接，机器人被 @ 后可收到群消息。';
  };
  form.elements.kind.onchange = info;
  info();
}
function outboundSetup() {
  const form = modal(
    '添加发送目标',
    settings() +
      field(
        'url',
        '群机器人 Webhook',
        input('url', 'https://…', '', 'type="password" required autocomplete="new-password"'),
      ) +
      `<div id="feishuSign">${field('sign', '飞书签名密钥', input('sign', '已启用签名校验时填写', '', 'type="password" autocomplete="new-password"'))}</div><p class="hint">Webhook 和密钥保存在本机系统钥匙串。</p>`,
    '保存目标群',
    async (d) => {
      await call('local.channel', { ...d, action: 'add', room: x.room });
      await channels();
    },
    { back: channels },
  );
  form.elements.kind.onchange = () => {
    $('#feishuSign', form).hidden = form.elements.kind.value !== 'feishu';
  };
}
async function updateChannel(id, action) {
  await call('local.channel', { id, action });
  await channels();
}
async function shareChannel(id) {
  await act('loadPersonal');
  const p = findPost(id);
  const list = channelsFor(p.room).filter((c) => c.direction !== 'receive');
  if (!list.length) return outboundSetup();
  const text =
    `${p.bot ? p.bot + '（' + person(p.author).name + ' 的搭档）' : person(p.author).name} · ${room(p.room).name}\n` +
    [p.meta.title, p.body, p.meta.summary, p.meta.quote].filter(Boolean).join('\n');
  const req = random();
  modal(
    '发到外部群',
    field(
      'id',
      '接收群',
      select(
        'id',
        list.map((c) => [c.id, kinds[c.kind] + ' · ' + c.name]),
      ),
    ) + field('text', '将要发送的文字', area('text', '', text, 'required rows="8"')),
    '确认发送',
    async (d) => {
      await call('local.channel', { ...d, request: req, action: 'send', post: id });
      close();
      message('渠道已确认接收');
    },
  );
}
acts({
  channels,
  shareChannel,
  outboundSetup,
  inboundSetup,
  dropChannel: (id) => updateChannel(id, 'delete'),
  pauseChannel: (id) => updateChannel(id, 'pause'),
  resumeChannel: (id) => updateChannel(id, 'resume'),
});
