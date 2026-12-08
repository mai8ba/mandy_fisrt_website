"use strict";

// WhatsApp creates the photo input inside its menu handler. Capture only that
// input while the exact menu action runs in the page's own JavaScript world.
document.addEventListener("bebeauty-stage-order-photo", (event) => {
  const button = event.target;
  const file = event.detail;
  if (!button?.matches?.("button[role='menuitem'], [role='menuitem']") ||
      !(file instanceof File) || file.type !== "image/png" ||
      !/^order-DL\d{14}[0-9A-F]{4}-\d+\.png$/.test(file.name) ||
      file.size === 0 || file.size > 24 * 1024 * 1024) return;

  const prototype = HTMLInputElement.prototype;
  const originalDescriptor = Object.getOwnPropertyDescriptor(prototype, "click");
  const originalClick = prototype.click;
  let photoInput;
  prototype.click = function (...args) {
    if (this.type !== "file") return originalClick.apply(this, args);
    // The persistent image-only input is WhatsApp's sticker picker.
    const formats = this.accept.split(",").map((format) => format.trim());
    if (this.multiple && formats.some((format) => format.startsWith("image/")) &&
        formats.some((format) => format.startsWith("video/"))) photoInput = this;
  };
  try {
    button.click();
  } finally {
    if (originalDescriptor) Object.defineProperty(prototype, "click", originalDescriptor);
    else delete prototype.click;
  }
  if (!photoInput) return;

  const files = new DataTransfer();
  files.items.add(file);
  photoInput.files = files.files;
  event.preventDefault();
  // Let the menu handler finish updating the page before it sees the file.
  queueMicrotask(() => photoInput.dispatchEvent(new Event("change", { bubbles: true, composed: true })));
}, true);
