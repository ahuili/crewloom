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
  close,
  message,
  ask,
  body,
  when,
  person,
  personLabel,
  findPost,
  member,
  topic,
  room,
  current,
  chosen,
  acts,
  act,
  call,
  mutate,
  refresh,
  go,
  random,
  remember,
  today,
  label,
  fileSize,
  comma,
} from './core.js';

const types = {
  library: '资料目录',
  note: '个人笔记',
  code: '开发仓库',
  git: 'Git / Gitee 资料库',
  sqlite: 'SQLite',
  postgres: 'PostgreSQL / Hologres',
  api: '报表 API',
};
const icons = {
  library: 'FolderOpen',
  note: 'NotebookPen',
  code: 'SquareTerminal',
  git: 'GitCompareArrows',
  sqlite: 'Table2',
  postgres: 'Table2',
  api: 'ChartNoAxesCombined',
};
const db = ['sqlite', 'postgres', 'api'];
const find = (id) => x.private.sources.find((s) => s.id === id);
const list = () => x.private.sources.filter((s) => s.room === x.room);
const ruleItem = (r) =>
  act(
    'listButton',
    `${r.name} · 每天 ${r.at}`,
    `${r.enabled ? '已开启' : '已暂停'} · ${r.detail || r.question}`,
    'ruleView',
    r.id,
    'Clock3',
  );
async function sources() {
  if (!room()) return act('newRoom');
  await act('loadPersonal');
  const sources = list();
  const rules = x.private.rules.filter((r) => r.room === x.room);
  const summary = (s) => s.path || s.host || s.url || s.text?.slice(0, 80);
  const category = (title, kinds) => {
    const entries = sources.filter((s) => kinds.includes(s.type));
    return (
      heading(title) +
      entries
        .map(
          (s) =>
            `<div class="row item"><button type="button" class="row flex" data-action="sourceView" data-id="${s.id}">${icon(icons[s.type], 19)}<div class="flex"><b>${esc(s.name)}</b> ${s.enabled ? '' : tag('已停用')}<small class="ell">${esc(summary(s))}</small>${s.askers?.length ? `<small>${esc(member().bot)} · 可提问 ${s.askers.length} 人 · 可看 ${s.audience.length} 人</small>` : ''}</div></button>${ico('Settings2', '编辑授权', 'editSource', s.id)}</div>`,
        )
        .join('') +
      `<div class="row wrap spacedTop">${kinds.map((k) => btn(types[k], 'addSource', k, 'Plus', 'chip')).join('')}</div>`
    );
  };
  modal(
    '我的连接',
    `<div class="spread"><div class="row">${avatar(member().id, true)}<b>${esc(member().bot)} · ${esc(room().name)}</b></div>${btn('模型设置', 'ai', '', 'Sparkles', 'text')}</div><p class="hint">本机目录和草稿按账号、群分别保存。资料和报表可逐项授权给搭档。</p>` +
      category('本机知识与项目', ['library', 'note', 'code', 'git']) +
      category('只读业务数据', ['sqlite', 'postgres', 'api']) +
      heading('Computer Use', btn('打开 Computer Use', 'computer', '', 'MousePointerClick', 'chip')) +
      heading('定时汇总', btn('创建日报', 'newRule', '', 'Plus', 'text')) +
      (rules.map(ruleItem).join('') || '<p class="hint">由这台 Mac 定时读取获准的指标并发布。</p>') +
      heading('外部群', btn('管理渠道', 'channels', '', 'MessageSquareText', 'text')) +
      `<p class="hint">飞书、企业微信 · 导入群消息和转发成果</p>` +
      `<div class="row wrap spaced">${btn('录音与转写', 'speechSettings', '', 'AudioLines')}${btn('工具记录', 'audit', '', 'History')}</div>`,
  );
}
async function computer() {
  const f = modal(
    'Computer Use',
    '<p class="hint">Crewloom 直接读取当前桌面状态。点击、输入、滚动、拖拽和按键都会先生成一次性动作，只有你确认后才执行。</p><div id="computerState"><small>正在读取当前桌面…</small></div><div class="row wrap spacedTop">' + btn('刷新状态', 'computerRefresh', '', 'RotateCcw', 'chip') + btn('读取截图', 'computerScreenshot', '', 'MonitorPlay', 'chip') + '</div><div id="computerPreview"></div>' +
      heading('动作', btn('点击', 'computerClick', '', 'MousePointerClick', 'chip') + btn('输入文本', 'computerInput', '', 'PencilLine', 'chip') + btn('滚动', 'computerScroll', '', 'ChevronDown', 'chip') + btn('拖拽', 'computerDrag', '', 'GitCompareArrows', 'chip') + btn('按键', 'computerKey', '', 'CornerDownRight', 'chip') + btn('快捷键', 'computerHotkey', '', 'Settings2', 'chip')),
    '',
    null,
    { back: sources },
  );
  const update = async () => {
    const state = await call('local.computer', { action: 'state' });
    if (!f.isConnected) return;
    const windows = (state.windows || [])
      .slice(0, 8)
      .map((w) => '<div class="item"><b>' + esc(w.title || '未命名窗口') + '</b><small>' + esc([w.x, w.y].join(', ') + ' · ' + w.width + ' × ' + w.height) + '</small></div>')
      .join('');
    $('#computerState', f).innerHTML =
      '<div class="row wrap">' + tag(state.available ? 'provider 已就绪' : 'provider 不可用', state.available ? 'good' : 'risk') + tag(state.trusted ? '辅助功能已授权' : '需要系统辅助功能授权', state.trusted ? 'good' : 'risk') + '</div>' +
      '<p class="hint">前台应用 · ' + esc(state.frontmost || '未知') + ' · ' + esc(state.message || '') + '</p>' +
      (windows ? '<div class="stack">' + windows + '</div>' : '<p class="hint">当前没有可读取的前台窗口标题。</p>');
  };
  acts({
    computerRefresh: update,
    computerScreenshot: async () => {
      const shot = await call('local.computer', { action: 'screenshot' });
      if (!f.isConnected) return;
      const image = document.createElement('img');
      image.alt = '当前桌面截图';
      image.src = 'data:' + shot.mime + ';base64,' + shot.data;
      image.style.maxWidth = '100%';
      image.style.height = 'auto';
      image.style.borderRadius = '12px';
      $('#computerPreview', f).replaceChildren(image);
    },
    computerClick: () => computerForm('click', field('x', '横坐标', input('x', '例如 640', '', 'type="number" step="any" required')) + field('y', '纵坐标', input('y', '例如 420', '', 'type="number" step="any" required')) + field('button', '鼠标按键', select('button', [['left', '左键'], ['right', '右键']], 'left'))),
    computerInput: () => computerForm('input', field('text', '输入文本', area('text', '文本只用于这一次动作，不进入审计正文。', '', 'rows="4" maxlength="8000" required'))),
    computerScroll: () => computerForm('scroll', field('delta', '滚动量', input('delta', '正数向上，负数向下', '480', 'type="number" step="1" required'))),
    computerDrag: () => computerForm('drag', '<div class="twocol">' + field('x1', '起点横坐标', input('x1', '例如 300', '', 'type="number" step="any" required')) + field('y1', '起点纵坐标', input('y1', '例如 400', '', 'type="number" step="any" required')) + field('x2', '终点横坐标', input('x2', '例如 900', '', 'type="number" step="any" required')) + field('y2', '终点纵坐标', input('y2', '例如 650', '', 'type="number" step="any" required')) + '</div>'),
    computerKey: () => computerForm('key', field('key', '按键', input('key', '例如 RETURN、ESCAPE、LEFT', '', 'required'))),
    computerHotkey: () => computerForm('hotkey', field('keys', '快捷键组合', input('keys', '例如 COMMAND+L', '', 'required'))),
  });
  await update();
}
function computerForm(operation, content) {
  modal(
    '准备 Computer Use 动作',
    '<p class="hint">动作会绑定当前前台应用坐标。提交后还会弹出一次主人确认，确认前不会发送输入事件。</p>' + content,
    '生成一次性动作',
    async (data) => {
      const payload = { action: 'prepare', operation, ...data };
      for (const fieldKey of ['x', 'y', 'delta', 'x1', 'y1', 'x2', 'y2']) {
        if (fieldKey in data) {
          const parsed = Number(data[fieldKey]);
          if (!Number.isFinite(parsed)) throw Error('请输入有效的数字坐标或滚动量。');
          payload[fieldKey] = parsed;
        }
      }
      if (operation === 'hotkey') payload.keys = data.keys.split('+').map((key) => key.trim()).filter(Boolean);
      const plan = await call('local.computer', payload);
      let settled = false;
      ask(
        '确认 Computer Use',
        plan.summary + '。确认后只执行一次，执行记录会写入本机审计。',
        '确认执行',
        async () => {
          settled = true;
          await call('local.computer', { action: 'confirm', id: plan.id });
          message('Computer Use 动作已执行');
          await computer();
        },
        {
          danger: operation === 'input',
          cleanup: () => {
            if (!settled) call('local.computer', { action: 'cancel', id: plan.id }).catch(() => {});
          },
        },
      );
      return false;
    },
    { back: computer },
  );
}
function access(s, kind) {
  const r = room();
  const members = (fieldKey, ids = []) =>
    `<div class="choices">${r.members.map((id) => check(fieldKey, personLabel(id, r.members), ids.includes(id), id)).join('')}</div>`;
  const files = ['library', 'code'].includes(kind)
    ? field(
        'allowedFiles',
        '可回答的文件',
        area(
          'allowedFiles',
          '每行一个相对路径，例如 研究/术语表.md',
          s.allowedFiles?.join('\n') || '',
          'rows="3"',
        ),
        '只使用指定文件的内容。',
      )
    : '';
  return `<details ${s.askers?.length ? 'open' : ''}><summary>授权 ${esc(member().bot)} 在本群回答</summary>${files}
     ${field('keyword', '提问触发词', input('keyword', db.includes(kind) ? '默认匹配钱包、消耗、发放等' : '例如，退款口径', s.keyword || ''))}
     ${heading('谁可以发起查询')}${members('askers', s.askers)}${heading('谁可以看到结果', btn('选择全群', 'allAudience', '', '', 'text mini'))}${members('audience', s.audience)}
     <p class="hint">同时满足提问人和全体群成员的权限时才会查询。新成员加入后需重核范围。</p></details>`;
}

function metricInput(name = '', definition = {}) {
  return `<div class="row reportField"><input aria-label="指标列名" placeholder="例如 error_count" name="column" value="${esc(name)}" maxlength="63"><input aria-label="指标名称" placeholder="错误次数" name="label" value="${esc(definition.label)}" maxlength="32"><input aria-label="单位" name="unit" maxlength="12" placeholder="次" value="${esc(definition.unit)}">${ico('X', '移除指标', 'dropMetric')}</div>`;
}
function reportSettings(s, kind) {
  const custom = !!s.fields;
  const opts = [
    ['spent', '实际消耗'],
    ['issued', '发放'],
    ['count', '扣费次数'],
  ];
  const metrics = opts
    .map(([k, n]) => check('metrics', n, !s.metrics || custom || s.metrics.includes(k), k))
    .join('');
  const table =
    kind === 'api'
      ? ''
      : `<div class="twocol">${field('table', '每日汇总表或视图', input('table', 'schema.table', s.columns?.table || 'wallet_daily', 'required'))}${field('day', '日期字段', input('day', '格式 YYYY-MM-DD', s.columns?.day || 'day', 'required'))}</div>`;
  const mapping =
    kind === 'api'
      ? ''
      : `<details><summary>钱包字段映射</summary>${[
          ['spent', '实扣积分', 'spent'],
          ['issued', '发放积分', 'issued'],
          ['count', '扣费次数', 'charge_count'],
        ]
          .map(([k, n, v]) => field(k, n, input(k, '', s.columns?.[k] || v)))
          .join('')}</details>`;
  const dimensions =
    kind === 'api'
      ? ''
      : `<details ${s.dimension ? 'open' : ''}><summary>按业务限制与拆分</summary><div class="twocol">${field('dimension', '业务字段', input('dimension', '例如 product_name', s.dimension || '', 'maxlength="63"'))}${field('groups', '允许查询的业务名', input('groups', 'ReachBuddy, 数据服务', (s.groups || []).join('，')))}</div><p class="hint">最多 8 个业务，逗号分隔。填写后所有查询只统计这些业务。可以问「昨天消耗为什么变了，按业务看」。</p></details>`;
  const customFields = custom
    ? Object.entries(s.fields)
        .map(([name, field]) => metricInput(name, field))
        .join('')
    : metricInput();
  return (
    field(
      'template',
      '查询范围',
      select(
        'template',
        [
          ['wallet', '钱包日汇总'],
          ['custom', '自定义业务日汇总'],
        ],
        custom ? 'custom' : 'wallet',
      ),
    ) +
    table +
    `<section id="walletMetrics" ${custom ? 'hidden' : ''}>${mapping}${heading('允许的指标')}<div class="choices">${metrics}</div></section>
     <section id="customMetrics" ${custom ? '' : 'hidden'}>${heading('列名、指标名称和单位', btn('新增指标', 'addMetric', '', 'Plus', 'text mini'))}<div id="customFields">${customFields}</div><p class="hint">每项指标按天求和。群答疑需指定提问触发词，例如「接口日报」。</p></section>` +
    check('metrics', '允许相邻日比较', !s.metrics || s.metrics.includes('compare'), 'compare') +
    dimensions
  );
}
function metricFields(form) {
  if (form.elements.template?.value !== 'custom') return [];
  const fields = $$('.reportField', form).map((row) =>
    Object.fromEntries($$('input', row).map((el) => [el.name, el.value.trim()])),
  );
  if (!fields.length || fields.some((item) => !item.column || !item.label))
    throw Error('请填写每个指标的列名和名称。');
  return fields;
}
function exampleQuestion(source) {
  if (source?.fields) return `昨天${Object.values(source.fields)[0].label}是多少？`;
  if (source?.metrics && !source.metrics.includes('spent'))
    return source.metrics.includes('issued') ? '昨天发放了多少？' : '昨天扣费几次？';
  return '昨天实际消耗是多少？';
}
function checkout(kind, remote, after) {
  const request = random();
  const where = current();
  const inputURL = field(
    'remote',
    'Git 克隆地址',
    input('remote', 'https://gitee.com/团队/仓库.git', '', 'required'),
    '支持 HTTPS 和 git@ 地址，使用本机的 Git 登录凭据。',
  );
  const name =
    kind === 'code'
      ? field('repo', '关联的仓库', input('repo', '默认读取地址中的仓库名', '', 'maxlength="100"'))
      : field(
          'name',
          '资料库名称',
          input(
            'name',
            '例如，客户访谈',
            remote ? '' : topic().title.slice(0, 75) + ' · 资料',
            'maxlength="100"',
          ),
        );
  modal(
    remote ? '从 Git / Gitee 接入' : '新建本机资料库',
    (remote ? inputURL : '') +
      name +
      `<p class="hint">Crewloom 会在本机为「${esc(room().name)}」${remote ? '下载一个独立工作目录' : '创建独立的 Git 仓库，保存你选择的资料和版本'}。可以在「我的连接」查看位置。</p>`,
    remote ? '下载并关联' : '创建资料库',
    async (d) => {
      const source = await call('local.checkout', { ...d, ...where, type: kind, request });
      await act('loadPersonal');
      if (after) await after(source);
      else await sourceView(source.id);
    },
    { wait: remote ? '正在下载…' : '正在创建…', back: () => editor(kind, null, after) },
  );
}
function editor(kind, existing = null, after = null) {
  const s = existing || {};
  const database = db.includes(kind),
    connection = kind === 'api' || kind === 'postgres';
  const name = field('name', '显示名称', input('name', '默认使用目录或数据源名称', s.name || ''));
  const repository = !existing && ['code', 'git'].includes(kind);
  const reusable = !existing && ['library', 'code', 'git'].includes(kind) ? recentFolders(kind) : [];
  const shortcuts = reusable.length
    ? `<details class="spaceBottom"><summary>使用其他项目群的本机目录</summary>
    <p class="hint">同一个目录里的改动会相互可见。新连接单独设置答疑授权。</p>
    ${reusable.map((from) => act('listButton', from.name + ' · ' + room(from.room).name, from.path, 'reuseDirectory', from.id, 'FolderOpen')).join('')}
  </details>`
    : '';
  if (reusable.length)
    acts({
      reuseDirectory: async (id) => {
        const source = await linkDirectory(id);
        if (after) await after(source);
        else await sourceView(source.id);
      },
    });
  const setup = repository
    ? `<div class="row wrap spaceBottom">${btn('从 Git / Gitee 接入', 'checkout', '', 'Download', 'chip strong')}${kind === 'git' ? btn('新建本机资料库', 'newDocsRepo', '', 'Plus', 'chip') : ''}</div>`
    : '';
  if (repository)
    acts({ checkout: () => checkout(kind, true, after), newDocsRepo: () => checkout(kind, false, after) });
  const folder = ['library', 'code', 'git', 'sqlite'].includes(kind)
    ? field(
        'path',
        kind === 'sqlite' ? '本机数据库文件' : '本机目录',
        `<div class="row">${input('path', '点击选择，或输入完整路径', s.path, 'required')}${btn('选择', 'selectPath', kind, 'FolderOpen')}</div>`,
        kind === 'git' ? '也可以选择已克隆到电脑上的 Git 仓库根目录。' : '',
      )
    : '';
  const repo =
    kind === 'code'
      ? field(
          'repo',
          '关联代码库',
          input('repo', '默认使用目录名', s.repo || topic()?.repos[0] || '', 'list="repos"') +
            `<datalist id="repos">${topic()
              .repos.map((n) => `<option value="${esc(n)}"></option>`)
              .join('')}</datalist>`,
        )
      : '';
  const pg =
    kind === 'postgres'
      ? field('host', '主机', input('host', '数据库主机名', s.host, 'required')) +
        `<div class="twocol">${field('port', '端口', input('port', '', s.port || 5432, 'type="number" min="1" max="65535" required'))}${field('database', '数据库', input('database', '', s.database, 'required'))}</div>` +
        field('user', '只读账号', input('user', '', s.user, 'required'))
      : '';
  const web =
    kind === 'api'
      ? field(
          'url',
          '汇总 API',
          input('url', 'https://…/wallet/daily', s.url, 'type="url" required'),
          'GET 请求传入 start、end 和 metrics，响应为 rows 数组，每项含 day 及获准的指标列。',
        )
      : '';
  const secret = connection
    ? field(
        'secret',
        kind === 'api' ? 'Bearer Token' : '口令',
        input(
          'secret',
          s.auth ? '已保存，留空沿用' : '仅存于本机系统钥匙串',
          '',
          'type="password" autocomplete="new-password"',
        ),
      )
    : '';
  const note =
    kind === 'note'
      ? field(
          'text',
          '笔记',
          area('text', '只有你能看到，按需为搭档授权。', s.text, 'required rows="6" maxlength="48000"'),
        )
      : '';
  const r = room();
  modal(
    (existing ? '编辑' : '添加') + ' · ' + types[kind],
    `<p class="hint">${esc(r.name)} · ${esc(member().bot)}</p>` +
      setup +
      shortcuts +
      folder +
      repo +
      name +
      note +
      pg +
      web +
      secret +
      (database ? reportSettings(s, kind) : '') +
      (database || ['note', 'library', 'code'].includes(kind) ? access(s, kind) : '') +
      (existing
        ? `<div class="row wrap spaced">${btn(s.enabled ? '停用' : '启用', 'toggleSource', s.id, '', 'text')}${btn('解除关联', 'removeSource', s.id, 'Trash2', 'text dangerText')}</div>`
        : ''),
    '保存连接',
    async (d, f) => {
      const src = await call('local.source', {
        ...d,
        id: s.id || '',
        room: r.id,
        type: kind,
        port: +d.port || 5432,
        fields: metricFields(f),
        groups: comma(d.groups),
        enabled: s.enabled ?? true,
        allowedFiles:
          d.allowedFiles
            ?.split('\n')
            .map((n) => n.trim())
            .filter(Boolean) || [],
        metrics: chosen(f, 'metrics'),
        askers: chosen(f, 'askers'),
        audience: chosen(f, 'audience'),
      });
      await act('loadPersonal');
      if (after) await after(src);
      else await sourceView(src.id);
    },
    { back: sources },
  );
  if (database) {
    const selector = $('#f-template');
    selector.onchange = () => {
      $('#walletMetrics').hidden = selector.value === 'custom';
      $('#customMetrics').hidden = selector.value !== 'custom';
    };
  }
}
function recentFolders(kind) {
  const current = new Set(
    list()
      .filter((s) => s.type === kind)
      .map((s) => s.path),
  );
  return x.private.sources.filter((s) => {
    if (!s.enabled || s.type !== kind || room(s.room)?.team !== x.team || current.has(s.path)) return false;
    current.add(s.path);
    return true;
  });
}
async function linkDirectory(id) {
  const source = await call('local.linkDirectory', { id, room: x.room });
  await act('loadPersonal');
  return source;
}
function sourceView(id) {
  const s = find(id);
  if (!s) return sources();
  if (!s.enabled) return editor(s.type, s);
  if (db.includes(s.type)) return query(id);
  if (s.type === 'note')
    return modal(
      s.name,
      `<div class="pre">${body(s.text)}</div><div class="row spaced">${btn('编辑授权', 'editSource', id, 'Pencil')}${btn('用于起草', 'useNote', id, 'Bot')}</div>`,
      '',
      null,
      { back: sources },
    );
  if (s.type === 'library') return browse(id);
  return git(id);
}
async function browse(id) {
  const s = find(id);
  const f = modal(
    '本机资料 · ' + s.name,
    `<div class="row">${input('query', '搜索文件名或正文')}${btn('重新读取', 'browseRefresh', '', 'RotateCcw')}</div><div id="localFiles"></div>`,
    '搜索',
    async (d) => {
      await update(d.query);
      return false;
    },
    { back: sources, left: btn('编辑授权', 'editSource', id, 'Settings2', 'text mini') },
  );
  const update = async (query) => {
    const container = $('#localFiles', f);
    container.innerHTML = '<small>正在读取…</small>';
    const result = await call('local.browse', { id, query });
    if (!f.isConnected) return;
    container.innerHTML =
      (result.limited ? '<p class="hint">已限制结果数量，可缩小检索范围。</p>' : '') +
        result.results
          .map((v) =>
            act(
              'listButton',
              v.file,
              v.excerpt || fileSize(v.size) + ' · ' + when(v.changed),
              'readLocal',
              v.file,
              'FileText',
            ),
          )
          .join('') || empty('没有匹配的资料');
  };
  acts({
    browseRefresh: () => update($('#f-query').value),
    readLocal: async (file) => {
      const r = await call('local.browse', { id, file });
      modal(
        file,
        `<pre class="preview">${esc(r.text || '此格式无法直接提取文字。')}</pre>${r.text ? `<div class="row wrap">${btn('给我的搭档起草', 'useLocal', file, 'Bot')}${btn('设置群答疑授权', 'allowLocal', file, 'ShieldCheck')}</div>` : ''}`,
        '',
        null,
        { wide: true, back: () => browse(id) },
      );
      acts({
        useLocal: () => act('prepare', '', true, '', null, { localFile: file, library: id }),
        allowLocal: () => {
          editor(s.type, { ...s, allowedFiles: [...new Set([...(s.allowedFiles || []), file])] });
          const area = $('#f-allowedFiles');
          area.closest('details').open = true;
          area.scrollIntoView({ block: 'center' });
          $('#f-keyword').focus();
        },
      });
    },
  });
  await update('');
}
function query(id) {
  const s = find(id);
  modal(
    '本人试查 · ' + s.name,
    `<p class="hint">仅在当前窗口显示。群答疑会在取数前重新检查成员与授权。</p>` +
      field('query', '查询口径', input('query', '', exampleQuestion(s), 'required')) +
      `<div id="dataReply" class="pre"></div><div class="row wrap spaced">${btn('查询权限', 'editSource', id, 'Settings2')}${btn('设为日报', 'newRule', id, 'Clock3')}${btn('在群里提问', 'mentionQuery', id, 'AtSign')}</div>`,
    '读取汇总',
    async (d) => {
      const result = await call('local.query', { id, query: d.query });
      $('#dataReply').textContent = result.text;
      return false;
    },
    { back: sources },
  );
}
function newRule(id) {
  const dbs = list().filter((s) => db.includes(s.type) && s.enabled);
  if (!dbs.length) return message('请先添加一个只读数据连接。');
  modal(
    '创建日报',
    field(
      'source',
      '数据连接',
      select(
        'source',
        dbs.map((s) => [s.id, s.name]),
        id,
      ),
    ) +
      field('question', '每日问题', input('question', '', exampleQuestion(find(id) || dbs[0]), 'required')) +
      `<div class="twocol">${field('at', '每天执行', input('at', '', '09:00', 'type="time" required'))}${field('until', '截止日期', input('until', '', today(Date.now() + 30 * 86400000), 'type="date" required'))}</div><p class="hint">在本机登录并保持应用运行。每天到点后按权限在「${esc(room().name)}」自动发一次。当日本机离线时，恢复在线后补发。</p>`,
    '开启定时发送',
    async (d) => {
      await call('local.rule', { ...d, ...current() });
      return sources();
    },
  );
}
function ruleView(id) {
  const r = x.private.rules.find((r) => r.id === id);
  modal(
    '定时汇总',
    `<p>${esc(r.name)} · ${esc(r.at)} · 截至 ${esc(r.until)}</p><blockquote>${esc(r.question)}</blockquote><p class="hint">${esc(r.detail || '等待首次运行')}</p><div class="row wrap spaced">${r.enabled ? btn('立即发送一次', 'runRule', id, 'Send') : ''}${btn(r.enabled ? '暂停' : '恢复', 'switchRule', id, 'Clock3')}${btn('移除', 'deleteRule', id, 'Trash2')}</div>`,
    '',
    null,
    { back: sources },
  );
}
async function ruleAction(id, action) {
  await call('local.rule', { id, action });
  await sources();
}
async function changes(id, jobId = '') {
  const source = find(id);
  if (!source?.enabled) throw Error('请先启用这个目录的连接。');
  const read = (file) => call('local.repository', { id, action: 'diff', file });
  const result = await read('');
  const labels = { A: '新增', D: '删除', M: '修改', U: '冲突', T: '类型变更' };
  const listing = result.files
    .map((entry, i) =>
      btn(`${labels[entry.change] || '变更'}　${entry.name}`, 'showPatch', i, '', 'patchLink'),
    )
    .join('');
  const f = modal(
    '本机改动 · ' + source.repo,
    `<p class="hint">${esc(result.branch)} · ${esc(result.head.slice(0, 10) || '首次提交前')} · 显示当前工作区全部未提交内容，仅我可见。</p>
    ${result.skipped ? `<p class="hint">已略过 ${result.skipped} 个受保护或超出预览限制的文件。</p>` : ''}
    ${listing ? `<div class="patchView"><section>${listing}</section><div id="patchLines" class="diff"></div></div>` : empty('当前没有可预览的改动')}`,
    '',
    null,
    { wide: true, back: () => (jobId ? act('job', jobId) : git(id)) },
  );
  let selected;
  async function showPatch(index) {
    const selection = (selected = Number(index));
    const output = $('#patchLines', f);
    $$('.patchLink', f).forEach((el, i) => el.classList.toggle('sel', i === selection));
    output.textContent = '正在读取…';
    try {
      const data = await read(result.files[selection].name);
      if (!f.isConnected || selected !== selection) return;
      const lines = data.patch.split('\n');
      const rows = lines.slice(0, 2400).map((line) => {
        const type = line.startsWith('+')
          ? 'add'
          : line.startsWith('-')
            ? 'del'
            : line.startsWith('@@')
              ? 'hunk'
              : '';
        return `<div class="${type}">${esc(line)}</div>`;
      });
      if (data.truncated || lines.length > 2400) rows.push('<small>其余内容请用本机编辑器查看。</small>');
      output.innerHTML = rows.join('');
      output.scrollTop = 0;
    } catch (err) {
      if (selected === selection) output.textContent = err.message;
    }
  }
  acts({ showPatch });
  if (result.files.length) await showPatch(0);
}
async function git(id) {
  const s = find(id);
  if (!s) return sources();
  const info = await call('local.repository', { id, action: 'inspect' });
  const records = s.type === 'git';
  const stats = info.git
    ? `<div class="row wrap">${tag(info.branch, 'good')}${tag(info.head.slice(0, 12) || '未提交')}${info.upstream ? tag(info.upstream) : ''}</div><pre class="preview">${esc(info.changes || '工作区干净')}</pre>`
    : empty('普通文件夹', '可以直接在这里开始开发。');
  const controls = records
    ? btn('读取资料', 'records', id, 'BookOpen') +
      (info.remote
        ? btn('拉取', 'gitPull', id, 'Download') + btn('推送…', 'gitPush', id, 'ArrowUpRight')
        : info.git
          ? btn('关联 Git / Gitee 远端', 'manageRemote', id, 'GitCompareArrows')
          : '')
    : (info.git
        ? btn('本机改动', 'changes', id, 'GitCompareArrows') + btn('新工作树', 'worktree', id, 'Plus')
        : '') +
      btn('转入开发', 'devAt', id, 'SquareTerminal') +
      btn('浏览代码', 'browse', id, 'FolderOpen');
  const others = !records && info.git ? info.worktrees.filter((p) => p !== s.path) : [];
  modal(
    s.name,
    `<p class="hint">${esc(s.path)}</p>${stats}<div class="row wrap spaced">${controls}${btn('编辑连接', 'editSource', id, 'Settings2', 'text')}</div>` +
      (others.length
        ? heading('可用工作树') +
          others
            .map((p) => act('listButton', p, '挂载到本群', 'selectWorktree', p, 'GitCompareArrows'))
            .join('')
        : '') +
      (info.history
        ? heading('近期提交', records ? '' : btn('记录本次提交', 'gitReceipt', id, 'ArrowUpRight', 'text')) +
          `<pre>${esc(info.history)}</pre>`
        : ''),
    '',
    null,
    { back: sources },
  );
  acts({
    gitReceipt: () =>
      act('receiptFromRepo', {
        repo: s.repo,
        branch: info.branch,
        commit: info.head,
        description: info.history.split('\n')[0].replace(/^[a-f0-9]+ /, ''),
      }),
    worktree: () =>
      modal(
        '创建独立工作树',
        field('base', '基线分支', select('base', info.branches, info.branch)) +
          field('branch', '新分支', input('branch', '例如 feature/store-query', '', 'required')) +
          `<p class="hint">在仓库旁创建新目录，基于已提交的版本开始。</p>`,
        '创建并挂载',
        async (d) => {
          const v = await call('local.repository', { ...d, id, action: 'worktree' });
          await act('loadPersonal');
          return git(v.id);
        },
      ),
    selectWorktree: async (path) => {
      const v = await call('local.repository', { id, action: 'select', path });
      await act('loadPersonal');
      return git(v.id);
    },
  });
}
function manageRemote(id) {
  const fields = field(
    'remote',
    'Git / Gitee 地址',
    input('remote', 'https://gitee.com/团队/资料库.git', '', 'required maxlength="1000"'),
    '使用本机 Git 的登录凭据。关联后可手动拉取和推送当前分支。',
  );
  modal(
    '关联资料库远端',
    fields,
    '关联远端',
    async (d) => {
      await call('local.repository', { id, action: 'remote', remote: d.remote });
      await git(id);
    },
    { back: () => git(id) },
  );
}
function reviewMerge(id, plan) {
  const inspect = btn('看远端资料', 'remoteRecords', id, 'History');
  const changed = `<pre class="preview">${esc(plan.files)}</pre>`;
  if (!plan.mergeable) {
    modal(
      '本机和远端各有改动',
      `<p>另有代码或非文稿变更，请在 Git 中处理。本机和远端的提交已分开保留。</p>${changed}${inspect}`,
      '',
      null,
      { back: () => git(id) },
    );
    return;
  }
  const conflict = plan.overlap.map((item, i) => {
    const choices = [
      ['local', item.local ? '用本机版本' : '按本机删除'],
      ['remote', item.remote ? '用远端版本' : '按远端删除'],
    ];
    const both = item.remote && item.local;
    if (both) choices.unshift(['both', '两份都保留']);
    const control = select('resolve' + i, choices, both ? 'both' : item.local ? 'local' : 'remote');
    return `<section class="box"><div class="spread"><b>${esc(item.name)}</b>${both ? btn('对比内容', 'compareRecords', i, 'GitCompareArrows', 'text mini') : ''}</div>${control}<div id="mergeDiff${i}"></div></section>`;
  });
  const actual = `<p class="hint">将 ${esc(plan.local.slice(0, 8))} 和远端 ${esc(plan.remote.slice(0, 8))} 合并为一次本机提交。${plan.related ? '' : '两个仓库独立创建，各自的历史会一起保留。'}合并后可以再推送。</p>`;
  const contents = conflict.length
    ? heading('同名变更 · ' + conflict.length) +
      conflict.join('') +
      `<details><summary>全部文件差异</summary>${changed}</details>`
    : heading('将合并互不冲突的资料') + changed;
  const form = modal(
    '本机和远端各有改动',
    actual + contents,
    '合并到本机',
    async (d) => {
      const resolution = Object.fromEntries(plan.overlap.map((v, i) => [v.name, d['resolve' + i]]));
      await call('local.repository', {
        id,
        action: 'merge',
        local: plan.local,
        remote: plan.remote,
        resolution,
      });
      await git(id);
      message('两边的资料已合并到本机');
    },
    { back: () => git(id), wide: true, left: inspect, wait: '正在合并…' },
  );
  acts({
    compareRecords: async (i) => {
      const file = plan.overlap[+i].name;
      const pre = $('#mergeDiff' + i, form);
      if (pre.hasChildNodes()) {
        pre.replaceChildren();
        return;
      }
      const read = (ref) => call('local.repository', { id, action: 'read', file, ref });
      const [before, after] = await Promise.all([read('HEAD'), read('FETCH_HEAD')]);
      pre.innerHTML = `<div class="preview"><small>− 本机　+ 远端</small>${act('diff', before.text, after.text)}</div>`;
    },
  });
}
async function syncGit(id, action) {
  const info = await call('local.repository', { id, action });
  if (info.conflict) return reviewMerge(id, info);
  await git(id);
  message(action === 'pull' ? '已拉取资料' : '已推送资料');
}
async function records(id, ref = 'HEAD') {
  const read = (file) => call('local.repository', { id, action: 'read', ref, file });
  const res = await read('');
  modal(
    '资料库 · ' + ref,
    res.files.map((v) => act('listButton', v, '', 'readRecord', v, 'FileText')).join('') ||
      empty('暂无已提交的 Markdown 资料'),
    '',
    null,
    { back: () => git(id) },
  );
  acts({
    readRecord: async (file) => {
      const r = await read(file);
      modal(
        file,
        `<div class="preview pre">${body(r.text)}</div>`,
        '发布为群文档',
        async () => {
          await mutate('publish', {
            ...current(),
            kind: 'doc',
            title: file.split('/').at(-1).slice(0, 145),
            body: r.text,
          });
          act('panel', 'assets');
        },
        { wide: true, back: () => records(id, ref) },
      );
    },
  });
}
async function exportGit(id) {
  const p = findPost(id);
  if (p.room !== x.room) go(p);
  await act('loadPersonal');
  const repos = list().filter((s) => s.type === 'git' && s.enabled);
  if (!repos.length) return editor('git', null, () => exportGit(id));
  modal(
    '保存到本机资料仓库',
    `<blockquote>${esc(label(p))}</blockquote>` +
      field(
        'id',
        'Git 资料仓库',
        select(
          'id',
          repos.map((s) => [s.id, s.name]),
        ),
      ) +
      field(
        'directory',
        '归档到',
        select(
          'directory',
          ['来源', '方案', '决定', '验证'],
          p.kind === 'decision' ? '决定' : p.kind === 'delivery' ? '验证' : '来源',
        ),
      ) +
      `<p class="hint">生成带作者、原始编号和版本的 Markdown，在本机单独提交该文件。推送由你在资料库里发起。</p>`,
    '保存并提交',
    async (d) => {
      const res = await call('local.repository', { ...d, post: id, action: 'save' });
      await git(d.id);
      message('已提交 ' + res.commit.slice(0, 10));
    },
  );
}
function ai(after) {
  const settings = x.state.ai;
  const agents = x.state.agents || [];
  const modelAgents = agents.filter((agent) => agent.runnable && agent.canAnswer);
  const provider = after
    ? modelAgents[0]?.id || 'api'
    : settings.provider === 'api' || settings.provider === 'offline' || modelAgents.some((agent) => agent.id === settings.provider)
      ? settings.provider
      : modelAgents[0]?.id || 'api';
  const agentHint = agents.length
    ? '本机已发现 ' + agents.map((agent) => agent.label + (agent.runnable ? '（可直接使用）' : '（桌面应用）')).join('、')
    : '暂未发现本机 Agent';
  const form = modal(
    after ? '为私人草稿选择模型' : '模型与 Agent',
    field(
      'provider',
      '搭档答疑、归档与实报',
      select(
        'provider',
        [
          ...modelAgents.map((agent) => [agent.id, '本机 ' + agent.label + ' CLI']),
          ['api', '内置 Agent · 兼容 Chat Completions'],
          ['offline', '本地摘录与检索'],
        ],
        provider,
      ),
    ) +
      `<div id="apiFields">${field('url', 'API 根地址', input('url', 'https://ark.cn-beijing.volces.com/api/v3 或本机 /v1', settings.url || ''))}${field('model', '模型或接入点 ID', input('model', '豆包、千问或本机模型', settings.model || ''))}${field('secret', 'API Key', input('secret', settings.auth ? '留空沿用已有密钥' : '本地模型可留空', '', 'type="password" autocomplete="new-password"'))}${settings.auth ? check('removeKey', '移除已保存的密钥') : ''}</div>` +
      check('auto', '跟随讨论自动刷新实报', settings.auto) +
      field(
        'engine',
        '默认开发工具',
        select('engine', act('engines') || [], settings.engine),
        agentHint + '。依赖本机工具及登录状态，每次工作仍可以重选。',
      ) +
      `<p class="hint">当前群的相关讨论、被引用的文件内容和你选中的资料会交给所选模型。开发结果先进入私人草稿。</p>`,
    after ? '保存并继续起草' : '保存设置',
    async (d) => {
      if (after && d.provider === 'offline') throw Error('请选用本机 Agent 或兼容接口来生成草稿。');
      if (d.provider !== 'api' && d.provider !== 'offline' && !modelAgents.some((agent) => agent.id === d.provider))
        throw Error('这台 Mac 还没有检测到所选 Agent 的命令行。可以选择兼容接口。');
      await call('local.settings', { ...d, auto: !!d.auto, removeKey: !!d.removeKey });
      act('clearBrief');
      await refresh(true);
      if (after) await after();
    },
  );
  const update = () => {
    $('#apiFields').hidden = form.elements.provider.value !== 'api';
  };
  form.elements.provider.onchange = update;
  update();
}
async function audit() {
  await act('loadPersonal');
  const logs = x.private.log;
  modal(
    '本机工具记录',
    heading('最近运行 · 仅你可见') +
      (logs
        .slice(0, 40)
        .map(
          (l) =>
            `<div class="item"><h3>${esc(l.operation)} <small>${when(l.updated)} · ${esc(room(l.room)?.name || '本机')}</small></h3><p>${esc(l.detail)}</p>${l.sender ? `<small>提问人 ${esc(person(l.sender).name)}</small>` : ''}${l.post ? btn('定位', 'locate', l.post, 'ArrowUpRight', 'text mini') : ''}</div>`,
        )
        .join('') || '<small>暂无查询记录</small>') +
      heading('我的模型调用') +
      x.private.usage
        .map(
          (u) =>
            `<div class="item spread"><span>${esc(u.purpose)} · ${esc(u.model)}<small>${when(u.updated)}</small></span><small>输入 ${esc(u.usage.input_tokens ?? u.usage.prompt_tokens ?? '—')} · 输出 ${esc(u.usage.output_tokens ?? u.usage.completion_tokens ?? '—')} tokens</small></div>`,
        )
        .join(''),
  );
}
acts({
  recentFolders,
  linkDirectory,
  useNote: (id) => act('prepare', '', true, '', null, { note: id }),
  manageRemote,
  changes: (id) => changes(id),
  jobChanges: (id, button) => changes(id, button.dataset.job),
  addMetric: () => {
    if ($$('.reportField').length >= 8) throw Error('最多设置 8 个指标。');
    $('#customFields').insertAdjacentHTML('beforeend', metricInput());
  },
  dropMetric: (_, button) => button.closest('.reportField').remove(),
  ai: () => ai(),
  configureDraft: ai,
  sources,
  sourceView,
  addSource: (kind) => editor(kind),
  addCode: () => editor('code'),
  editSource: (id) => editor(find(id).type, find(id)),
  audit,
  computer,
  browse,
  git,
  records: (id) => records(id),
  exportGit,
  newRule,
  ruleView,
  selectPath: async (type) => {
    const r = await call('local.choose', { type });
    if (r.path) $('#f-path').value = r.path;
  },
  allAudience: () => $$('input[name=audience]').forEach((el) => (el.checked = true)),
  toggleSource: async (id) => {
    await call('local.sourceAction', { id, action: find(id).enabled ? 'disable' : 'enable' });
    await sources();
  },
  removeSource: (id) =>
    ask(
      '解除关联',
      '将移除本机授权，并停用绑定的定时任务。',
      '解除',
      async () => {
        await call('local.sourceAction', { id, action: 'remove' });
        await sources();
      },
      { danger: true },
    ),
  devAt: (id) => {
    remember('dirs.' + x.room + '.' + x.topic, [id]);
    return act('develop');
  },
  remoteRecords: (id) => records(id, 'FETCH_HEAD'),
  gitPull: (id) => syncGit(id, 'pull'),
  gitPush: (id) =>
    ask('推送资料仓库', '把本机当前分支的提交推送到 origin，仓库成员将能查看。', '推送', () =>
      syncGit(id, 'push'),
    ),
  mentionQuery: (id) => {
    const question = $('#f-query').value;
    close();
    const b = $('#human');
    b.value = '@' + member().bot + ' ' + (find(id).keyword || '') + question;
    b.oninput();
    b.focus();
  },
  runRule: (id) => ruleAction(id, 'run'),
  switchRule: (id) => ruleAction(id, x.private.rules.find((r) => r.id === id).enabled ? 'pause' : 'resume'),
  deleteRule: (id) => ruleAction(id, 'remove'),
});
