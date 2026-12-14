// Downscale + JPEG-compress an image in the browser (no Python imaging library needed).
// Called with { data: base64 PNG, maxPx: number, quality: 0..1 }; returns base64 JPEG.
const bytes = Uint8Array.from(atob(args.data), (c) => c.charCodeAt(0));
const bitmap = await createImageBitmap(new Blob([bytes], { type: 'image/png' }));
const scale = Math.min(1, args.maxPx / Math.max(bitmap.width, bitmap.height));
const w = Math.max(1, Math.round(bitmap.width * scale));
const h = Math.max(1, Math.round(bitmap.height * scale));
const canvas = new OffscreenCanvas(w, h);
const ctx = canvas.getContext('2d');
ctx.fillStyle = '#ffffff';
ctx.fillRect(0, 0, w, h);
ctx.drawImage(bitmap, 0, 0, w, h);
const blob = await canvas.convertToBlob({ type: 'image/jpeg', quality: args.quality });
const out = new Uint8Array(await blob.arrayBuffer());
let binary = '';
for (let i = 0; i < out.length; i += 0x8000) {
  binary += String.fromCharCode.apply(null, out.subarray(i, i + 0x8000));
}
return btoa(binary);
