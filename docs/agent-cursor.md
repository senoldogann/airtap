# The agent cursor

Airtap's orange arrow points at the intended target. A click request adds one fading ring
(at most 360 ms). The arrow is visual only: it is not the Mac's pointer, does not intercept clicks,
and a pulse is not evidence that the action worked. The phone's own trackpad pointer is neutral
so it is distinguishable from the agent's. Reduce Motion snaps the arrow to its destination without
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
