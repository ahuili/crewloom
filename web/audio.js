import { act, fmt } from './core.js';

// Models sometimes put several times or the speaker inside a single citation.
// Limit recognition to brackets so times of day in ordinary speech stay intact.
export function recordingTimes(text, duration, render = (label) => '[' + label + ']') {
  let first = null;
  const groups = /\[[^\[\]\n]{1,160}\]|【[^【】\n]{1,160}】/g;
  const time = /(?<![\d:：])(?:(\d{1,3})[:：])?(\d{1,4})[:：]([0-5]\d)(?![\d:：])/g;
  const content = text.replace(groups, (source) => {
    let found = false;
    const label = source.slice(1, -1).replace(time, (raw, hours, minutes, seconds) => {
      const offset = (Number(hours || 0) * 60 + Number(minutes)) * 60 + Number(seconds);
      if (offset * 1000 >= duration || (hours && Number(minutes) >= 60)) return raw;
      found = true;
      first ??= offset;
      return render(fmt(offset * 1000), offset);
    });
    return found ? label : source;
  });
  return { content, first };
}

export function wave(pcm) {
  const raw = new ArrayBuffer(pcm.length * 2 + 44);
  const view = new DataView(raw);
  function tag(at, value) {
    for (let i = 0; i < value.length; i++) view.setUint8(at + i, value.charCodeAt(i));
  }
  tag(0, 'RIFF');
  view.setUint32(4, raw.byteLength - 8, true);
  tag(8, 'WAVEfmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, 16000, true);
  view.setUint32(28, 32000, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  tag(36, 'data');
  view.setUint32(40, pcm.byteLength, true);
  new Int16Array(raw, 44).set(pcm);
  return raw;
}

export function joinPCM(blocks) {
  const n = blocks.reduce((n, block) => n + block.length, 0);
  const buf = new Int16Array(n);
  let pos = 0;
  for (const block of blocks) {
    buf.set(block, pos);
    pos += block.length;
  }
  return buf;
}

function samples(buffer, start = 0, end = buffer.length) {
  // AudioContext converts the input rate. Mix stereo recordings instead of losing one participant.
  const channels = Array.from({ length: buffer.numberOfChannels }, (_, i) => buffer.getChannelData(i));
  const result = new Int16Array(Math.round(((end - start) * 16000) / buffer.sampleRate));
  for (let i = 0; i < result.length; i++) {
    const index = Math.min(end - 1, start + Math.floor((i * buffer.sampleRate) / 16000));
    let sample = 0;
    for (const channel of channels) sample += channel[index];
    result[i] = Math.round(Math.max(-1, Math.min(1, sample / channels.length)) * 32767);
  }
  return result;
}

export async function decodeRecording(file, offsetMs = 0) {
  const audio = new AudioContext({ sampleRate: 16000 });
  try {
    const buffer = await audio.decodeAudioData(await file.arrayBuffer());
    const block = Math.round(buffer.sampleRate / 2);
    const start = Math.round((buffer.sampleRate * offsetMs) / 1000);
    return (function* () {
      for (let i = start; i < buffer.length; i += block) {
        yield samples(buffer, i, Math.min(i + block, buffer.length));
      }
    })();
  } catch {
    throw Error('无法读取这段录音。请检查文件内容，或换用 WAV、M4A、MP3 文件。');
  } finally {
    await audio.close();
  }
}

export async function microphone() {
  const native = window.webkit?.messageHandlers?.groupAudio;
  const denied = '未取得麦克风权限，请在系统设置的「隐私与安全性 → 麦克风」中允许 Crewloom。';
  if (native) {
    if (!(await native.postMessage('authorize'))) throw Error(denied);
    let listening = false;
    return {
      async start(onSamples, onLoss) {
        window.crewloomSamples = (encoded) => {
          if (encoded) onSamples(new Int16Array(act('bytes', encoded).buffer));
        };
        window.crewloomInputLost = onLoss;
        try {
          await native.postMessage('start');
          listening = true;
        } catch {
          delete window.crewloomSamples;
          delete window.crewloomInputLost;
          throw Error('无法打开麦克风，请检查输入设备。');
        }
      },
      async stop() {
        if (!listening) return;
        listening = false;
        delete window.crewloomInputLost;
        try {
          // Flush the partial native buffer too, including recordings shorter than 200 ms.
          window.crewloomSamples?.(await native.postMessage('stop'));
        } finally {
          delete window.crewloomSamples;
        }
      },
    };
  }
  if (!navigator.mediaDevices?.getUserMedia)
    throw Error('此窗口不支持录音，请打开 Crewloom.app 或导入已有录音。');
  const mic = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
  });
  let audio, src, node;
  return {
    async start(onSamples, onLoss) {
      audio = new AudioContext({ sampleRate: 16000 });
      src = audio.createMediaStreamSource(mic);
      node = audio.createScriptProcessor(4096, 1, 1);
      node.onaudioprocess = (e) => onSamples(samples(e.inputBuffer));
      src.connect(node);
      node.connect(audio.destination);
      mic.getAudioTracks()[0].onended = onLoss;
      await audio.resume();
    },
    async stop() {
      if (node) node.onaudioprocess = null;
      src?.disconnect();
      node?.disconnect();
      for (const track of mic.getTracks()) {
        track.onended = null;
        track.stop();
      }
      if (audio && audio.state !== 'closed') await audio.close();
    },
  };
}
