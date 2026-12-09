// box/call-hub/call-stats.mjs: per-call counters that answer "where did the audio stop?" in one look.
//
// Pure data, no text of what was said (the counters travel in /call/health, the journal and the call's
// stored events, none of which may carry speech). The hub increments them where each thing happens:
//
//   uplink  frames the owner sent: accepted, or dropped by reason; bytes; first and last frame time
//   eos     audio.eos received, how many ended a real utterance, how many were refused, hub auto-eos
//   stt     gateway speech sockets opened, partials, finals (and empty finals, with the audio length of each, at most 20), errors
//   tts     speech started / ended / failed, PCM chunks and bytes sent down, when the first chunk left (epoch ms)
//   turns   utterances handed to the voice agent, barge-ins
//   greeting  the call-start greeting: played (handed to the TTS, so also in tts.started), skipped, failed, when its first chunk left (epoch ms)

/** How many empty-final audio lengths one call keeps. */
export const EMPTY_FINAL_LIST_MAX = 20

export const DROP_REASONS = Object.freeze(['stale_epoch', 'not_owner', 'not_active', 'bad_frame', 'rate_limited', 'not_found'])

export function createCallStats() {
  const s = {
    uplink: {
      frames: 0,
      bytes: 0,
      accepted: 0,
      acceptedBytes: 0,
      dropped: Object.fromEntries(DROP_REASONS.map((r) => [r, 0])),
      firstFrameAt: null,
      lastFrameAt: null,
    },
    eos: { received: 0, ended: 0, noUtterance: 0, refused: 0, auto: 0 },
    stt: { opened: 0, partials: 0, finals: 0, emptyFinals: 0, errors: 0, emptyFinalMs: [] },
    tts: { started: 0, ended: 0, failed: 0, chunks: 0, bytes: 0, firstChunkAt: null },
    turns: { submitted: 0, notAccepted: 0, bargeIns: 0 },
    owner: { reclaimed: 0, lost: 0 },
    greeting: { played: 0, skipped: 0, failed: 0, firstChunkAt: null },
  }
  return {
    data: s,
    /** One uplink frame of `bytes` arrived. */
    frame(bytes, at) {
      s.uplink.frames += 1
      s.uplink.bytes += bytes
      s.uplink.firstFrameAt ??= at
      s.uplink.lastFrameAt = at
    },
    accepted(bytes) {
      s.uplink.accepted += 1
      s.uplink.acceptedBytes += bytes
    },
    /** Returns true the first time `reason` is seen on this call (so the journal logs it once). */
    dropped(reason) {
      const key = Object.hasOwn(s.uplink.dropped, reason) ? reason : 'bad_frame'
      s.uplink.dropped[key] += 1
      return s.uplink.dropped[key] === 1
    },
    /** An empty final: keep how long its audio was (ms), the first EMPTY_FINAL_LIST_MAX of them. */
    emptyFinal(durationMs) {
      s.stt.emptyFinals += 1
      if (s.stt.emptyFinalMs.length < EMPTY_FINAL_LIST_MAX) s.stt.emptyFinalMs.push(durationMs)
    },
    /** A TTS chunk was sent down: stamps the first one of the call, and the greeting's own first one. */
    ttsChunk(at, isGreeting) {
      s.tts.firstChunkAt ??= at
      if (isGreeting) s.greeting.firstChunkAt ??= at
    },
    snapshot: () => structuredClone(s),
  }
}

/** The journal line at the end of a call: one look tells where the audio stopped. */
export function describeStats(snapshot) {
  const u = snapshot.uplink
  const dropped = Object.entries(u.dropped)
    .filter(([, n]) => n > 0)
    .map(([r, n]) => `${r}=${n}`)
    .join(',')
  return [
    `uplink frames=${u.frames} accepted=${u.accepted} bytes=${u.acceptedBytes} dropped=[${dropped}]`,
    `eos received=${snapshot.eos.received} ended=${snapshot.eos.ended} none=${snapshot.eos.noUtterance} refused=${snapshot.eos.refused} auto=${snapshot.eos.auto}`,
    `stt opened=${snapshot.stt.opened} partials=${snapshot.stt.partials} finals=${snapshot.stt.finals} empty=${snapshot.stt.emptyFinals} emptyMs=[${(snapshot.stt.emptyFinalMs ?? []).join(',')}] errors=${snapshot.stt.errors}`,
    `tts started=${snapshot.tts.started} ended=${snapshot.tts.ended} failed=${snapshot.tts.failed} chunks=${snapshot.tts.chunks} bytes=${snapshot.tts.bytes} firstChunkAt=${snapshot.tts.firstChunkAt ?? '-'}`,
    `turns submitted=${snapshot.turns.submitted} rejected=${snapshot.turns.notAccepted} bargeIns=${snapshot.turns.bargeIns}`,
    `owner reclaimed=${snapshot.owner.reclaimed} lost=${snapshot.owner.lost}`,
    `greeting played=${snapshot.greeting?.played ?? 0} skipped=${snapshot.greeting?.skipped ?? 0} failed=${snapshot.greeting?.failed ?? 0} firstChunkAt=${snapshot.greeting?.firstChunkAt ?? '-'}`,
  ].join(' | ')
}
