import { loadImage } from "./upiScan.js";

// Same limit as the API (MAX_RECEIPT_BYTES in api/routes.py).
export const MAX_RECEIPT_BYTES = 4 * 1024 * 1024;
const KEEP_AS_IS_BYTES = 1.5 * 1024 * 1024;
const MAX_SIDE = 2600;

export function needsConversion(file) {
  return (
    !["image/jpeg", "image/png"].includes(file.type) ||
    file.size > KEEP_AS_IS_BYTES
  );
}

export function fitWithin(width, height, maxSide = MAX_SIDE) {
  const scale = Math.min(1, maxSide / Math.max(width, height, 1));
  return {
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
  };
}

async function toJpeg(file) {
  const url = URL.createObjectURL(file);
  try {
    const image = await loadImage(url);
    const size = fitWithin(image.naturalWidth, image.naturalHeight);
    const canvas = document.createElement("canvas");
    canvas.width = size.width;
    canvas.height = size.height;
    const context = canvas.getContext("2d");
    // JPEG has no transparency; without this, clear areas turn black.
    context.fillStyle = "#fff";
    context.fillRect(0, 0, size.width, size.height);
    context.drawImage(image, 0, 0, size.width, size.height);
    const blob = await new Promise((resolve) =>
      canvas.toBlob(resolve, "image/jpeg", 0.85),
    );
    if (!blob) throw new Error("Could not prepare that photo");
    const name = (file.name || "receipt").replace(/\.[^.]*$/, "") + ".jpg";
    return new File([blob], name, { type: "image/jpeg" });
  } finally {
    URL.revokeObjectURL(url);
  }
}

// Make a chosen file acceptable to the API: PDFs pass through, photos in other
// formats (WebP, HEIC where the browser can open it) or large ones become a
// smaller JPEG. Throws with a message for the user if that isn't possible.
export async function prepareReceipt(file) {
  let result = file;
  if (file.type !== "application/pdf") {
    if (file.type && !file.type.startsWith("image/"))
      throw new Error("Receipts can be photos or PDF files");
    if (needsConversion(file)) result = await toJpeg(file);
  }
  if (result.size > MAX_RECEIPT_BYTES)
    throw new Error("That receipt is too large. Use a file under 4 MB.");
  return result;
}
