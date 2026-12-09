// box/call-hub/call-audio.mjs: the audio side of ONE call: the current utterance (STT), the speaker (TTS)
// and the limits on what a client may push. Built on audio-pipeline.mjs; knows nothing of clients.
import { createReplyStreamer, createSttUtterance, createTtsSpeaker } from './audio-pipeline.mjs'
import { AUDIO_RATE } from './protocol.mjs'

export const DEFAULT_AUDIO_LIMITS = Object.freeze({
  /** one utterance is cut off (as if the client had sent eos) after this much audio: 60 s */
  maxUtteranceBytes: 60 * AUDIO_RATE * 2,
  /** sustained uplink budget: twice real time, with a 4 s burst */
  ratePerSec: 2 * AUDIO_RATE * 2,
  burstBytes: 4 * AUDIO_RATE * 2,
  /**
   * A safety net for a client whose end-of-speech never arrives: an utterance that has taken audio and then
   * heard nothing for this long is ended by the hub, as if the client had sent `audio.eos`. The phone itself
   * ends an utterance 0.9 s after the last word, so a healthy client never reaches this.
   */
  autoEosMs: 2500,
})

const defaultTimers = {
  setTimer: (fn, ms) => {
    const t = setTimeout(fn, ms)
    t.unref?.()
    return t
  },
  clearTimer: (h) => clearTimeout(h),
}

/**
 * @param {object} o
 * @param {Function} o.connect  (kind, profile) => Promise<socket>
 * @param {string} o.profile    the voice profile whose STT/TTS providers the gateway uses
 * @param {object} o.sinks      { partial(text), final({text, raw}), sttError(reason), ttsStart, ttsChunk, ttsEnd, ttsError, speaking(bool) }
 */
export function createCallAudio({ connect, profile, sinks, limits = {}, now = Date.now, timers = {} }) {
  const lim = { ...DEFAULT_AUDIO_LIMITS, ...limits }
  /** the utterance still taking audio, and every utterance (this one included) whose final has not come back */
  let utterance = null
  const inflight = new Set()
  let utteranceBytes = 0
  let utteranceCount = 0
  let tokens = lim.burstBytes
  let refilledAt = now()
  let closed = false
  let eosTimer = null
  const { setTimer, clearTimer } = { ...defaultTimers, ...timers }

  const clearEosTimer = () => {
    if (eosTimer !== null) clearTimer(eosTimer)
    eosTimer = null
  }

  /** Standby: the voice agent's later words are not spoken (the line already handed to the speaker still plays out). */
  let muted = false

  const speaker = createTtsSpeaker({
    connect,
    profile,
    onStart: (info) => sinks.ttsStart?.(info),
    onChunk: (replyId, pcm) => sinks.ttsChunk?.(replyId, pcm),
    onEnd: (info) => sinks.ttsEnd?.(info),
    onError: (info) => sinks.ttsError?.(info),
    ...timers,
  })
  const streamer = createReplyStreamer({ speak: (text) => (muted ? undefined : speaker.speak(text)) })

  function takeTokens(bytes) {
    const t = now()
    tokens = Math.min(lim.burstBytes, tokens + ((t - refilledAt) / 1000) * lim.ratePerSec)
    refilledAt = t
    if (bytes > tokens) return false
    tokens -= bytes
    return true
  }

  function startUtterance() {
    utteranceBytes = 0
    const index = ++utteranceCount
    const u = createSttUtterance({
      connect,
      profile,
      now,
      onPartial: (text) => {
        if (inflight.has(u)) sinks.partial?.(text)
      },
      onOpen: () => sinks.sttOpened?.(),
      onFinal: (result) => {
        if (!inflight.delete(u)) return
        if (utterance === u) utterance = null
        sinks.speaking?.(inflight.size > 0)
        sinks.final?.({ ...result, index })
      },
      onError: (reason) => {
        if (!inflight.delete(u)) return
        if (utterance === u) utterance = null
        sinks.speaking?.(inflight.size > 0)
        sinks.sttError?.(reason)
      },
      ...timers,
    })
    utterance = u
    inflight.add(u)
    sinks.speaking?.(true)
    return u
  }

  return {
    /** 'ok' or 'limited' (the frame was dropped). */
    pushPcm(pcm) {
      if (closed) return 'ok'
      if (!takeTokens(pcm.length)) return 'limited'
      const u = utterance ?? startUtterance()
      u.push(pcm)
      utteranceBytes += pcm.length
      if (utteranceBytes >= lim.maxUtteranceBytes) {
        this.eos()
        return 'ok'
      }
      clearEosTimer()
      if (lim.autoEosMs > 0) {
        eosTimer = setTimer(() => {
          eosTimer = null
          if (utterance === u && !closed) {
            sinks.autoEos?.()
            this.eos()
          }
        }, lim.autoEosMs)
      }
      return 'ok'
    },
    /** End the current utterance. True when there was one to end. */
    eos() {
      clearEosTimer()
      const u = utterance
      if (!u) return false
      utterance = null // the next frame opens the next utterance while this one waits for its final
      u.eos()
      return true
    },
    /** The person talks over the voice: stop speaking. The utterance in flight is the interruption itself and stays. */
    bargeIn() {
      speaker.stop()
      streamer.reset()
    },
    /** The owner changed or the call ends: stop speaking AND drop whatever the old owner had half said. */
    reset() {
      clearEosTimer()
      this.bargeIn()
      if (inflight.size) {
        for (const u of inflight) u.cancel()
        inflight.clear()
        utterance = null
        sinks.speaking?.(false)
      }
    },
    /** A row the voice agent said: `{ id, text, final }`. Whole sentences go to the TTS. */
    say(row) {
      if (!closed) streamer.update(row)
    },
    /** One whole line to the TTS (the call-start greeting): not a streamed row. Barge-in and reset stop it like any reply. */
    speak(text, tag = null) {
      if (!closed && !muted) speaker.speak(text, tag)
    },
    /**
     * Standby on: finish the line the agent is saying (flush its unfinished tail to the speaker, never cut a sentence
     * that was started), then speak nothing more. Off: speech is normal again (rows keep their spoken offsets, so nothing already said is repeated).
     */
    setMuted(on) {
      if (on === muted) return
      if (on) streamer.flush()
      muted = on
    },
    get muted() {
      return muted
    },
    close() {
      closed = true
      this.reset()
    },
    get speakerPending() {
      return speaker.pending
    },
    get hasUtterance() {
      return inflight.size > 0
    },
  }
}
