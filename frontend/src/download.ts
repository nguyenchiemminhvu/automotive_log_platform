/** Trigger a browser download for an in-memory blob. */
export function downloadBlob(blob: Blob, name: string) {
  const link = document.createElement('a')
  const url = URL.createObjectURL(blob)
  link.download = name
  link.href = url
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** Rasterize standalone SVG markup to a PNG blob using an off-screen canvas. */
export async function svgToPng(
  svg: Blob,
  width: number,
  height: number,
  scale = 2,
  encodeError = 'Could not encode this plot.',
): Promise<Blob> {
  const url = URL.createObjectURL(svg)
  try {
    const image = new Image()
    const canvas = document.createElement('canvas')
    canvas.width = Math.max(1, width * scale)
    canvas.height = Math.max(1, height * scale)
    image.src = url
    await image.decode()
    const context = canvas.getContext('2d')
    if (!context) throw new Error('Canvas is unavailable in this browser.')
    context.drawImage(image, 0, 0, canvas.width, canvas.height)
    return await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error(encodeError)), 'image/png')
    })
  } finally {
    URL.revokeObjectURL(url)
  }
}
