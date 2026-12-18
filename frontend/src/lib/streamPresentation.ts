// One presenter belongs to one socket. A credit retires one input, not necessarily one canvas draw.
// Coalesced inputs are credited together only after their replacement is consumed.
interface DisplayClock {
  schedule(callback: () => void): number
  cancel(id: number): void
}

const displayClock: DisplayClock = {
  schedule: callback => requestAnimationFrame(callback),
  cancel: id => cancelAnimationFrame(id),
}

type Credit = (count: number) => void

/** Decode every H.264 access unit upstream. Only coalesce *decoded* frames: never skip a dependency. */
export function decodedVideoPresenter(
  paint: (f: VideoFrame) => void, credit: Credit, reportError: (reason: unknown) => void, clock = displayClock,
) {
  let tick: number | null = null
  let pending: VideoFrame | null = null
  let owed = 0
  let closed = false

  const present = (frame: VideoFrame, count: number) => {
    try {
      paint(frame)
    } catch (error) {
      // A scheduled draw does not run inside the decoder callback. Fail this socket explicitly;
      // keeping it open would permanently lose the entire pending batch of credits.
      closed = true
      reportError(error)
      return
    } finally {
      frame.close()
    }
    credit(count)
  }
  const refresh = () => {
    tick = null
    if (!pending) return
    const frame = pending, count = owed
    pending = null
    owed = 0
    present(frame, count)
    // Keep the gate until the next display refresh; an empty refresh returns us to immediate painting.
    if (!closed) tick = clock.schedule(refresh)
  }
  return {
    push(frame: VideoFrame) {
      if (closed) { frame.close(); return }
      if (tick === null) {
        present(frame, 1) // No extra display interval for an isolated output or first keyframe.
        if (!closed) tick = clock.schedule(refresh)
      } else {
        pending?.close()
        pending = frame
        owed++
      }
    },
    close() {
      closed = true
      if (tick !== null) clock.cancel(tick)
      tick = null
      pending?.close()
      pending = null
      owed = 0
    },
  }
}

/** JPEGs are independent. Decode one at a time; while busy, keep one latest input and its group's credits. */
export function jpegPresenter(
  decode: (blob: Blob) => Promise<ImageBitmap>, paint: (f: ImageBitmap) => void, credit: Credit,
  reportError: (reason: unknown) => void, clock = displayClock,
) {
  let busy = false, closed = false
  let pending: Blob | null = null
  let owed = 0
  let bitmap: ImageBitmap | null = null
  let tick: number | null = null

  const drain = async (): Promise<void> => {
    if (busy || closed || !pending) return
    busy = true
    const blob = pending, count = owed
    pending = null
    owed = 0
    const retire = () => {
      bitmap?.close()
      bitmap = null
      busy = false
      if (!closed) {
        credit(count)
        void drain()
      }
    }
    try {
      const result = await decode(blob)
      if (closed) { result.close(); return }
      bitmap = result
      tick = clock.schedule(() => {
        tick = null
        try { paint(result) } catch (error) { reportError(error) } finally { retire() }
      })
    } catch (error) {
      if (!closed) reportError(error)
      retire() // A malformed independent JPEG must not consume a credit forever.
    }
  }

  return {
    push(blob: Blob) {
      if (closed) return
      pending = blob
      owed++
      void drain()
    },
    close() {
      closed = true
      if (tick !== null) clock.cancel(tick)
      tick = null
      bitmap?.close()
      bitmap = null
      pending = null
      owed = 0
    },
  }
}
