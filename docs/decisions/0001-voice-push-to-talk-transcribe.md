# 0001: Voice is push-to-talk plus a Live transcription model

Date: 2026-12-17. Status: accepted (owner chose it after the measurements below).

## Decision

The phone's mic button is press-and-hold. Pressing opens one utterance and releasing ends it.
The Mac streams the audio to `gemini-3.5-transcribe-live`, with automatic activity detection
off and `languageCodes: ["tr-TR", "en-US"]`. It sends `activityStart` and `activityEnd` itself.
The final transcript goes straight to `launch_command`, as if it had been typed.

This replaces the Gemini Live conversation bridge (`gemini-4-live`). That bridge used automatic
VAD with a 750 ms silence window and a `dispatch_goal` tool call. It also spoke replies, and it
received run status and 1 fps screen frames.

The model can be set with `AIRTAP_TRANSCRIBE_MODEL`. The documented alternative is
`gemini-transcribe-live-1`.

## Why

Speed is the first priority: fast action, then fast plan (PLAN.md). The old path spent most of
its time waiting for silence.

All numbers were measured on this Mac on 2026-12-17. The input was synthetic Turkish speech
(`say -v Yelda`, 10 commands), streamed in real time in 40 ms chunks with trailing silence trimmed.
"Latency" means end of speech to goal text.

| Setup | p50 | p95 | Correct |
|---|---|---|---|
| Old: auto VAD 750 ms + `gemini-4-live` tool call | 1038 ms | 1067 ms | — |
| Auto VAD 300 ms, high end sensitivity | 701 ms | — | — |
| Push-to-talk + `gemini-4-live` | 541–557 ms | 619–654 ms | — |
| Push-to-talk + `gemini-3.5-transcribe-live`, one session per utterance | 250–258 ms | 290–337 ms | 30/30 |
| Push-to-talk + `gemini-3.5-transcribe-live`, one session reused for 20 | 264–270 ms | 335–342 ms | 40/40 |
| Push-to-talk + `gemini-transcribe-live-1`, reused session | 311–317 ms | 400–410 ms | 40/40 |
| Transcribe model without `languageCodes` | — | — | misheard "Safari'yi aç" ("safari aaj") |
| Apple `DictationTranscriber` tr-TR, on device (macOS 26.6) | ~185 ms incl. 150 ms tail | — | 7/10 |
| **Shipped, end to end:** `audio_end` → `run_accepted` through `/ws/control` | **268 ms** | **357 ms** | **20/20** |

The end-to-end row ran on a real in-process server (dry run) with real Gemini. The first press
included the session connect, which took 250–370 ms in separate probes. That connect overlapped
the time the button was held, so it added no latency.

Apple on-device speech was rejected. `SpeechTranscriber` has no Turkish locale.
`DictationTranscriber` misheard 3 of 10 commands ("Chrome'da yeni sekme aç", "GitHub'da
trending…", "…yaz ve ara"), and contextual strings did not help.

## Session behaviour found by experiment

- The transcription model ends a turn with `generationComplete`. It does not send
  `turnComplete`. It also sends `interimInputTranscription` while the user speaks, plus
  `voiceActivity` events.
- One session handles many utterances. A 48 s idle gap was fine. At 60 s idle the server had
  closed it (`1008 The operation was aborted`).
  - The docs give a 120 s idle limit for the conversation models and "continuous streaming for
    up to 10 minutes" for transcription.
  - Read 2026-12-17: <https://aistudio.google.com/docs/live-api/session-management> and
    <https://aistudio.google.com/docs/live-api/live-transcribe>.
- What the transcriber does about it:
  - opens the session lazily on the first press;
  - keeps every chunk of the current utterance;
  - when the session is found closed, reconnects once and replays the utterance.
- Every exit other than a clean final transcript drops the session, so a late result never
  lands in the next utterance.

## Review

An independent red-team reviewer looked at the plan before implementation. Verdict: adopt with
changes. Each change and how it was handled:

- **Never drop audio inside an utterance.** The per-utterance queue is unbounded, capped at 60 s
  of audio. The old 64-slot drop-oldest queue and the 4 s staleness skip are gone.
- **Empty or very short holds launch nothing.** Holds under 250 ms are not sent for
  transcription. An empty transcript tells the phone "Ses algılanmadı".
- **Timeouts, busy and failures are visible.**
  - No final transcript within 3 s of release → `voice_state` error.
  - Transcript arrives while a run is active → the same busy `assistant_say` as typed commands.
- **Two phones.** One phone owns the recording. A second phone pressing meanwhile gets a
  `voice_state` error.
- **Voice never resolves approvals.** Covered by a test: the transcript "Onayla" during a pending
  approval leaves it pending and gets the busy reply.
- **iOS race conditions.**
  - Permission is asked on the first press, which only asks.
  - A release while the engine starts ends the utterance as soon as it starts.
  - 150 ms of tail audio is captured after release.
- **Clients and contract.** `DATA_STRUCTURES.md` describes the new semantics.
  - The PWA and the fallback `mobile.html` now send `voice_start` when the mic opens. They keep
    tap to start, tap to send, because web press-and-hold fights the asynchronous mic permission.
  - `mobile.html` also sends `audio_end`, which it never did before.
  - Audio outside an open utterance is ignored, so a client that keeps streaming past the 60 s cap
    does not open a new one.
  - The old bridge tests were replaced with adapter tests on a fake socket.
- **Measure on the real phone.** Not done yet: it needs the owner's voice and hands.

Dissent, recorded: the reviewer asked for an utterance id on the wire. It was not added.
- A phone's frames arrive in order on one websocket (TCP), and only one phone owns the recording.
  An id would therefore change nothing the server does today and would change the protocol of
  every client.
- Revisit if utterances ever overlap on one connection, or if voice arrives over more than one
  transport.

## What was given up

The Live conversation model did more than transcription. These capabilities are gone:
- spoken replies and barge-in;
- answers to questions about the screen;
- the model rewriting a rambling request into a goal;
- spoken follow-ups.

None of them served the priority order, and the planner already sees the screen. Removing the
bridge also closes a privacy gap: it sent 1 fps screen frames to Gemini without the secure-field
check that every other screenshot path has.

### Phone web client follow-up (2026-12-18)

The built phone UI is press-and-hold, not tap-to-toggle. It waits for the current Mac
connection's hello before choosing PCM or browser speech recognition. Releasing during
permission or capture startup discards that press; if permission is granted later, its
tracks stop without opening an utterance. Nothing retries by silently starting a different
recognition service after a permission refusal.

The PCM worklet drains already captured packets, including its partial final block, before
the client sends `audio_end`. A 251 ms synthetic vector at 16 kHz used to deliver only
240 ms (below the server minimum); it now delivers 251 ms. This measures sample delivery,
not real-device/network latency. If an open PCM hold is interrupted rather than released,
the client closes **that control socket** so the Mac's existing disconnect handler discards
the incomplete utterance; the screen stream is separate and control reconnects normally.
No new wire messages, provider credentials or server time limits are introduced.

In the browser-recognition path a final word is not permission to send: only normal release
can submit, once, and only finalized text. `stop()` allows a last result; `abort()` discards a
cancelled hold ([Web Speech API](https://webaudio.github.io/web-speech-api/)). Safari remote
capture requires a secure origin and user permission ([WebKit](https://webkit.org/blog/7763/a-closer-look-into-webrtc/)).
First-time permission, actual iPhone microphone hardware, browser recognition availability and
spoken playback must still be checked on the target device.
