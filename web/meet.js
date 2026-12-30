import {
  x,
  $,
  $$,
  esc,
  icon,
  btn,
  ico,
  tag,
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
  fmt,
  stamp,
  when,
  person,
  findPost,
  member,
  room,
  current,
  chosen,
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
  busy,
  fileSize,
  options,
} from './core.js';

import { microphone, decodeRecording, wave, joinPCM, recordingTimes } from './audio.js';
import { saveRecording, savedRecordings, clearRecordings } from './recordingQueue.js';

let capture = null,
  viewer = null,
  sound = null;
const modes = { waiting: '会议中', recording: '正在录音', paused: '录音暂停', ended: '会议结束' };
const active = () => x.state?.meetings.find((m) => m.room === x.room && !m.ended);
const parseWords = (words) =>
  words
    .split('\n')
    .map((l) => l.split('=>').map((s) => s.trim()))
    .filter(([a, b]) => a && b);
const fix = (text, keywords) =>
  parseWords(keywords).reduce((s, [word, correction]) => s.replaceAll(word, () => correction), text);
const voiceMode = () => (x.state.speechSettings.mode === 'qwen' ? '千问实时 · 云端' : 'SenseVoice · 本机');
const glossary = (rid) =>
  local(
    'words.' + rid,
    'Rich Body => ReachBuddy\nREACH BODY => ReachBuddy\nM C P => MCP\nHOLIG GA => Hologres',
  );
const liveTime = (m) => m.parts?.reduce((v, p) => v + p.duration, 0) || 0;
let recovered = [];
const inRoom = () => recovered.filter((item) => item.room === x.room && item.scope === x.state?.scope);
async function restoreRecordings() {
  const scope = x.state.scope;
  const records = await savedRecordings(scope).catch(() => []);
  if (x.state?.scope !== scope) return;
  recovered = records.filter(
    (item) =>
      room(item.room)?.joined === item.joined && x.state.meetings.some((m) => m.id === item.payload.meeting),
  );
  const expired = records.filter((item) => !recovered.includes(item));
  if (expired.length) await clearRecordings(expired.map((i) => i.request));
  if (records.length) paint();
}
function downloadRecording(items) {
  if (!items.length) throw Error('没有待发录音。');
  const blocks = items.map((p) => new Int16Array(act('bytes', p.bytes).buffer.slice(44)));
  act('saveBlob', new Blob([wave(joinPCM(blocks))], { type: 'audio/wav' }), '待同步录音.wav');
}
function recoveryBar() {
  const parts = inRoom();
  if (!parts.length || capture?.rid === x.room) return '';
  return `<button class="bar full row" data-action="recoverSound">${icon('AudioLines', 15)}<span class="flex">${parts.length} 段录音待恢复 · 仅在这台设备上</span>${icon('ChevronRight', 14)}</button>`;
}
function recoveryList() {
  const meetings = Array.from(new Set(inRoom().map((p) => p.payload.meeting)));
  if (!meetings.length) {
    close();
    return;
  }
  const items = meetings.map((id) => {
    const m = x.state.meetings.find((m) => m.id === id);
    const parts = inRoom().filter((item) => item.payload.meeting === id);
    const allowed =
      m?.state === 'recording' &&
      m.recorder === member().id &&
      parts.every((s) => s.payload.epoch === m.epoch);
    return `<div class="box"><h3>${m ? when(m.started) : '会议已结束'} · ${parts.length} 段</h3><p class="hint">${allowed ? '同步只补回本次录音缺少的片段。' : '群里的录制状态已改变，可先下载本机片段。'}</p><div class="row wrap">${allowed ? btn('继续同步', 'syncSaved', id, 'RotateCcw', 'btn primary') : ''}${btn('下载录音', 'downloadSaved', id, 'Download')}${btn('移除本机片段', 'discardSaved', id, 'Trash2', 'text')}</div></div>`;
  });
  modal('恢复未同步录音', items.join(''));
}
function savedFor(mid) {
  return inRoom().filter((s) => s.payload.meeting === mid);
}
async function forgetSaved(items) {
  const commands = items.map((item) => item.request);
  await clearRecordings(commands);
  recovered = recovered.filter((s) => !commands.includes(s.request));
  paint();
}
async function pauseAfterSync(link) {
  await refresh(true);
  const m = x.state.meetings.find((item) => item.id === link.meeting);
  if (m?.state === 'recording' && m.epoch === link.epoch && m.recorder === member().id) {
    await mutate('meetingControl', { meeting: m.id, epoch: m.epoch, action: 'pause' });
  }
}
async function syncSaved(mid, b) {
  await busy(
    b,
    async () => {
      if (capture) throw Error('请先暂停本机正在进行的录音。');
      const fragments = savedFor(mid);
      for (const fragment of fragments) {
        let p = fragment.payload;
        if (!p.engine) {
          const recognized = await call('local.transcribe', { meeting: mid, bytes: p.bytes });
          p = {
            ...p,
            raw: recognized.body,
            body: fix(recognized.body, glossary(fragment.room)),
            speaker: recognized.speaker,
            engine: 'local',
          };
          fragment.payload = p;
          await saveRecording(
            { room: fragment.room, scope: fragment.scope, joined: fragment.joined },
            p,
            fragment.order,
          );
        }
        await call('segment', p);
        await forgetSaved([fragment]);
      }
      if (fragments.length) await pauseAfterSync(fragments[0].payload);
      recoveryList();
      if (!inRoom().length) await meeting();
      message('已补回录音，可继续录制或生成会议报告。');
    },
    '同步中…',
  );
}
async function forgetPending() {
  const c = capture;
  if (!c) return;
  c.discarded = true;
  await stopInput(c);
  await clearRecordings(c.requests);
  if (c === capture) capture = null;
  paint();
}
function doUpload(c, pcm) {
  const request = random();
  const bytes = act('base64', wave(pcm));
  const raw = { meeting: c.link.meeting, epoch: c.link.epoch, request, bytes };
  const order = ++c.order;
  c.requests.push(request);
  c.pending++;
  // Persist before either recognizer or a slow network can block the next fragment.
  const cache = (payload) =>
    saveRecording(c.storage, payload, order).catch(() => {
      c.note = '本机暂存空间不足，完成同步前请保持窗口开启。';
    });
  const staged = cache(raw);
  const final = (c.cloudLine = c.cloudLine.then(async () => {
    if (!c.cloud || c.discarded) return '';
    try {
      return (await call('local.stream', { ...c.link, action: 'push', idx: c.idx++, commit: true })).body;
    } catch {
      await offline(c);
      return '';
    }
  }));
  c.writeLine = c.writeLine
    .then(async () => {
      await staged;
      if (c.discarded) return;
      let local = { speaker: '现场', body: '' };
      try {
        if (x.state?.speech) local = await call('local.transcribe', { meeting: c.link.meeting, bytes });
      } catch {
        c.note = '本机听写暂不可用，原始音频可回听。';
      }
      const cloudText = await final;
      if (c.discarded) return;
      const audible = pcm.some((v) => Math.abs(v) > 96);
      const text = audible ? cloudText || local.body : '';
      const payload = {
        ...raw,
        body: fix(text, c.words).slice(0, 4000),
        raw: text.slice(0, 4000),
        speaker: local.speaker,
        engine: cloudText ? 'qwen' : 'local',
      };
      await cache(payload);
      c.queue.push(payload);
      c.partial = '';
      const sending = drain(c);
      if (c.importing) await sending;
      if ($('#partial')) $('#partial').textContent = c.note || '';
    })
    .catch(() => {
      c.note = '转写未完成，请查看录音片段。';
    })
    .finally(() => c.pending--);
}
function drain(c) {
  if (c.sending) return c.sending;
  if (!c.queue.length || c.discarded) return;
  c.sending = (async () => {
    try {
      while (c.queue.length && !c.discarded) {
        const part = c.queue[0];
        await call('segment', part);
        c.queue.shift();
        await clearRecordings([part.request]).catch(() => {});
      }
      if (c.retry) c.note = '';
      c.retry = false;
    } catch (e) {
      c.retry = true;
      c.note = '有录音待重传 · 连接恢复后会自动补发。';
      if (e.status === 409 || e.status === 403 || e.status === 404) {
        stopInput(c);
        c.note = '录制权限已变化，未发送的片段可在本机下载。';
      }
    } finally {
      c.sending = null;
    }
    if (!c.discarded) await refresh(true).catch(() => {});
  })();
  return c.sending;
}
async function offline(c, note = '千问暂不可用，已切回本机听写。') {
  if (!c.cloud) return;
  c.cloud = false;
  c.partial = '';
  c.note = note;
  try {
    await call('local.stream', { ...c.link, action: 'stop' });
  } catch {}
}
// Evaluate quiet spans in 20 ms frames. A recording read in half-second blocks can
// otherwise swallow a natural pause and join two speakers or split the next word.
function append(c, pcm) {
  if (!pcm.length || c.discarded) return;
  let start = 0;
  let peak = 0;
  for (let i = 0; i < pcm.length; i += 320) {
    const end = Math.min(i + 320, pcm.length);
    let energy = 0;
    for (let n = i; n < end; n++) energy += pcm[n] * pcm[n];
    const volume = Math.sqrt(energy / (end - i));
    peak = Math.max(peak, volume);
    c.silence = volume < 260 ? c.silence + end - i : 0;
    const length = c.count + end - start;
    const naturalPause = length >= 2.4 * 16000 && c.silence >= 0.56 * 16000 && c.silence < length;
    if (naturalPause || length >= 10 * 16000) {
      queueFrames(c, pcm.slice(start, end));
      flush(c);
      start = end;
    }
  }
  c.level = Math.min(100, Math.round(peak / 40));
  if (start < pcm.length) queueFrames(c, start ? pcm.slice(start) : pcm);
}
function queueFrames(c, pcm) {
  c.blocks.push(pcm);
  c.count += pcm.length;
  c.total += pcm.length;
  if (!c.cloud) return;
  c.cloudLine = c.cloudLine.then(async () => {
    if (!c.cloud || c.discarded) return;
    try {
      const res = await call('local.stream', {
        ...c.link,
        action: 'push',
        idx: c.idx++,
        bytes: act('base64', pcm.buffer),
      });
      if (!c.cloud) return;
      c.partial = res.body;
      if ($('#partial')) $('#partial').textContent = c.partial || c.note || '正在听…';
    } catch {
      await offline(c);
    }
  });
}
function flush(c) {
  if (c.count > 0) {
    doUpload(c, joinPCM(c.blocks));
    c.blocks = [];
    c.count = 0;
    c.silence = 0;
  }
}
function stopInput(c) {
  if (!c || c.stopped) return c?.stopping;
  c.stopped = true;
  clearInterval(c.beat);
  clearInterval(c.clock);
  c.stopping = (async () => {
    try {
      await c.mic?.stop();
    } catch {
      c.note = '设备已断开，正在保存已收到的片段。';
    }
    flush(c);
    await c.cloudLine;
    if (c.cloud) await call('local.stream', { ...c.link, action: 'stop' }).catch(() => {});
    await c.writeLine;
    await c.sending;
  })();
  return c.stopping;
}
async function finishInput() {
  const c = capture;
  if (!c) return;
  await stopInput(c);
  await drain(c);
  if (c.queue.length || c.sending) {
    await meeting();
    throw Error('录音还有片段等待同步，请重试或下载本机副本。');
  }
  if (capture === c) capture = null;
}
async function inputLost(c) {
  if (c.stopped) return;
  await stopInput(c);
  if (!c.queue.length && !c.discarded) {
    await call('meetingControl', { meeting: c.link.meeting, epoch: c.link.epoch, action: 'pause' });
    if (capture === c) capture = null;
    await refresh(true);
  }
  message('输入设备已断开，请检查设备后继续录音。');
}
async function createInput(mic, link, rid, offset) {
  const c = (capture = {
    order: Date.now(),
    requests: [],
    storage: { scope: x.state.scope, room: rid, joined: room(rid).joined },
    link: { meeting: link.meeting, epoch: link.epoch, stream: random() },
    rid,
    mic,
    cloud: x.state.speechSettings.mode === 'qwen',
    words: glossary(rid),
    count: 0,
    total: 0,
    offset,
    level: 0,
    idx: 0,
    pending: 0,
    blocks: [],
    silence: 0,
    partial: '',
    note: '',
    queue: [],
    writeLine: Promise.resolve(),
    cloudLine: Promise.resolve(),
  });
  if (mic)
    await mic.start(
      (pcm) => append(c, pcm),
      () => guard(() => inputLost(c)),
    );
  if (c.cloud) c.cloudLine = call('local.stream', { ...c.link, action: 'start' }).catch(() => offline(c));
  c.clock = setInterval(() => {
    if (c.rid !== x.room || c.stopped) return;
    const time = $('#liveBarTime');
    const line = $('#liveBarWords');
    if (time) time.textContent = fmt(c.offset + c.total / 16);
    if (line) line.textContent = c.partial || c.note || active()?.parts?.at(-1)?.body || '正在听…';
  }, 350);
  c.beat = setInterval(async () => {
    if (c.stopped) return;
    try {
      await call('meetingControl', { meeting: c.link.meeting, epoch: c.link.epoch, action: 'heartbeat' });
      if (c.retry) await drain(c);
    } catch (e) {
      if ([401, 403, 404, 409].includes(e.status)) {
        guard(() => detached(c));
        message('录音已在群里暂停或被接管。');
      }
    }
  }, 9000);
  return c;
}
async function start(mode, consent, file = null, source = '') {
  const m = active();
  if (file && m && (!source || m.source !== source)) throw Error('已有一场会议在进行，请结束后导入。');
  const offset = m ? liveTime(m) : 0;
  const record = mode === 'record' || !!file || (!m && room().recording === 'auto');
  if (record && !consent) throw Error('请先确认已告知参会人并获得同意。');
  if (capture) throw Error('这台电脑还有一场录音，请先暂停或结束。');
  if (inRoom().length) {
    recoveryList();
    return;
  }
  const target = current();
  let mic = null,
    link = null;
  try {
    const decoded = file ? await decodeRecording(file, offset) : null;
    if (record && !file) mic = await microphone();
    if (target.room !== x.room || target.topic !== x.topic || capture)
      throw Error('当前群或录音状态已有变化，请重新开始。');
    link = m
      ? await call('meetingControl', {
          meeting: m.id,
          epoch: m.epoch,
          action: 'record',
          consent: true,
          source,
          offset,
        })
      : await call('meet', { ...target, record, consent, source });
    if (!record) {
      await refresh(true);
      return meeting();
    }
    let c;
    try {
      // A meeting must be visible on this device before it can start recording.
      await refresh(true);
      const currentMeeting = active();
      if (
        capture ||
        currentMeeting?.id !== link.meeting ||
        currentMeeting.epoch !== link.epoch ||
        currentMeeting.recorder !== member().id ||
        target.topic !== x.topic
      ) {
        throw Error('当前群或录音状态已有变化，请重新开始。');
      }
      c = await createInput(mic, link, target.room, offset);
      c.armed = true;
      c.importing = !!file;
    } catch (e) {
      const pending =
        capture?.link.meeting === link.meeting && capture.link.epoch === link.epoch ? capture : null;
      if (pending) await stopInput(pending);
      else await mic?.stop();
      if (!pending?.queue.length) {
        if (pending && capture === pending) capture = null;
        await call('meetingControl', { ...link, action: 'pause' }).catch(() => {});
      }
      await refresh(true).catch(() => {});
      if (active()?.id === link.meeting) await meeting();
      throw e;
    }
    paint();
    await meeting();
    if (file) {
      for (const pcm of decoded) {
        if (c.stopped) break;
        append(c, pcm);
        if (c.pending >= 2) await c.writeLine;
      }
      if (!c.stopped) {
        if (x.room === c.rid) await control('end');
        else {
          await finishInput();
          await mutate('meetingControl', { meeting: c.link.meeting, epoch: c.link.epoch, action: 'end' });
        }
      }
    }
  } catch (e) {
    if (!link) await mic?.stop();
    if (e.name === 'NotAllowedError' || e.name === 'NotFoundError')
      throw Error('未取得麦克风权限，请在系统设置中允许后重试。');
    throw e;
  }
}
async function control(action) {
  const m = active();
  if (!m) throw Error('会议已经结束。');
  if (capture?.link.meeting === m.id) await finishInput();
  const result = await mutate('meetingControl', { meeting: m.id, epoch: m.epoch, action });
  if (action === 'end') {
    close();
    await act('locate', result.post);
    act('panel', 'assets');
  } else await meeting();
}
async function detached(c) {
  await stopInput(c);
  if (c === capture && !c.queue.length) {
    capture = null;
    paint();
  }
}
function stateTitle(m) {
  if (m.source || (capture?.link.meeting === m.id && capture.importing))
    return m.state === 'paused' ? '转写已暂停' : '正在转写文件';
  return modes[m.state];
}
function liveBar() {
  const m = active();
  const c = capture;
  if (c && c.armed && !c.stopped) {
    const other = x.state.meetings.find((v) => v.id === c.link.meeting);
    if (!other || other.epoch !== c.link.epoch || other.state !== 'recording') guard(() => detached(c));
  }
  if (!m && !c) return recoveryBar();
  if (c && c.rid !== x.room)
    return `<button class="bar full row" data-action="recordingRoom"><i></i>${esc(room(c.rid)?.name)} · ${c.stopped ? '录音已暂停' : '本机正在录音'}</button>`;
  const last = m?.parts?.at(-1)?.body;
  return (
    recoveryBar() +
    `<button class="bar full row" data-action="meeting"><i></i><b>${m ? stateTitle(m) : '本机片段待处理'} · <span id="liveBarTime">${fmt(m ? liveTime(m) : 0)}</span></b><span class="flex ell" id="liveBarWords">${esc(c?.note || last || person(m?.recorder || m?.host).name)}</span>${icon('ChevronRight')}</button>`
  );
}
function permissions(file = '') {
  const mode =
    x.state.speechSettings.mode === 'qwen'
      ? (file ? '文件中的音频' : '录音') + '将发送至阿里云百炼，按用量计费。连接中断时切回本机。'
      : '音频在本机转写。';
  const retention =
    `本群可见录音、转写与纪要，结束后保留 ${room().keep} 天。` + (file ? '群文件中的原件单独保留。' : '');
  const report = x.state.ai.provider === 'offline' ? '会后整理为发言摘录。' : '纪要使用本人配置的模型。';
  return `<div class="box"><b>${esc(voiceMode())}</b><p class="hint">${mode}${retention}${report}</p>${check('consent', '我已告知参会人并获得录音同意')}${btn('转写设置', 'speechSettings', file || 'meeting', 'Settings2', 'text mini')}</div>`;
}
const canManage = (m) => [m.recorder, m.host, room(m.room)?.owner].includes(member().id);
function actionsFor(m) {
  const local = capture?.link.meeting === m.id;
  const stale = Date.now() - m.heartbeat > 45000;
  const waiting = m.state !== 'recording';
  const mayRecord = !m.source && !local && (waiting || canManage(m) || stale);
  const importing = m.source || (local && capture.importing);
  const resume = m.source && !local && (waiting || canManage(m) || stale);
  const prompt = waiting ? (m.state === 'paused' ? '继续录音' : '开始录音') : '接管录音';
  return `<div class="spread wrap"><b id="meetingClock">${stateTitle(m)} · ${fmt(liveTime(m))}</b><small>${m.recorder ? esc(person(m.recorder).name) + (importing ? ' 导入' : ' 录制') : '等待录制'} · 本群可见</small></div>
  ${mayRecord ? permissions() : ''}
  <div class="row wrap spaced">${mayRecord ? btn(prompt, 'recordNow', '', 'AudioLines', 'btn primary') : ''}${resume ? btn('从 ' + fmt(liveTime(m)) + ' 继续转写', 'resumeImport', m.source, 'AudioLines', 'btn primary') : ''}${!waiting && (!importing || (m.source && local)) ? btn(importing ? '暂停转写' : '暂停录音', 'pauseMeeting', '', 'Clock3') : ''}${canManage(m) || Date.now() - m.heartbeat > 120000 ? btn(importing ? '结束并保留已转写部分' : '结束并生成报告', 'finishMeeting', '', 'CheckCheck', 'btn primary') : ''}${m.source && [m.host, room().owner].includes(member().id) ? btn('取消转写', 'cancelImport', m.id, 'X', 'text') : ''}${btn('补一条发言', 'addSpeech', m.id, 'Pencil', 'text')}</div>
  ${local && !capture.stopped ? `<div class="listening"><div class="row"><span class="soundLevel"><i></i></span><b id="listeningMode">${esc(voiceMode())}</b></div><div id="partial">${esc(capture.note || capture.partial || '正在听…')}</div></div>` : ''}`;
}
function segmentList(parts) {
  const access = canManage(viewer.meeting);
  return (
    parts
      .map(
        (p) =>
          `<div class="segment" data-segment="${esc(p.id)}"><div class="spread"><div class="row">${p.duration ? btn(fmt(p.offset), 'playSegment', p.id, 'Headphones', 'cite') : tag(fmt(p.offset))}<b>${esc(p.speaker)}</b><small>${p.engine === 'qwen' ? '千问实时' : p.engine === 'local' ? '本机听写' : p.engine === 'manual' ? '手动补充' : ''}</small></div>${access || p.author === member().id ? ico('Pencil', '更正发言', 'editSegment', p.id) : ''}</div><p>${esc(p.body || '未识别出文字')}</p>${p.raw && p.body !== p.raw ? `<small>原转写 · ${esc(p.raw)}</small>` : ''}</div>`,
      )
      .join('') || '<p class="hint">转写会显示在这里，可点时间回听。</p>'
  );
}
function pendingFiles() {
  return capture?.stopped && capture.rid === x.room
    ? `<div class="row wrap spaced">${btn('同步未发片段', 'retrySound', '', 'RotateCcw')}${btn('下载待发录音', 'pendingAudio', '', 'Download')}${btn('清除本机待发片段', 'dropSound', '', 'Trash2', 'text')}</div>`
    : '';
}
function rolling(m) {
  if (!m.live) return '';
  const { content } = recordingTimes(esc(m.live.body), liveTime(m), (label, seconds) => {
    const part = segmentAt(m.parts, seconds);
    return part?.duration ? btn(label, 'playSegment', part.id, 'Headphones', 'cite') : label;
  });
  return `<div class="summaryText"><div class="spread"><b class="row">${icon('Sparkles')} 会中简报</b><small>${stamp(m.live.updated)}</small></div>${content}</div>`;
}
function recordClock(m, form) {
  if (capture?.link.meeting !== m.id || capture.stopped) return;
  $('#meetingClock', form).textContent =
    stateTitle(m) + ' · ' + fmt(capture.offset + Math.round(capture.total / 16));
  const meter = $('.soundLevel i', form);
  if (meter) meter.style.width = capture.level + '%';
  const partial = $('#partial', form);
  if (partial) partial.textContent = [capture.note, capture.partial].filter(Boolean).join(' · ') || '正在听…';
  const status = $('#listeningMode', form);
  if (status) status.textContent = capture.cloud ? '千问实时 · 云端' : 'SenseVoice · 本机';
}
function reportView(p) {
  const play = (label, seconds) =>
    btn(label, 'listenAt', `${p.meta.meeting}.${seconds}`, 'Headphones', 'cite');
  const { content, first } = recordingTimes(esc(p.body), p.meta.duration, play);
  const start = first === null && p.meta.duration ? play('从头回听', 0) + '\n' : '';
  return `<div class="pre minutesText">${start}${content.replace(/^(?:#{1,4}\s*|\*\*)([^\n*]+)(?:\*\*)?$/gm, '<b>$1</b>')}</div>`;
}
function segmentAt(parts, seconds) {
  return (
    parts.find((p) => p.duration && Math.floor(p.offset / 1000) === seconds) ||
    parts.find((p) => p.offset < seconds * 1000 && p.offset + p.duration > seconds * 1000) ||
    parts.find((p) => Math.floor(p.offset / 1000) === seconds)
  );
}
async function listenAt(key) {
  const [mid, time] = key.split('.');
  await transcript(mid);
  const part = segmentAt(viewer.parts, Number(time));
  if (!part) throw Error('没有找到这个时间点，请在转写中查看。');
  const row = $(`[data-segment="${CSS.escape(part.id)}"]`);
  row?.scrollIntoView({ block: 'center' });
  row?.classList.add('highlight');
  if (part.duration) await playSegment(part.id);
}
async function meeting() {
  const m = active();
  const auto = room().recording === 'auto';
  const past = x.state.meetings.filter((g) => g.room === x.room && g.ended);
  if (!m) {
    const f = modal(
      '群会议与录音',
      `<p class="hint">${esc(room().name)} · ${auto ? '会议开始时自动录制' : '手动开启录音'} · 全群共用一份录音</p>${pendingFiles()}${permissions()}<div class="row wrap spaced">${btn(auto ? '开始会议并录音' : '开始录音', 'recordNow', '', 'AudioLines', 'btn primary')}${auto ? '' : btn('只开会议', 'startMeeting', '', 'MessageSquareText')}${btn('导入已有录音', 'importSound', '', 'FileUp')}<input hidden type="file" accept="audio/*,video/mp4,video/webm" id="soundFile"></div>${
        past.length
          ? heading('近期会议') +
            past
              .slice(0, 20)
              .map((g) =>
                act(
                  'listButton',
                  when(g.started) + ' · ' + person(g.host).name,
                  '保留至 ' + today(g.expires),
                  'transcript',
                  g.id,
                  'AudioLines',
                ),
              )
              .join('')
          : ''
      }`,
    );
    $('#soundFile', f).onchange = (e) => {
      const file = e.target.files[0];
      if (file) guard(() => start('record', !!f.elements.consent?.checked, file));
    };
    return;
  }
  viewer = { meeting: m, parts: m.parts };
  const form = modal(
    '群会议 · ' + room().name,
    actionsFor(m) +
      pendingFiles() +
      `<div id="rolling">${rolling(m)}</div><div id="audioPlayer"></div><div id="segments">${segmentList(m.parts)}</div>`,
    '',
    null,
    {
      wide: true,
      cleanup: () => {
        clearInterval(timer);
        release();
      },
    },
  );
  const first = $('#segments', form);
  first.scrollTop = first.scrollHeight;
  let previous = m.parts;
  let latest = m.live?.updated;
  let stopped = capture?.stopped;
  const timer = setInterval(() => {
    const updated = active();
    if (!form.isConnected) return;
    if (!updated || updated.epoch !== m.epoch || capture?.stopped !== stopped) {
      guard(meeting);
      return;
    }
    recordClock(updated, form);
    if (previous !== updated.parts) {
      previous = updated.parts;
      viewer = { meeting: updated, parts: updated.parts };
      const stay = first.scrollHeight - first.scrollTop - first.clientHeight < 80;
      restoreOrder(first, updated.parts);
      if (stay && !editing?.element.isConnected) first.scrollTop = first.scrollHeight;
      if (!capture || capture.stopped)
        $('#meetingClock', form).textContent = stateTitle(updated) + ' · ' + fmt(liveTime(updated));
    }
    if (updated.live?.updated !== latest) {
      latest = updated.live?.updated;
      $('#rolling', form).innerHTML = rolling(updated);
    }
  }, 400);
}
function release() {
  if (sound) {
    for (const audio of $$('#modal audio')) if (audio.src === sound) audio.pause();
    URL.revokeObjectURL(sound);
    sound = null;
  }
}
function listeningTimes(parts) {
  const total = parts.reduce((sum, p) => sum + p.duration, 0);
  const cloud = parts.reduce((sum, p) => sum + (p.engine === 'qwen' ? p.duration : 0), 0);
  if (!total) return '文字记录';
  const times = [`录音 ${fmt(total)}`];
  if (cloud) times.push(`千问识别 ${fmt(cloud)}`);
  if (cloud < total) times.push(`本机片段 ${fmt(total - cloud)}`);
  return times.join(' · ');
}
async function transcript(id) {
  const v = await call('transcript', { meeting: id });
  viewer = v;
  const m = v.meeting;
  const download = btn('导出文字', 'exportTranscript', id, 'FileText', 'text mini');
  const raw = v.parts.some((p) => p.duration) ? btn('下载录音', 'allAudio', id, 'Download', 'text mini') : '';
  const remove = [m.host, room(m.room)?.owner].includes(member().id)
    ? btn('删除', 'deleteMeeting', id, 'Trash2', 'text mini')
    : '';
  const create =
    canManage(m) && x.state.ai.provider !== 'offline' ? btn('重新生成纪要', 'minutes', id, 'Sparkles') : '';
  const form = modal(
    '会议记录 · ' + when(m.started),
    `<div class="spread wrap"><p class="hint">群成员可见 · ${today(m.expires)} 到期</p><div class="row wrap">${download}${raw}${remove}</div></div>
    <div class="row wrap transcriptTools"><small class="flex">${listeningTimes(v.parts)}</small>${v.parts.length > 6 ? input('within', '查找发言或姓名', '', 'type="search" aria-label="查找发言"') : ''}</div>
    <div id="audioPlayer"></div><div id="segments">${segmentList(v.parts)}</div>
    <div class="row wrap spaced">${btn('查看报告', 'asset', m.report, 'BookOpen')}${create}</div>`,
    '',
    null,
    {
      wide: true,
      posts: m.report ? [m.report] : [],
      cleanup() {
        release();
        if (viewer === v) viewer = null;
        editing = null;
      },
    },
  );
  if (form.elements.within) form.elements.within.oninput = filterSegments;
}
function filterSegments() {
  const query = $('#f-within')?.value.trim().toLowerCase();
  for (const row of $$('#segments [data-segment]'))
    row.hidden =
      !!query && !row.classList.contains('editing') && !row.textContent.toLowerCase().includes(query);
}
async function recordedWords(value) {
  const [mid, id] = value.split('.');
  const m = x.state.meetings.find((item) => item.id === mid);
  if (!m) throw Error('该会议已删除或到期。');
  if (m.room !== x.room || m.topic !== x.topic) go(m);
  await transcript(mid);
  const row = segmentNode(id);
  if (!row) throw Error('原始发言已更新，请重新搜索。');
  row.scrollIntoView({ block: 'center' });
  row.classList.add('highlight');
  if (viewer.parts.find((p) => p.id === id)?.duration) await playSegment(id);
}
async function exportTranscript(id) {
  const { meeting: m, parts } = await call('transcript', { meeting: id });
  const report = await call('get', { post: m.report });
  const title = report.meta.title || '会议记录';
  const lines = parts.filter((p) => p.body).map((p) => `[${fmt(p.offset)}] ${p.speaker}　${p.body}`);
  const text = [
    `# ${title}`,
    new Date(m.started).toLocaleString() + ' · ' + listeningTimes(parts),
    report.body,
    '## 发言记录',
    ...lines,
  ].join('\n\n');
  act(
    'saveBlob',
    new Blob([text], { type: 'text/markdown;charset=utf-8' }),
    'Crewloom-' + today(m.started) + '-' + id.slice(0, 6) + '.md',
  );
}
async function playSegment(id, autoplay = true) {
  const m = viewer.meeting;
  const part = segmentNode(id);
  const el = (part && $('#snippetAudio', part)) || $('#audioPlayer');
  if (!el) return;
  const res = await call('audio', { meeting: m.id, segment: id });
  if (!el.isConnected) return;
  release();
  sound = URL.createObjectURL(new Blob([act('bytes', res.bytes)], { type: 'audio/wav' }));
  el.innerHTML = `<audio controls preload="metadata" src="${sound}"></audio>`;
  if (autoplay)
    await $('audio', el)
      .play()
      .catch(() => {});
}
async function allAudio() {
  const blocks = [];
  const v = viewer;
  for (const p of v.parts.filter((p) => p.duration)) {
    const res = await call('audio', { meeting: v.meeting.id, segment: p.id });
    blocks.push(new Int16Array(act('bytes', res.bytes).buffer.slice(44)));
  }
  if (!blocks.length) throw Error('本场只有文字记录。');
  act(
    'saveBlob',
    new Blob([wave(joinPCM(blocks))], { type: 'audio/wav' }),
    'Crewloom-' + today(v.meeting.started) + '.wav',
  );
}
function liveSummary() {
  const m = active();
  if (!m || m.topic !== x.topic || !m.live) return '';
  return `<button class="meetingBrief full" data-action="meeting"><span class="spread"><b class="row">${icon('AudioLines', 15)} ${m.source ? '录音摘要' : '会中简报'}</b><small>${stamp(m.live.updated)} ${icon('ChevronRight', 13)}</small></span><span class="briefText">${esc(m.live.body)}</span></button>`;
}
async function fileMeeting(id, resume = false) {
  const p = await call('get', { post: id });
  if (p.removed || !p.meta.file) throw Error('原录音已经撤回。');
  if (x.room !== p.room || x.topic !== p.topic) go(p);
  const existing = x.state.meetings.find((m) => m.source === p.id);
  if (existing?.report) return act('asset', existing.report);
  if (existing && !resume) return meeting();
  if (resume && !existing) throw Error('转写任务已变化，请重新打开文件。');
  if (active() && !existing) throw Error('请在本群当前会议结束后转写。');
  const position = existing ? liveTime(existing) : 0;
  modal(
    resume ? '从 ' + fmt(position) + ' 继续转写' : '从群文件生成纪要',
    `<div class="row sourceName">${icon('Headphones')}<strong class="ell">${esc(p.meta.name)}</strong><small>${fileSize(p.meta.size)}</small></div>${permissions(id)}<p class="hint">纪要会发回「${esc(room().name)}」并关联文件的这一版。撤回原件时，同时移除由它生成的会议记录。</p>`,
    resume ? '继续转写' : '开始转写',
    async (data) => {
      if (!data.consent) throw Error('请先确认录音授权。');
      if (capture || active()?.id !== existing?.id) throw Error('已有一场会议在进行。');
      const file = await act('blobFor', p);
      if (x.room !== p.room || x.topic !== p.topic) throw Error('项目群已切换，请从原件重新打开。');
      if (resume && (!active() || active().epoch !== existing.epoch || liveTime(active()) !== position))
        throw Error('转写进度已更新，请重新打开。');
      await start('record', true, file, p.id);
    },
    { wait: '读取录音…', posts: [id], back: () => act('asset', id) },
  );
}
function minuteDecision(id) {
  const p = findPost(id);
  const lines = recordingTimes(p.body, p.meta.duration)
    .content.split('\n')
    .map((s) =>
      s
        .replace(/^(?:#+|[-*•·])\s*/, '')
        .replace(/\*\*/g, '')
        .trim(),
    )
    .filter((s) => s && s.length > 2);
  const marked = lines.filter((line) => /\[\d+:[0-5]\d\]/.test(line));
  const list = marked.length ? marked : lines;
  modal(
    '选择要记入共识的内容',
    `<p class="hint">只有你选中并确认发布的内容才会进入共识。</p>` +
      list.map((line, n) => check('selection', line, false, '' + n)).join(''),
    '下一步',
    (_d, f) => {
      const selected = chosen(f, 'selection')
        .map((i) => list[Number(i)])
        .join('\n');
      if (!selected) throw Error('请选择一条发言或结论。');
      if (selected.length > 8000) throw Error('请分几次记录。');
      act('decideSelection', id, selected);
    },
    { wide: true, posts: [id], back: () => act('asset', id) },
  );
}
const replayConsent = new Set();
let editing = null;
function segmentNode(id) {
  return $(`[data-segment="${CSS.escape(id)}"]`);
}
function restoreOrder(container, parts) {
  const editor = editing?.element;
  const previousScroll = container.scrollTop;
  const keep = editor?.isConnected && editing.meeting === viewer.meeting.id;
  container.innerHTML = segmentList(parts);
  if (keep) segmentNode(editing.part.id)?.replaceWith(editor);
  filterSegments();
  container.scrollTop = previousScroll;
}
async function rehear(engine, b) {
  const { element, part, meeting } = editing;
  const original = $('[name=body]', element).value;
  const consent = replayConsent.has(meeting) || !!$('[name=rehearConsent]', element)?.checked;
  if (engine === 'qwen' && !consent) throw Error('请先同意将这段录音交给百炼。');
  await busy(
    b,
    async () => {
      const preview = await call('local.rehear', {
        engine,
        meeting,
        segment: part.id,
        changed: part.changed,
        consent,
      });
      if (!element.isConnected) return;
      if (engine === 'qwen') {
        replayConsent.add(meeting);
        const permission = $('[name=rehearConsent]', element)?.closest('.check');
        if (permission) permission.remove();
      }
      const result = fix(preview.body, glossary(viewer.meeting.room));
      const slot = $('#reheard', element);
      slot.innerHTML = `<div class="summaryText"><b>${engine === 'qwen' ? '千问' : '本机'}重转写结果 · 仅你可见</b><p>${esc(result)}</p><button type="button" class="text mini" id="useReheard">采用这段文字</button></div>`;
      $('#useReheard', element).onclick = () => {
        const text = $('[name=body]', element);
        text.value = result;
        text.focus();
        slot.replaceChildren();
      };
      if ($('[name=body]', element).value !== original) message('已保留你在等待时输入的内容。');
    },
    '转写中…',
  );
}
function rehearTools(m, p) {
  if (!p.duration) return '';
  const qwen = x.state.speechSettings.configured;
  const cloud = qwen ? btn('千问重转写 · 计费', 'rehear', 'qwen', 'Sparkles', 'text mini') : '';
  const consent =
    qwen && !replayConsent.has(m.id)
      ? check('rehearConsent', '允许本场选中的片段交给百炼重转写，按用量计费')
      : '';
  return `<div class="row wrap replayTools">${btn('本机重转写', 'rehear', 'local', 'AudioLines', 'text mini')}${cloud}</div>${consent}<div id="reheard"></div>`;
}
function cancelEdit() {
  if (!editing) return;
  const { part, element } = editing;
  editing = null;
  if (!element.isConnected) return;
  if ($('#snippetAudio audio', element)) release();
  const latest = viewer.parts.find((p) => p.id === part.id);
  if (latest) element.outerHTML = segmentList([latest]);
  else element.remove();
}
function editSegment(id) {
  cancelEdit();
  const m = viewer.meeting;
  if (!id) {
    modal(
      '补充发言',
      field('speaker', '发言人', input('speaker', '', member().name, 'required maxlength="50"')) +
        field('body', '发言内容', area('body', '', '', 'required maxlength="4000" rows="5"')),
      '保存',
      async (d) => {
        await mutate('segment', { ...d, meeting: m.id, epoch: m.epoch });
        await meeting();
      },
      { back: meeting, focus: '#f-body' },
    );
    return;
  }
  const p = viewer.parts.find((p) => p.id === id);
  const row = segmentNode(id);
  if (!p || !row) return;
  const same = viewer.parts.filter(
    (o) => o.id !== id && o.author === p.author && o.speaker === p.speaker && o.duration && p.duration,
  );
  const people = new Set([
    ...room(m.room).members.map((id) => person(id).name),
    ...viewer.parts.map((p) => p.speaker),
  ]);
  const more = same.length
    ? `<div id="otherLines" hidden>${check('together', `同时更名这位录制者标为「${p.speaker}」的另外 ${same.length} 段`)}</div>`
    : '';
  editing = { part: p, meeting: m.id, same, element: row };
  row.classList.add('editing');
  row.innerHTML = `<div class="row speakerEdit"><b>${fmt(p.offset)}</b>${input('speaker', '发言人', p.speaker, 'list="voices" aria-label="发言人" maxlength="50" required')}<datalist id="voices">${options([...people])}</datalist>${p.duration ? '<div id="snippetAudio" class="flex"></div>' : ''}</div>
    ${more}${area('body', '这句话的内容', p.body, 'aria-label="发言内容" maxlength="4000" required rows="3"')}
    ${p.raw && p.body !== p.raw ? `<small>原转写 · ${esc(p.raw)}</small>` : ''}
    <div class="spread wrap"><div class="flex">${rehearTools(m, p)}</div><div class="row">${btn('取消', 'cancelEdit', '', '', 'text mini')}${btn('保存更正', 'saveEdit', p.id, 'Check', 'btn primary compact')}</div></div>`;
  if (same.length)
    $('[name=speaker]', row).oninput = (e) => {
      $('#otherLines', row).hidden = e.target.value.trim() === p.speaker;
    };
  $('[name=body]', row).focus({ preventScroll: true });
  row.scrollIntoView({ block: 'nearest' });
  if (p.duration) guard(() => playSegment(id, false));
}
async function saveEdit(id, b) {
  const { part, meeting: mid, element, same } = editing;
  if (part.id !== id) return;
  const value = $('[name=body]', element).value.trim();
  const speaker = $('[name=speaker]', element).value.trim();
  if (!speaker || !value) throw Error('请填写发言人和内容。');
  const all = speaker !== part.speaker && $('[name=together]', element)?.checked;
  const also = all ? same.map((p) => ({ id: p.id, changed: p.changed })) : [];
  await busy(b, async () => {
    await mutate('editSegment', {
      meeting: mid,
      segment: id,
      changed: part.changed,
      body: value,
      speaker,
      also,
    });
    if (!element.isConnected || viewer.meeting.id !== mid) return;
    editing = null;
    const latest = await call('transcript', { meeting: mid });
    if (!element.isConnected) return;
    viewer = latest;
    restoreOrder($('#segments'), latest.parts);
    segmentNode(id)?.scrollIntoView({ block: 'nearest' });
    message(latest.meeting.ended ? '发言已更正，可重新生成纪要。' : '发言已更正。');
  });
}
function speechSettings(source = '') {
  const cfg = x.state.speechSettings;
  const back =
    source === 'meeting' ? meeting : source ? () => fileMeeting(source, active()?.source === source) : null;
  const form = modal(
    '录音与转写',
    field(
      'mode',
      '听写引擎',
      select(
        'mode',
        [
          ['local', '本机 · SenseVoiceSmall'],
          ['qwen', '百炼 · 千问实时语音识别'],
        ],
        cfg.mode,
      ),
    ) +
      `<div id="cloudSettings"><p class="hint">使用 qwen3-asr-flash-realtime，音频将实时发送至百炼并按模型用量计费。${cfg.bound ? '此 Mac 已关联本机项目的百炼配置。' : ''}</p><details ${cfg.configured ? '' : 'open'}><summary>${cfg.configured ? '配置其他百炼工作空间' : '配置百炼'}</summary>${field('host', '工作空间域名', input('host', '空间 ID.cn-beijing.maas.aliyuncs.com', cfg.host || 'dashscope.aliyuncs.com'))}${field('secret', '百炼 API Key', input('secret', cfg.configured ? '留空沿用已有配置' : '保存在系统钥匙串', '', 'type="password" autocomplete="new-password"'))}${cfg.configured ? check('erase', '解除百炼绑定并使用本机听写') : ''}</details></div>` +
      field(
        'words',
        '当前群的本机纠词表',
        area('words', '误识别 => 正确写法', glossary(x.room), 'rows="4"'),
        '每行一组，下一次录音生效。原始转写仍可回看。',
      ) +
      `<small>${x.state.speech ? '本机听写可用 · 音频在设备上区分发言人' : '本机模型未载入，可通过桌面应用使用'}</small>`,
    '保存设置',
    async (d) => {
      const saved = await call('local.speech', { ...d, mode: d.erase ? 'local' : d.mode, erase: !!d.erase });
      if (capture?.cloud && (saved.mode === 'local' || d.secret)) {
        await offline(capture, '转写设置已变更，本场接下来使用本机听写。');
      }
      remember('words.' + x.room, d.words);
      await refresh(true);
      if (form.isConnected && back) await back();
    },
    { back },
  );
  const toggle = () => ($('#cloudSettings').hidden = form.elements.mode.value !== 'qwen');
  form.elements.mode.onchange = toggle;
  toggle();
}
acts({
  recordedWords,
  exportTranscript,
  speechSettings,
  liveSummary,
  fileMeeting: (id) => fileMeeting(id),
  resumeImport: (id) => fileMeeting(id, true),
  minuteDecision,
  rehear,
  reportView,
  listenAt,
  meeting,
  activeMeeting: active,
  cancelEdit,
  saveEdit,
  recording: () => !!capture,
  liveBar,
  transcript,
  allAudio,
  playSegment,
  editSegment,
  addSpeech: () => editSegment(''),
  recordNow: (_, b) => busy(b, () => start('record', !!$('[name=consent]')?.checked), '准备中…'),
  startMeeting: () => start('meeting', false),
  pauseMeeting: (_, b) => busy(b, () => control('pause')),
  finishMeeting: (_, b) => busy(b, () => control('end'), '保存中…'),
  importSound: () => {
    if (!$('[name=consent]')?.checked) throw Error('请确认已获得录音同意。');
    $('#soundFile').click();
  },
  minutes: (id, b) =>
    busy(
      b,
      async () => {
        await call('local.minutes', { meeting: id });
        await refresh(true);
        const report = x.state.meetings.find((m) => m.id === id)?.report;
        if (report) await act('asset', report);
      },
      '生成中…',
    ),
  cancelImport: (id) =>
    ask(
      '取消转写',
      '清除这次导入的片段，群里的原文件仍可使用。',
      '取消转写',
      async () => {
        const c = capture;
        if (c?.link.meeting === id) await forgetPending();
        await mutate('deleteMeeting', { meeting: id });
      },
      { danger: true },
    ),
  deleteMeeting: (id) =>
    ask(
      '删除会议记录',
      '同时清除群内录音、转写和报告。' +
        (x.state.meetings.find((m) => m.id === id)?.source ? '群文件中的原件单独保留。' : ''),
      '删除',
      () => mutate('deleteMeeting', { meeting: id }),
      { danger: true },
    ),
  recordingRoom: async () => {
    go({ room: capture.rid });
    await meeting();
  },
  clearMedia: () => {
    release();
    viewer = null;
    editing = null;
    replayConsent.clear();
    if (capture && (!x.state || room(capture.rid)?.joined !== capture.storage.joined)) {
      const old = capture;
      old.discarded = true;
      capture = null;
      stopInput(old)
        .then(() => clearRecordings(old.requests))
        .catch(() => {});
    }
    recovered = recovered.filter((r) => r.scope === x.state?.scope && room(r.room)?.joined === r.joined);
  },
  restoreRecordings,
  recoverSound: recoveryList,
  syncSaved,
  downloadSaved: (id) => downloadRecording(savedFor(id).map((s) => s.payload)),
  discardSaved: (id) =>
    ask(
      '移除本机录音',
      '将清除这场会议留在本机的未同步片段。',
      '移除',
      async () => {
        const items = savedFor(id);
        await forgetSaved(items);
        if (items.length) await pauseAfterSync(items[0].payload);
        recoveryList();
      },
      { danger: true },
    ),
  retrySound: async () => {
    const c = capture;
    if (!c?.stopped) return;
    await finishInput();
    await pauseAfterSync(c.link);
    await meeting();
  },
  pendingAudio: async () => {
    const c = capture;
    if (!c) return;
    await c.stopping;
    downloadRecording(c.queue);
  },
  dropSound: () =>
    ask(
      '清除待发录音',
      '未同步片段将只保留已下载的副本。',
      '清除',
      async () => {
        const c = capture;
        if (!c?.stopped) return;
        await forgetPending();
        await pauseAfterSync(c.link);
      },
      { danger: true },
    ),
});
window.addEventListener('beforeunload', (e) => {
  if (capture) {
    e.preventDefault();
    e.returnValue = '';
  }
});

Object.defineProperty(window, 'crewloomRecording', { get: () => !!capture });
