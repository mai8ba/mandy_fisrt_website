"""Regress the live WhatsApp photo menu using Chrome's actual file input."""
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright


EXTENSION = Path(__file__).resolve().parents[1]
PAGE = """
<input id="stickers" type="file" accept="image/*">
<button id="photo" role="menuitem" aria-label="照片和视频">Photos</button>
<button id="sticker-menu" role="menuitem" aria-label="新建贴图">Sticker</button>
<script>
  window.selected = [];
  const stickerPicker = document.querySelector("#stickers");
  stickerPicker.onchange = () => window.selected.push("sticker");
  document.querySelector("#sticker-menu").onclick = () => stickerPicker.click();
  document.querySelector("#photo").onclick = () => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = "image/*,video/mp4,video/webm";
    input.multiple = true;
    input.onchange = () => window.selected.push(input.files[0].name);
    document.body.append(input);
    input.click();
  };
</script>
"""


class PhotoPickerTests(unittest.TestCase):
    def test_rejects_sticker_picker_and_accepts_dedicated_photo_picker(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.set_content(PAGE)
                page.add_script_tag(path=str(EXTENSION / "photo-picker.js"))
                accepted = page.evaluate("""() => {
                    const file = new File(["dummy"], "order-DL20990101000000A1B2-1.png", { type: "image/png" });
                    const send = (selector) => !document.querySelector(selector).dispatchEvent(
                      new CustomEvent("bebeauty-stage-order-photo", { bubbles: true, cancelable: true, detail: file })
                    );
                    return [send("#sticker-menu"), send("#photo")];
                }""")
                self.assertEqual(accepted, [False, True])
                self.assertEqual(page.evaluate("window.selected"), ["order-DL20990101000000A1B2-1.png"])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
