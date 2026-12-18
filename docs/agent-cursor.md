# The agent cursor

Airtap's orange arrow points at the intended target. A click request adds one fading ring
(at most 360 ms). The arrow is visual only: it is not the Mac's pointer, does not intercept clicks,
and a pulse is not evidence that the action worked. The phone's trackpad pointer is a lighter
orange with a thin fading trail, distinct from the darker agent pointer. Reduce Motion snaps the arrow to its destination without
a pulse. A stationary cursor does not require continuous animation; it is redrawn for layout changes
and the hide deadline. The Mac HUD is excluded from capture as before, and the phone draws locally.

Design checked 2026-12-18: [noVNC](https://github.com/novnc/noVNC) documents local cursor rendering;
[CursorFokus](https://github.com/namuan/CursorFokus) is a reference for a fading click ring.
Airtap uses its own arrow and renderer. Reduce Motion follows the [W3C guidance](https://www.w3.org/WAI/WCAG22/Techniques/css/C39)
in the PWA and [the SwiftUI environment](https://developer.apple.com/documentation/swiftui/environmentvalues/accessibilityreducemotion)
on Apple platforms. This visual cleanup supports Phase A: it makes the target easier to see without
mistaking a dispatched action for a verified effect. It does not change the executor or protocol.

## Screen-free performance check

On 2026-12-18, instrumenting the cursor canvas draw calls in Linux WebKit over the same synthetic demo:
five two-second windows after a click pulse finished, unchanged main vs. this branch.

| Motion preference | Main, p50 / p95 | This change, p50 / p95 |
|---|---:|---:|
| Default | 246 / 248 draws | 0 / 0 draws |
| Reduce Motion | 120 / 124 draws | 0 / 0 draws |

The arrow stays visible in those windows. The comparison measures draw calls, not native Apple UI,
CPU/battery use, or phone-to-host latency. On Mac and iPhone, the actual overlay, native Reduce Motion
and capture exclusion still need a native smoke run.


## Phone trackpad feedback (2026-12-18)

The lighter arrow follows phone input locally. The small pointer seen in the captured video is
macOS's pointer; it also waits for video capture, encoding, transport and presentation. A gap
between the two is not a measurement of how long macOS took to act.

The phone sends the first motion event without waiting for a refresh, then forwards only the latest
motion per refresh until the burst ends. A pending movement is flushed before either button edge.
The local arrow reads from the latest pointer state without a per-move React state update. The trail
retains at most ten rendered points, is capped at 46 CSS pixels, and fades within 160 ms; Reduce Motion
hides it and a resting pointer needs no extra draws. No native capture, input permissions, button
message, or wire format changed.

A deterministic test of the actual gesture hook used 100 isolated first moves at different phases of
a simulated display refresh. At 60 Hz the delay between entering the move handler and submitting the
first control message went from 8.25/15.75 ms p50/p95 to 0/0 ms (no refresh wait). At 120 Hz it went from
4.13/7.88 ms to 0/0 ms. Given 240 movement samples over 60 refreshes, the old hook called its React
pointer state setter 240 times and sent 60 hover updates. The new one calls no React state setter for
movement and sends 61 updates: one prompt update plus one latest value per refresh. These are isolated
dispatch measurements, not Mac actuation, React commit counts, or glass-to-glass latency.
