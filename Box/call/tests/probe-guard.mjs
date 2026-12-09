// Guard for tests/probe-live-voice-agent.mjs: the probe writes sessions and runs model turns, so it
// must point at a throwaway TEST profile (a copy of the config without the live canonical chat),
// never at the live voice profile.
const LIVE = ['hermesvoice']

/** The profile a probe may write to, or a thrown explanation. */
export function probeProfile(env) {
  const name = String(env?.VOICE_PROBE_PROFILE ?? '').trim()
  if (!name) throw new Error('Set VOICE_PROBE_PROFILE to a throwaway test profile (for example hermesvoice-test).')
  const accepted = String(env?.VOICE_PROBE_I_ACCEPT_WRITING_TO ?? '').trim() === name
  if (LIVE.includes(name.toLowerCase())) {
    throw new Error(`"${name}" is the live voice profile: a probe would contaminate its canonical chat. Use a test profile.`)
  }
  if (!/test/i.test(name) && !accepted) {
    throw new Error(`"${name}" does not look like a test profile (its name should contain "test"). Set VOICE_PROBE_I_ACCEPT_WRITING_TO=${name} to override.`)
  }
  return name
}
