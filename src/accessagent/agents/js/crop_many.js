// Cut many regions out of one full-page PNG, downscale each and JPEG-compress it.
// Called with { data: base64 PNG, clips: [{x, y, w, h}], maxPx, quality };
// returns one base64 JPEG (or null for an empty region) per clip.
const bytes = Uint8Array.from(atob(args.data), (c) => c.charCodeAt(0));
const bitmap = await createImageBitmap(new Blob([bytes], { type: 'image/png' }));
const results = [];
for (const clip of args.clips) {
  const x = Math.max(0, Math.floor(clip.x));
  const y = Math.max(0, Math.floor(clip.y));
  const sw = Math.min(bitmap.width - x, Math.ceil(clip.w));
  const sh = Math.min(bitmap.height - y, Math.ceil(clip.h));
  if (sw < 1 || sh < 1) { results.push(null); continue; }
  const scale = Math.min(1, args.maxPx / Math.max(sw, sh));
  const w = Math.max(1, Math.round(sw * scale));
  const h = Math.max(1, Math.round(sh * scale));
  const canvas = new OffscreenCanvas(w, h);
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, w, h);
  ctx.drawImage(bitmap, x, y, sw, sh, 0, 0, w, h);
  const blob = await canvas.convertToBlob({ type: 'image/jpeg', quality: args.quality });
  const out = new Uint8Array(await blob.arrayBuffer());
  let binary = '';
  for (let i = 0; i < out.length; i += 0x8000) {
    binary += String.fromCharCode.apply(null, out.subarray(i, i + 0x8000));
  }
  results.push(btoa(binary));
}
return results;
