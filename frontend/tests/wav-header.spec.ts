import { describe, expect, it } from 'vitest';

import { audioTimeoutMs } from '../src/api/client';
import { wavDurationSeconds } from '../src/sources/input';

/**
 * 这两条都是"只在真文件上才复现"的 bug，所以测的是 WAV 头本身，不 mock `File`。
 *
 * 1. `wavDurationSeconds` 曾只读前 64 字节。`data` 块的头在后面（`fmt ` 与
 *    `data` 之间夹一条 `LIST`/`ISFT` 是 ffmpeg、Audacity 的常态），窗口在 `LIST`
 *    处就用完了，函数退回 `undefined` —— 于是"能读时长"这件事在真文件上从来没成过。
 * 2. `audioTimeoutMs` 曾比后端的预算窄一半：后端每个车道各拿一份
 *    `BASE_TIMEOUT + 时长 × RTF`，双声道顺序跑两趟；前端只按一份算。
 */

const SAMPLE_RATE = 16000;
const BYTE_RATE = SAMPLE_RATE * 2; // 16 bit 单声道

function u32(value: number): number[] {
  const out = new Uint8Array(4);
  new DataView(out.buffer).setUint32(0, value, true);
  return Array.from(out);
}

function u16(value: number): number[] {
  const out = new Uint8Array(2);
  new DataView(out.buffer).setUint16(0, value, true);
  return Array.from(out);
}

function ascii(text: string): number[] {
  return Array.from(text, c => c.charCodeAt(0));
}

/**
 * 造一段标准的 WAV：`fmt ` 与 `data` 之间夹一条 `LIST`（ISFT）——ffmpeg 导出的
 * 就是这种，也是那条 64 字节窗口读不到时长的那一类。`withList=false` 给裸头。
 */
function wavFile(seconds: number, withList = true): Uint8Array {
  const dataBytes = Math.round(seconds * BYTE_RATE);
  const fmtChunk = [
    ...ascii('fmt '), ...u32(16),
    ...u16(1), ...u16(1), ...u32(SAMPLE_RATE), ...u32(BYTE_RATE),
    ...u16(2), ...u16(16),
  ];
  const listPayload = [...ascii('ISFT'), ...ascii('Lavf58.76.100'), 0];
  const listChunk = withList
    ? [...ascii('LIST'), ...u32(listPayload.length + (listPayload.length % 2)), ...listPayload,
       ...(listPayload.length % 2 === 1 ? [0] : [])]
    : [];
  const dataHeader = [...ascii('data'), ...u32(dataBytes)];
  const body = [...ascii('WAVE'), ...fmtChunk, ...listChunk, ...dataHeader];
  const head = [...ascii('RIFF'), ...u32(body.length + dataBytes), ...body];
  const file = new Uint8Array(head.length + dataBytes);
  file.set(head, 0);
  return file;
}

/** `File` 要的是 `BlobPart[]`；`Uint8Array<ArrayBufferLike>` 得先归一成 `ArrayBuffer`。 */
function asFile(bytes: Uint8Array, name: string): File {
  return new File([new Uint8Array(bytes).buffer], name, { type: 'audio/wav' });
}

describe('wavDurationSeconds', () => {
  it('读得出 fmt 与 data 之间夹着 LIST 的时长', async () => {
    expect(await wavDurationSeconds(asFile(wavFile(60), '会议.wav'))).toBeCloseTo(60, 3);
  });

  it('没有 LIST 的裸头也读得出', async () => {
    expect(await wavDurationSeconds(asFile(wavFile(2, false), 'a.wav'))).toBeCloseTo(2, 3);
  });

  it('不是 WAV 时返回 undefined，而不是 0', async () => {
    const junk = new Uint8Array(128);
    expect(await wavDurationSeconds(asFile(junk, 'a.wav'))).toBeUndefined();
  });
});

describe('audioTimeoutMs', () => {
  it('覆盖后端两条车道的预算，而不是一条', () => {
    // 10 分钟：后端最坏 = 2 × (60 + 600 × 0.5) = 720 s。
    expect(audioTimeoutMs(600)).toBeGreaterThanOrEqual(720_000);
  });

  it('时长未知时退回上限，不退回到 180 s', () => {
    expect(audioTimeoutMs(undefined)).toBeGreaterThan(300_000);
  });

  it('超时随时长单调', () => {
    expect(audioTimeoutMs(120)).toBeGreaterThan(audioTimeoutMs(60));
  });
});
