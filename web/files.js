import {
  x,
  $,
  esc,
  icon,
  btn,
  ico,
  tag,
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
  body,
  fmt,
  when,
  person,
  mentionLabel,
  findPost,
  member,
  room,
  topic,
  team,
  current,
  chosen,
  byRoom,
  acts,
  act,
  call,
  mutate,
  refresh,
  paint,
  random,
  context,
  fileSize,
} from './core.js';
import { recordingTimes } from './audio.js';

const cats = [
  '客户原话',
  '背景资料',
  '研究报告',
  '会议记录',
  '需求方案',
  '数据表',
  '原型',
  '代码',
  '验收证据',
  '图片',
  '音视频',
  '其他',
];
const glyphs = {
  图片: 'Image',
  音视频: 'Headphones',
  数据表: 'FileSpreadsheet',
  代码: 'FileCode2',
  原型: 'MonitorPlay',
  会议记录: 'AudioLines',
  验收证据: 'CheckCheck',
  研究报告: 'ChartNoAxesCombined',
};
const chunk = 1024 * 1024;
const metrics = { review: '待验收', passed: '验收通过', returned: '退回修改' };
const extensions = {
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  gif: 'image/gif',
  webp: 'image/webp',
  mp4: 'video/mp4',
  mov: 'video/quicktime',
  webm: 'video/webm',
  mp3: 'audio/mpeg',
  wav: 'audio/wav',
  m4a: 'audio/mp4',
  ogg: 'audio/ogg',
  aac: 'audio/aac',
  flac: 'audio/flac',
  aiff: 'audio/aiff',
  aif: 'audio/aiff',
  caf: 'audio/x-caf',
  opus: 'audio/ogg',
  pdf: 'application/pdf',
};
const ext = (p) => (p.meta.name || '').toLowerCase().split('.').at(-1);
const isAsset = (p) =>
  !p.removed &&
  (['doc', 'delivery', 'report', 'file'].includes(p.kind) ||
    (p.kind === 'forward' && (p.meta.title || p.meta.file)));
const versions = (p) =>
  p.meta.family
    ? byRoom(p.room)
        .filter((item) => isAsset(item) && item.meta.family === p.meta.family)
        .reverse()
    : [p];
const isLatest = (p) =>
  !!p &&
  (!p.meta.family ||
    !byRoom(p.room).some(
      (other) => !other.removed && other.seq > p.seq && other.meta.family === p.meta.family,
    ));
const owner = (p) =>
  p.author === member().id || room(p.room).owner === member().id || team().owner === member().id;
function base64(arr) {
  const bytes = new Uint8Array(arr);
  let value = '';
  for (let i = 0; i < bytes.length; i += 16384) value += String.fromCharCode(...bytes.subarray(i, i + 16384));
  return btoa(value);
}
const bytes = (t) => Uint8Array.from(atob(t), (v) => v.charCodeAt(0));
async function blobFor(p) {
  if (!p.meta.file) return new Blob([p.meta.quote || p.body], { type: 'text/plain;charset=utf-8' });
  const list = [];
  for (let i = 0; i * chunk < p.meta.size; i++)
    list.push(bytes((await call('readChunk', { post: p.id, idx: i })).bytes));
  const blob = new Blob(list, { type: extensions[ext(p)] || 'application/octet-stream' });
  if (blob.size !== p.meta.size) throw Error('附件还没有完整同步。');
  return blob;
}
function saveBlob(blob, name) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 15000);
}
async function download(id) {
  const p = await call('get', { post: id });
  if (p.removed) throw Error('原件已不可用。');
  saveBlob(await blobFor(p), p.meta.name || (p.meta.title || 'Crewloom') + '.md');
}
function chooseFile() {
  close();
  $('#files').click();
}
async function upload(files, custom = {}) {
  if (!room()) return;
  const active = { ...current(), reply: x.reply, ...custom };
  const items = files.map((file) => ({
    ...active,
    id: random(),
    start: random(),
    file,
    name: file.name || '粘贴图片.png',
    progress: '等待上传',
    idx: 0,
  }));
  x.uploads.push(...items);
  x.reply = '';
  act('composeState');
  for (const item of items) await uploadOne(item);
}
async function uploadOne(item) {
  if (!item || item.uploading) return;
  item.error = '';
  item.uploading = true;
  try {
    const f = item.file;
    if (f.size > 512 * chunk) throw Error('单个文件上限为 512 MB。');
    if (!item.key)
      item.key = (
        await call('upload', { room: item.room, name: item.name, size: f.size, request: item.start })
      ).file;
    while (item.idx * chunk < f.size) {
      if (item.cancelled) return;
      item.progress = Math.round(((item.idx * chunk) / f.size) * 100) + '%';
      act('composeState');
      const data = await f.slice(item.idx * chunk, (item.idx + 1) * chunk).arrayBuffer();
      await call('chunk', { file: item.key, idx: item.idx, bytes: base64(data) });
      item.idx++;
    }
    if (item.cancelled) return;
    await call('attach', {
      file: item.key,
      request: item.id,
      room: item.room,
      topic: item.topic,
      reply: item.reply || '',
      body: item.body || '',
    });
    x.uploads = x.uploads.filter((u) => u !== item);
    x.scroll = true;
    await refresh(true);
  } catch (e) {
    item.error = e.message;
    message(item.name + ' · ' + e.message);
  } finally {
    item.uploading = false;
    act('composeState');
  }
}
$('#files').onchange = (e) => {
  const files = [...e.target.files];
  e.target.value = '';
  guard(() => upload(files));
};
document.addEventListener('dragover', (e) => {
  if (e.dataTransfer?.types.includes('Files') && room()) {
    e.preventDefault();
    if (!$('#modal').open) $('#drop').hidden = false;
  }
});
document.addEventListener('dragleave', (e) => {
  if (!e.relatedTarget) $('#drop').hidden = true;
});
document.addEventListener('drop', (e) => {
  if (!e.dataTransfer.files.length) return;
  e.preventDefault();
  $('#drop').hidden = true;
  if (room() && !$('#modal').open) guard(() => upload([...e.dataTransfer.files]));
});
function recordingAction(p) {
  if (!p.meta.file || !/^(audio|video)\//.test(extensions[ext(p)] || '')) return '';
  const meeting = x.state.meetings.find((m) => m.source === p.id);
  if (meeting?.report) return btn('查看会议纪要', 'asset', meeting.report, 'BookOpen', 'text mini');
  return btn(meeting ? '查看转写进度' : '转成会议纪要', 'fileMeeting', p.id, 'AudioLines', 'text mini');
}
function meetingStatus(p, compact = false) {
  if (!p.meta.meeting) return '';
  const status = p.meta.summaryState;
  const meeting = x.state.meetings.find((m) => m.id === p.meta.meeting);
  const ready = p.meta.generated === true;
  const generating = status === 'generating' && Date.now() - p.created < 300000;
  const text = ready
    ? '会议纪要'
    : generating
      ? '正在整理纪要…'
      : status === 'revised'
        ? '发言已更正'
        : status === 'failed'
          ? '生成失败 · 保留摘录'
          : '发言摘录';
  const canGenerate =
    meeting && [p.author, meeting.recorder, meeting.host, room(p.room)?.owner].includes(member().id);
  const refresh = !ready && !generating && canGenerate && x.state.ai.provider !== 'offline';
  const actions = [];
  if (compact && p.meta.duration) {
    const { first } = recordingTimes(p.body, p.meta.duration);
    actions.push(
      btn(
        first === null ? '从头回听' : '回听 ' + fmt(first * 1000),
        'listenAt',
        p.meta.meeting + '.' + (first ?? 0),
        'Headphones',
        'text mini',
      ),
    );
  }
  if (refresh) actions.push(btn('生成纪要', 'minutes', p.meta.meeting, 'RotateCcw', 'text mini'));
  const label = [text, p.meta.duration ? fmt(p.meta.duration) : ''].filter(Boolean).join(' · ');
  return `<div class="row wrap reportNote"><small class="${generating ? 'pulse' : ''}">${icon(ready ? 'BookOpen' : 'Sparkles', 13)} ${esc(label)}</small>${actions.join('')}</div>`;
}
function excerpt(p) {
  if (p.kind === 'file' && p.meta.category === '音视频' && !p.meta.edited) return '';
  if (p.meta.summary) return p.meta.summary;
  if (!['report', 'doc', 'delivery'].includes(p.kind)) return '';
  const lines = p.body.split('\n').map((line) => line.trim());
  const line = lines.find((s) => s && !s.startsWith('#') && s !== '讨论摘录 · 待确认') || '';
  const preview = p.meta.meeting ? recordingTimes(line, p.meta.duration, () => '').content : line;
  return preview
    .replace(/\*\*/g, '')
    .replace(/^[·\- ]+/, '')
    .trim();
}
function assetCard(p, library = false) {
  const m = p.meta;
  const status = m.status || (p.kind === 'doc' ? 'review' : '');
  const title = m.label || m.title || '查看原文';
  const preview = excerpt(p);
  const hints = [
    library ? m.by || p.bot || person(p.author).name : m.category,
    p.kind !== 'report' && m.version ? 'v' + m.version : '',
    m.file ? fileSize(m.size) : '',
    m.repo,
    m.release,
    library || p.kind === 'report' ? when(p.created) : '',
  ]
    .filter(Boolean)
    .join(' · ');
  const badge = status
    ? tag(metrics[status], status === 'passed' ? 'good' : status === 'returned' ? 'risk' : '')
    : icon('ArrowUpRight', 15);
  const verify = p.kind === 'delivery' && m.status === 'review' && isLatest(p);
  return `<div class="asset" data-asset="${p.id}">
    <button type="button" class="assetRow row full" data-action="asset" data-id="${p.id}">
      <span class="fileIcon">${icon(glyphs[m.category] || 'FileText', 19)}</span>
      <span class="flex"><b class="ell" title="${esc(title)}">${esc(title)}</b><small class="ell">${esc(hints)}</small></span>${badge}
    </button>
    ${preview ? `<p>${esc(preview.slice(0, 180))}${preview.length > 180 ? '…' : ''}</p>` : ''}
    ${recordingAction(p)}${meetingStatus(p, true)}
    ${verify ? btn('验收这次交付', 'verify', p.id, 'CheckCheck', 'text mini') : ''}
  </div>`;
}
function latestAssets() {
  const families = new Set();
  return byRoom()
    .filter(isAsset)
    .reverse()
    .filter((p) => {
      if (!p.meta.family) return true;
      if (families.has(p.meta.family)) return false;
      families.add(p.meta.family);
      return true;
    });
}
function filterAssets() {
  const filter = $('#findAsset');
  if (!filter) return;
  const terms = filter.value.trim().toLowerCase().split(/\s+/);
  const focused = $('#onlyTopic')?.checked;
  let any = false;
  for (const section of document.querySelectorAll('.assetGroup')) {
    let found = false;
    for (const el of section.querySelectorAll('[data-asset]')) {
      const post = findPost(el.dataset.asset);
      const m = post.meta;
      const content = [
        m.title,
        m.label,
        m.name,
        m.category,
        m.summary,
        m.quote,
        m.by,
        m.repo,
        m.release,
        topic(post.topic)?.title,
        post.bot,
        person(post.author).name,
        post.body,
        metrics[m.status],
      ]
        .join(' ')
        .toLowerCase();
      el.hidden = (focused && post.topic !== x.topic) || !terms.every((word) => content.includes(word));
      if (!el.hidden) found = true;
    }
    section.hidden = !found;
    if (found) any = true;
  }
  $('#noAssetsFound').hidden = any;
}
function bindAssets(previous) {
  const filter = $('#findAsset');
  if (!filter) return;
  const only = $('#onlyTopic');
  if (previous?.topic === x.topic) {
    filter.value = previous.query;
    if (only) only.checked = previous.only;
    if (previous.active) {
      filter.focus({ preventScroll: true });
      filter.setSelectionRange(previous.start, previous.end);
    }
  }
  filter.oninput = filterAssets;
  if (only) only.onchange = filterAssets;
  if (filter.value || only?.checked) filterAssets();
}
function assetFilter() {
  const filter = $('#findAsset');
  if (!filter) return null;
  return {
    topic: filter.dataset.topic,
    query: filter.value,
    active: document.activeElement === filter,
    start: filter.selectionStart,
    end: filter.selectionEnd,
    only: !!$('#onlyTopic')?.checked,
  };
}
function assets() {
  const unique = latestAssets();
  const sections = [...new Set(unique.map((p) => p.meta.category || '其他'))];
  const drafts = x.private.jobs.filter((j) => j.room === x.room && j.engine === 'builtin' && !j.published);
  const search = `<div class="row assetSearch"><input type="search" id="findAsset" data-topic="${x.topic}" placeholder="搜标题、正文、作者或类别" aria-label="搜索本群成果" />
    ${room().topics.length > 1 ? '<label class="row"><input type="checkbox" id="onlyTopic">仅此需求</label>' : ''}</div>`;
  return (
    `<div class="spread"><h2>成果库</h2><div class="row">${btn('上传', 'chooseFile', '', 'Paperclip', 'text mini')}${btn('写文档', 'writeDoc', '', 'SquarePen', 'text mini')}</div></div>` +
    (drafts.length
      ? heading('仅我可见 · 草稿') +
        drafts
          .slice(0, 5)
          .map((j) => act('listButton', j.title, j.detail, 'job', j.id, 'Bot'))
          .join('')
      : '') +
    (unique.length
      ? search +
        sections
          .map((cat) => {
            const group = unique.filter((p) => (p.meta.category || '其他') === cat);
            return `<section class="assetGroup">${heading(cat)}${group.map((p) => assetCard(p, true)).join('')}</section>`;
          })
          .join('') +
        '<div id="noAssetsFound" hidden>' +
        empty('没有匹配的成果') +
        '</div>'
      : empty(
          '把文件直接拖进群里',
          '文档、表格、录音和交付按版本保存在这里。',
          btn('上传资料', 'chooseFile', '', 'FileUp'),
          'Files',
        ))
  );
}
async function textual(p) {
  return p.meta.file ? (await call('local.extract', { post: p.id })).text : p.meta.quote || p.body;
}
function table({ name, rows, truncated }) {
  const content = rows.map((row, i) => {
    const cell = i === 0 ? 'th' : 'td';
    return `<tr>${row.map((v) => `<${cell}>${esc(v)}</${cell}>`).join('')}</tr>`;
  });
  const title = name ? `<h3>${esc(name)}</h3>` : '';
  const note = truncated ? '<small>已显示部分数据，可下载原件查看完整表格。</small>' : '';
  return `<section>${title}<div class="table"><table>${content.join('')}</table></div>${note}</section>`;
}
function diff(before, after) {
  const left = before.split('\n'),
    right = after.split('\n');
  if (left.length * right.length > 1000000)
    return `<div class="twocol"><pre>${esc(before)}</pre><pre>${esc(after)}</pre></div>`;
  const grid = Array.from({ length: left.length + 1 }, () => new Uint32Array(right.length + 1));
  for (let i = left.length - 1; i >= 0; i--)
    for (let j = right.length - 1; j >= 0; j--)
      grid[i][j] = left[i] === right[j] ? grid[i + 1][j + 1] + 1 : Math.max(grid[i][j + 1], grid[i + 1][j]);
  let i = 0,
    j = 0,
    out = '';
  while (i < left.length || j < right.length) {
    if (i < left.length && left[i] === right[j]) {
      out += `<div>　 ${esc(left[i])}</div>`;
      i++;
      j++;
    } else if (j === right.length || (i < left.length && grid[i + 1][j] >= grid[i][j + 1])) {
      out += `<div class="del">− ${esc(left[i++])}</div>`;
    } else out += `<div class="add">+ ${esc(right[j++])}</div>`;
  }
  return `<div class="diff">${out}</div>`;
}
async function renderPreview(p, el, urls) {
  if (p.meta.meeting) {
    el.innerHTML = act('reportView', p);
    return;
  }
  const extension = ext(p);
  if (extensions[extension] && extension !== 'pdf' && p.meta.size < 96 * chunk) {
    const blob = await blobFor(p);
    if (!el.isConnected) return;
    const url = URL.createObjectURL(blob);
    urls.push(url);
    const type = blob.type.split('/')[0];
    el.innerHTML =
      type === 'image'
        ? `<img src="${url}" alt="${esc(p.meta.name)}">`
        : `<${type} src="${url}" controls></${type}>`;
    return;
  }
  const tabular = p.meta.file && ['csv', 'tsv', 'xlsx'].includes(extension);
  const { text, sheets } = tabular
    ? await call('local.extract', { post: p.id, table: true })
    : { text: await textual(p) };
  if (!el.isConnected) return;
  if (sheets?.length) el.innerHTML = sheets.map(table).join('');
  else if (!text)
    el.innerHTML = empty(
      '下载原件查看完整内容',
      fileSize(p.meta.size || 0),
      btn('下载', 'download', p.id, 'Download'),
      'FileText',
    );
  else if (['htm', 'html'].includes(extension)) {
    const frame = document.createElement('iframe');
    frame.sandbox = '';
    frame.title = '隔离预览';
    frame.srcdoc =
      '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'">' +
      text;
    el.replaceChildren(frame);
  } else el.innerHTML = `<div class="pre">${body(text)}</div>`;
}
async function asset(id) {
  const p = await call('get', { post: id });
  if (p.removed) throw Error('此版本已经撤回。');
  if (!findPost(id)) x.old.push(p);
  const m = p.meta;
  const list = versions(p);
  const comments = byRoom(p.room).filter((q) => q.reply === p.id && q.kind === 'comment' && !q.removed);
  const urls = [];
  const personal = p.kind === 'forward';
  let stamp = m.revised;
  const editable = ['doc', 'delivery'].includes(p.kind),
    latest = !list[0] || list[0].id === p.id;
  const operations =
    btn('转入开发', 'develop', id, 'SquareTerminal', 'btn primary') +
    btn('批注', 'comment', id, 'MessageCircle') +
    btn('下载', 'download', id, 'Download') +
    (!personal ? btn('转发', 'forward', id, 'Forward') : '') +
    btn('定位消息', 'locate', id, 'ArrowUpRight') +
    ico('Ellipsis', '更多', 'postMenu', id);
  const info = [m.repo, m.branch, m.commit, m.release, m.environment, m.phase, m.tests, m.url]
    .filter(Boolean)
    .join('\n');
  const form = modal(
    m.title || '成果详情',
    `<div class="spread wrap"><small>${esc(m.category)} · ${esc(person(p.author).name)} · ${when(p.created)}</small><div class="row wrap">${list
      .filter((v) => v.meta.version)
      .map((v) => btn('v' + v.meta.version, 'asset', v.id, '', p.id === v.id ? 'chip sel' : 'chip'))
      .join(
        '',
      )}${list.length > 1 && m.previous ? btn('对比上版', 'compare', id, 'GitCompareArrows', 'text mini') : ''}</div></div>
    <div class="row wrap spaced">${operations}</div>${m.summary ? `<p class="summaryText">${esc(m.summary)}</p>` : ''}${p.kind === 'file' && owner(p) ? btn('调整归类', 'category', id, 'Pencil', 'text mini spacedTop') : ''}
    ${recordingAction(p)}<div id="meetingStatus">${meetingStatus(p)}</div>${m.meeting ? `<div class="row wrap spacedTop">${btn('回听和更正发言', 'transcript', m.meeting, 'AudioLines', 'text')}${act('owner') ? btn('选段记入共识', 'minuteDecision', id, 'CheckCheck', 'text') : ''}</div>` : ''}
    <div class="preview" id="filePreview"><small>正在读取…</small></div>${info ? `<p class="pre hint">${body(info)}</p>` : ''}
    <div class="row wrap">${editable && latest ? btn('修改并发新版', p.kind === 'doc' ? 'editDoc' : 'reviseDelivery', id, 'Pencil') : ''}${editable && latest && !m.verdict ? btn('验收此版', 'verify', id, 'CheckCheck', 'btn primary') : ''}${m.verdict ? btn(metrics[m.status], 'locate', m.verdict, 'CheckCheck', 'text') : ''}${p.reply ? btn('查看依据', 'locate', p.reply, 'CornerDownRight', 'text') : ''}${btn('请搭档处理', 'askWithSource', id, 'Bot', 'text')}</div>
    ${comments.length ? heading('此版批注') + comments.map((c) => act('listButton', c.body, person(c.author).name + ' · ' + (c.meta.anchor || when(c.created)), 'locate', c.id, 'MessageCircle')).join('') : ''}`,
    '',
    null,
    {
      wide: true,
      posts: [id],
      onUpdate(latest) {
        if (!m.meeting || stamp === latest.meta.revised) return;
        stamp = latest.meta.revised;
        preview.innerHTML = act('reportView', latest);
        $('#meetingStatus', form).innerHTML = meetingStatus(latest);
      },
      cleanup: () => urls.forEach((u) => URL.revokeObjectURL(u)),
    },
  );
  const preview = $('#filePreview', form);
  await renderPreview(p, preview, urls);
}
async function compare(id) {
  const p = findPost(id),
    other = await call('get', { post: p.meta.previous });
  const urls = [];
  if (other.removed) throw Error('上一版已撤回。');
  const f = modal(
    '版本对比 · ' + p.meta.title,
    `<div class="spread"><span>v${other.meta.version} · ${when(other.created)}</span><span>v${p.meta.version} · ${when(p.created)}</span></div><div class="preview" id="diff">读取中…</div>`,
    '',
    null,
    {
      wide: true,
      posts: [p.id, other.id],
      back: () => act('asset', id),
      cleanup: () => urls.forEach((u) => URL.revokeObjectURL(u)),
    },
  );
  const [a, b] = await Promise.all([textual(other), textual(p)]);
  if (!f.isConnected) return;
  if (a || b) $('#diff').innerHTML = diff(a, b);
  else {
    $('#diff').innerHTML = `<div class="twocol"><div id="l"></div><div id="r"></div></div>`;
    await Promise.all([renderPreview(other, $('#l'), urls), renderPreview(p, $('#r'), urls)]);
  }
}
function category(id) {
  const m = findPost(id).meta;
  modal(
    '调整资料归类',
    field('category', '类别', select('category', cats, m.category)) +
      field('label', '简短标题', input('label', '', m.label || m.name, 'maxlength="120"')) +
      field('summary', '摘要', area('summary', '', m.summary, 'maxlength="1200"')),
    '保存',
    async (d) => {
      await mutate('classify', { ...d, post: id });
      await asset(id);
    },
    { posts: [id] },
  );
}
function writeDoc(id, edit = false) {
  const p = findPost(id);
  const dest = context(p);
  const request = random();
  modal(
    edit ? '修改文档' : '写一份文档',
    field('title', '标题', input('title', '', edit ? p.meta.title : '', 'required maxlength="150"')) +
      field('category', '归类', select('category', cats, p?.meta.category || '需求方案')) +
      field(
        'body',
        '正文',
        area(
          'body',
          '支持 Markdown',
          p?.body || p?.meta.summary || '',
          'required maxlength="64000" rows="11"',
        ),
      ),
    '发到项目群',
    async (d) => {
      await mutate('publish', { ...d, ...dest, kind: 'doc', previous: edit ? id : '', request });
      act('panel', 'assets');
    },
    { wide: true, left: btn('让我的搭档起草', 'personal', id, 'Bot', 'text') },
  );
}
function verify(id) {
  const p = findPost(id);
  const m = p.meta;
  modal(
    '验收 · ' + m.title + ' v' + m.version,
    `<div class="preview pre">${body(p.body.slice(0, 1400))}</div>` +
      field(
        'status',
        '验收结论',
        select('status', [
          ['passed', '验收通过'],
          ['returned', '退回修改'],
        ]),
      ) +
      field(
        'body',
        '验证了什么',
        area('body', '写明实际结果和仍有的问题', '', 'required rows="4" maxlength="4000"'),
      ),
    '发回群里',
    (d) => mutate('review', { ...d, post: id }),
    { posts: [id] },
  );
}
function comment(id) {
  const p = findPost(id);
  const group = room(p.room);
  const options = group.members.flatMap((user) => {
    const u = person(user);
    const chip = (bot) => {
      const name = mentionLabel(u, bot, group);
      return btn('@' + name, 'insertComment', name, bot ? 'Bot' : '', 'chip');
    };
    return u.mode === 'off' || group.policies[user] === 'off' ? [chip(false)] : [chip(true), chip(false)];
  });
  modal(
    '批注 · ' + p.meta.title,
    field('anchor', '位置', input('anchor', '例如，第 4 页 · 退款口径，或 01:25', '', 'maxlength="160"')) +
      field('body', '意见', area('body', '也可以 @ 同事或搭档', '', 'required maxlength="4000"')) +
      '<div class="row wrap">' +
      options.join('') +
      '</div>',
    '发布批注',
    async (d) => {
      await mutate('post', { ...d, ...context(p), kind: 'comment' });
      await asset(id);
    },
    { posts: [id] },
  );
}
async function legacyFile(key) {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open('field-assets', 1);
    req.onupgradeneeded = () => req.result.createObjectStore('files');
    req.onerror = () => reject(Error('无法读取旧原件'));
    req.onsuccess = () => {
      const db = req.result;
      const read = db.transaction('files').objectStore('files').get(key);
      read.onsuccess = () => {
        resolve(read.result);
        db.close();
      };
      read.onerror = () => reject(Error('无法读取旧原件'));
    };
  });
}
function importLegacy(choice = '0') {
  const source = JSON.parse(localStorage.getItem('crewloom.demo.v2') || 'null');
  const rooms = (source?.teams || []).flatMap((t) => t.projects.map((g) => ({ t, g })));
  if (!rooms.length)
    return modal(
      '导入原型记录',
      empty(
        '当前窗口找不到原型记录',
        '请用之前访问本机原型的浏览器，打开 http://127.0.0.1:47861/ 后导入。离线文件中的内容可以直接粘贴进群。',
      ),
    );
  const { t, g } = rooms[Number(choice)];
  const f = modal(
    '选择要分享的原型消息',
    select(
      'group',
      rooms.map(({ t, g }, i) => [i, t.name + ' / ' + g.name]),
      choice,
    ) +
      `<p class="hint">手动选中的原文或附件会发布到「${esc(room().name)}」，保留为历史引用。</p>` +
      g.posts
        .map((p, i) =>
          check(
            'posts',
            (p.bot || t.people[p.by]?.name || '') + ' · ' + (p.title || p.text || '').slice(0, 100),
            false,
            String(i),
          ),
        )
        .join(''),
    '导入所选',
    async (d, f) => {
      const indices = chosen(f, 'posts');
      if (!indices.length) throw Error('请先选择一条记录');
      const target = current();
      for (const i of indices) {
        const p = g.posts[+i],
          from = [g.name, p.bot || t.people[p.by]?.name, p.at].filter(Boolean).join(' · ');
        if (p.file) {
          const original = await legacyFile(p.file);
          if (original) {
            await upload([new File([original], p.title, { type: original.type })], { ...target, body: from });
            continue;
          }
        }
        const body = [p.title, p.text, p.detail].filter(Boolean).join('\n').slice(0, 32000);
        if (body) await call('post', { ...target, kind: 'import', from, body });
      }
      await refresh(true);
    },
  );
  f.elements.group.onchange = (e) => importLegacy(e.target.value);
}
acts({
  diff,
  isLatest,
  cats: () => cats,
  base64,
  bytes,
  saveBlob,
  blobFor,
  upload,
  assetCard,
  assetFilter,
  bindAssets,
  assetCount: () => latestAssets().length,
  assetExcerpt: excerpt,
  asset,
  assets,
  compare,
  chooseFile,
  download,
  category,
  writeDoc: (id) => writeDoc(id),
  editDoc: (id) => writeDoc(id, true),
  verify,
  comment,
  importLegacy,
  retryUpload: (id) => uploadOne(x.uploads.find((u) => u.id === id)),
  cancelUpload: (id) => {
    const item = x.uploads.find((u) => u.id === id);
    if (item) item.cancelled = true;
    x.uploads = x.uploads.filter((u) => u !== item);
    act('composeState');
  },
  insertComment: (name) => {
    const b = $('#f-body');
    b.value = '@' + name + ' ' + b.value;
    b.focus();
  },
});
