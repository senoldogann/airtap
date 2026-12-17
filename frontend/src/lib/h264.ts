// H.264 live view (decision 0002): the server sends `[u8 kind][Annex B access unit]` per message,
// kind 1 = keyframe (SPS and PPS first), 0 = delta; the first message is always a keyframe.

export type StreamCodec = 'h264' | 'jpeg'

/** Close codes of /ws/stream?codec=h264 (airtap/server/h264_stream.py). */
export const CLOSE_UNSUPPORTED = 4415
export const CLOSE_BEHIND = 4408
export const CLOSE_REPLACED = 4409

/** The codec string the Mac's encoder produces at 1710 px (Constrained High, level 4.0), for the capability check. */
const PROBE_CODEC = 'avc1.640c28'

export interface AccessUnit {
  key: boolean
  data: Uint8Array
}

export function splitAccessUnit(buf: ArrayBuffer): AccessUnit {
  const bytes = new Uint8Array(buf)
  if (bytes.length < 2) throw new Error(`H.264 message too short: ${bytes.length} bytes`)
  return { key: bytes[0] === 1, data: bytes.subarray(1) }
}

/** `avc1.PPCCLL` from the first SPS (NAL type 7) of an Annex B access unit, or null when it has none. */
export function codecFromAnnexB(au: Uint8Array): string | null {
  // A 3-byte start code (00 00 01) also ends every 4-byte one (00 00 00 01).
  for (let i = 0; i + 6 < au.length; i++) {
    if (au[i] !== 0 || au[i + 1] !== 0 || au[i + 2] !== 1) continue
    if ((au[i + 3] & 0x1f) !== 7) continue
    const hex = (b: number) => b.toString(16).padStart(2, '0')
    return `avc1.${hex(au[i + 4])}${hex(au[i + 5])}${hex(au[i + 6])}`
  }
  return null
}

/** Whether this browser can decode the Mac's stream with WebCodecs (Safari 26 can). */
export async function canDecodeH264(): Promise<boolean> {
  if (typeof VideoDecoder === 'undefined') return false
  const support = await VideoDecoder.isConfigSupported({ codec: PROBE_CODEC, optimizeForLatency: true })
  return support.supported === true
}

/**
 * Adapter around one WebCodecs VideoDecoder for one stream connection: decodes every access unit in
 * order (no frame may be skipped inside a group of pictures) and hands each decoded frame to `onFrame`,
 * which must close it. A decoder error is final for this connection: the caller reconnects, and the new
 * connection starts on a keyframe.
 */
export class H264Decoder {
  private decoder: VideoDecoder | null = null
  private timestampUs = 0
  private readonly onFrame: (frame: VideoFrame) => void
  private readonly onError: (err: Error) => void

  constructor(onFrame: (frame: VideoFrame) => void, onError: (err: Error) => void) {
    this.onFrame = onFrame
    this.onError = onError
  }

  push(buf: ArrayBuffer): void {
    const au = splitAccessUnit(buf)
    if (!this.decoder) {
      if (!au.key) throw new Error('H.264 stream did not start on a keyframe')
      const codec = codecFromAnnexB(au.data)
      if (!codec) throw new Error('H.264 keyframe carries no SPS')
      this.decoder = new VideoDecoder({ output: this.onFrame, error: (e) => this.onError(e) })
      this.decoder.configure({ codec, optimizeForLatency: true })
    }
    if (this.decoder.state !== 'configured') return
    this.timestampUs += 33_333
    this.decoder.decode(
      new EncodedVideoChunk({ type: au.key ? 'key' : 'delta', timestamp: this.timestampUs, data: au.data }),
    )
  }

  close(): void {
    if (this.decoder && this.decoder.state !== 'closed') this.decoder.close()
    this.decoder = null
  }
}
