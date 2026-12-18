# 0002: The phone's live view streams low-latency H.264 into WebCodecs

Status: accepted as an experiment (2026-12-17). It is the phone PWA's default; the iOS app and the
desktop page stay on JPEG. It is reverted if the numbers on the real iPhone (below, "Not measured yet")
come out worse than JPEG.

## Decision

A client that can decode H.264 asks for it when it opens `/ws/stream` (`?codec=h264`). Any other client
keeps the JPEG stream unchanged.

### One process per client

Each H.264 connection gets its own daemon process, `airtap-mac stream-h264 <fps> <width> <bitrate>`. The
server serves one H.264 client at a time: a newer one replaces the older, which is closed with 4409 and
does not reconnect until its page is shown again.

### Encoding

ScreenCaptureKit captures in 4:2:0 (`420v`), the encoder's own format. Frames go to a VideoToolbox
session created with `EnableLowLatencyRateControl` and these settings:

- RealTime on;
- frame reordering off;
- Constrained High profile, with the level chosen by VideoToolbox;
- AverageBitRate `stream_h264_bitrate`, default 5 Mbit/s;
- full width (1710 px on this Mac).

The process's first frame is a forced keyframe. After motion stops, the last frame is encoded six more
times, so rate control can sharpen text that the moving frames left soft.

**Capture restart.** When one airtap-mac capture process exits, ScreenCaptureKit stops the capture
running in another one, with "the application connection was interrupted".

- Measured on 2026-12-17: the live server's H.264 stream ended every time the JPEG stream before it
  stopped, and the JPEG stream is hit the same way.
- Stopping the capture before exit on SIGTERM did not prevent it.
- Fix: both stream runners restart their capture in the same process, keeping the H.264 encoder, so the
  phone needs no reconnect and no keyframe. The retry has a growing delay and gives up after five failures
  in a row.
- Result: after the other process exited, H.264 delivered 80–83 packets in the next 3 s, against 3–4
  before. JPEG was unchanged (3–4 on a still screen, as without the exit).
- `test_h264_survives_another_capture_process_exiting` fails without the restart.

### Wire format

The daemon writes packets `[u32 BE length][u8 kind][payload]`:

| kind | payload |
|---|---|
| 0 | delta access unit |
| 1 | keyframe access unit, SPS and PPS first |
| 2 | JPEG of the screen (1024 px, q0.64) for the planner's frame cache |

Access units are Annex B. Kind 2 comes at most every 0.4 s while the screen moves, and once when it
settles; it never goes to the phone.

Each websocket message is `[u8 kind][Annex B]`. The phone sends one `ack` per retired access unit (see presentation below),
and `ping` as a heartbeat; the server answers `pong`.

### Backpressure

An outstanding access unit older than 3 s (4 s before the first ACK), checked on sending the next
video packet, or a send blocked for 2 s closes the socket with 4408. The phone reconnects on a
keyframe. No encoded unit is skipped inside a group of pictures.

### Refusal

The server refuses `codec=h264` with 4415 in demo mode (it shows a rendered screen) or without the native
daemon. An unknown codec gets 4415 too. On 4415 the phone switches to JPEG for the page's lifetime.

### Phone

- The phone asks for H.264 when `VideoDecoder.isConfigSupported({codec: 'avc1.640c28', optimizeForLatency: true})`
  says yes.
- It configures the decoder from the keyframe's SPS and decodes every access unit in order, with no rAF
  gate.
- It presents the first decoded frame after idle immediately. Between display refreshes it retains only the newest
  decoded picture, closes overwritten frames, and returns all their individual credits when their replacement is drawn.
  Painting remains at `displayWidth` × `displayHeight`. The coded size is padded
  to 16 px and would shift the touch mapping.
- A decoder error closes the socket. Three in a row without a decoded frame switch the page to JPEG, with
  a visible notice.
- The settings sheet shows the codec next to the fps.

Code: `native/airtap-mac.swift` (`H264StreamRunner`), `airtap/os/native_bridge.py` (`NativeH264Stream`),
`airtap/server/h264_stream.py`, `frontend/src/lib/h264.ts`.

### Burst and fallback presentation (2026-12-18)

Only decoded H.264 output is coalesced. The ACK still retires one input and belongs to the socket
which delivered it; it does not prove a separate physical display refresh. The next refresh can
delay a trailing picture by one display interval. A suspended page can pause refresh entirely:
the presenter retains at most one waiting picture, and teardown cancels it. A failed video paint
closes this connection; the next one starts on a keyframe. For independent JPEGs, one decode and
one latest pending input suffice. Credits for overwritten inputs return with their replacement;
an undecodable JPEG is reported and retired, allowing the next valid image through.

A deterministic Linux test of the actual phone hook used a simulated 2560×1440 output, one isolated
frame and 20 bursts of 12. Canvas draws per burst (p50/p95) fell from 12/12 to 1/1; total draws
fell from 241 to 22. All 241 access units were decoded and acknowledged in order on both versions.
For three JPEGs arriving before a paint, the same first and last images were shown but all three
credits were returned instead of two. Including a bad JPEG and a good one, 5/5 credits returned
instead of 3/5. These are counts, not phone or network latency. See the [WebCodecs
specification](https://www.w3.org/TR/webcodecs/) for decoded-frame ownership and the [HTML
animation frame model](https://html.spec.whatwg.org/multipage/imagebitmap-and-animations.html#animation-frames).
The physical iPhone/LTE exit criterion in PLAN.md remains open.

## Why (measured on this Mac, 2026-12-17)

`h264bench`: the same SCK frames at 1710 px and 30 fps, over 12 s of a mostly still screen.

| | KB/frame p50 / p95 | encode ms p50 / p95 | Mbit/s |
|---|---|---|---|
| JPEG q0.54 (today's crisp frame) | 164.6 / 164.7 | 7.2 / 14.0 | 39.8 if every frame were sent |
| H.264 low latency, 6 Mbit/s | 0.5 / 0.7 (4 s run with some change: p95 9.9) | 12.3 / 13.3 | 0.27–0.53 |

- **Today's JPEG stream**
  - On a still screen it sends a crisp 1710 px frame only every 0.5–2 s.
  - While the screen moves it sends 960 px q0.54 frames.
  - At 150 ms RTT, three frames in flight cap it at about 20 fps.
- **H.264**
  - It keeps the full 1710 px at 30 fps on a fraction of that bandwidth.
  - Six seconds of `stream-h264` gave these numbers:
    - the first keyframe 300 ms after the process started;
    - a 76 KB keyframe;
    - 166 delta frames, p50 0.6 KB.
- **Through the live server**: `wss://` over `tailscale serve`, from this Mac and not from the phone's
  network. Three alternating 8 s rounds per codec; every frame was acked on arrival; the screen was in
  use by another session.

  | | fps | Mbit/s | message p50 / max | first frame |
  |---|---|---|---|---|
  | JPEG (today) | 1.1–1.2 | 2.4–2.8 | 295 KB / 300 KB | 18–164 ms |
  | H.264 | 22.3–22.4 (config 24) | 0.31–0.42 | 0.4–0.5 KB / 117 KB | 322–345 ms |

  JPEG's motion filter treated these changes as ambient and sent a crisp 1710 px frame about once a
  second. H.264 sent every change, at a seventh of the bandwidth. Its first frame is slower, because each
  connection starts its own capture process; JPEG answers the first frame from the cache.
- **Decode in Safari's engine** (headless WebKit 27.2):
  - All 120 access units of a 4 s capture decoded at 1710×1112, codec `avc1.640c28`.
  - Decode took p50 3 ms and p95 65 ms; the p95 is the first keyframe and warm-up.
  - WebKit fixed H.264 output-order bugs in Safari 26.4 and 27.0 (docs/landscape.md).

## Not measured yet

These are the reasons to switch, so the status stays "experiment" until they exist:

- bytes and latency **while the screen moves** (the shared screen was in use, capture is read-only, and
  nothing was moved to make motion);
- glass-to-glass latency on the real iPhone over Tailscale, including how long iOS's hardware decoder
  takes before its output callback fires;
- text sharpness at 5 Mbit/s against the crisp JPEG (4:2:0 blurs coloured text).

## Review

An independent red-team review (a subagent that read the code and this record) said **adopt with
changes**. Its findings, and what was done with each:

1. **The planner's frame cache would go stale.** An H.264-only phone would stop feeding the cache, and
   every vision prompt would then pay for a fresh screenshot.
   - Done: kind 2 JPEGs refresh the cache.
   - Done: an H.264 client gets no first JPEG from the cache.
2. **A still screen gets no frames.** Then no keyframe could be answered and nothing would sharpen.
   - Done: one process per client makes the first frame a keyframe.
   - Done: the last frame is re-encoded after motion stops.
3. **The web client kept only the newest frame.** H.264 needs every access unit, in order.
   - Done: each message goes straight to `decode()`.
   - Done: the canvas is sized from `displayWidth`.
4. **Shared-encoder resume and byte budgets are fragile.** These were the stale-ack reset, one slow client
   stalling the rest, and keyframe storms.
   - Done: the reviewer's simpler variant, one client per process, with a client that falls behind closed
     and reconnected.
5. **Silent fallbacks.** These were the Python capture path and demo mode.
   - Done: an explicit 4415, and a visible switch after repeated decoder errors.
6. **The wire change needs a schema and tests.** Done:
   - the format is written above and in `h264_stream.py`;
   - `tests/test_h264_stream.py`: packets, backpressure, refusal, and the real encoder starting on SPS/PPS/IDR;
   - the WebKit e2e test decodes a synthetic stream and acks every frame;
   - the default `/ws/stream` stays JPEG (`tests/test_bulletproof_v04.py`).
7. **Two capture streams** run when the iOS app and the PWA are both open. Accepted (see below).
8. **The level cap.** Level 4.0 cannot hold 1920 px. Done: the level is automatic, and the codec string is
   read from the SPS.

**Dissent (kept):**

- The case rests on a mostly-still bench. The moving-screen bytes, glass-to-glass latency and text
  sharpness should be measured on the iPhone before this is called done.
- A cheaper interim fix would have been a larger JPEG in-flight window. It was not tried.

## What is given up

- Two capture streams run at once when a JPEG client (the iOS app or the desktop page) and an H.264 client
  are connected together.
- A client that falls behind costs a reconnect and a keyframe: about 0.3 s, and a frame about half the size
  of one crisp JPEG. It does not cost a skipped frame.
- Only one phone can watch H.264 at a time.
- The first picture after connecting takes about 0.33 s, against 0.02–0.16 s for JPEG served from the
  cache.
