"""Regression test for the WhatsApp Web message markup observed in Chrome."""
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright


EXTENSION = Path(__file__).resolve().parents[1]
HTML = """
<div id="pane-side">
  <div role="row"><div aria-selected="true"><span title="Test contact">Test contact</span></div></div>
  <div role="row"><div><span title="Test contact">Test contact</span></div></div>
</div>
<div id="main">
  <header>
    <button id="info" data-testid="conversation-info-header-button"
      aria-label="联系人信息" aria-labelledby="info title"></button>
    <div id="title">Test contact</div>
  </header>
  <div data-id="3EB0000000000000000001" role="row">
    <div style="display:flex;align-items:flow-end"><div data-testid="msg-container">
      <span class="selectable-text">I have generated the order ,No: DL20990101000000A1B3.</span>
    </div></div>
  </div>
  <div data-id="3EB0000000000000000002" role="row">
    <div style="display:flex;align-items:flow-start"><div data-testid="msg-container">
      <div aria-label="引用的消息">
        <span class="selectable-text">I have generated the order ,No: DL20990101000000A1B3.</span>
      </div>
      <span class="selectable-text">Please check this order.</span>
    </div></div>
  </div>
  <div data-id="3EB0000000000000000003" role="row">
    <div style="display:flex;align-items:flow-start"><div data-testid="msg-container">
      <span class="selectable-text">I have generated the order ,No: DL20990101000000A1B2.</span>
    </div></div>
  </div>
  <footer><div contenteditable="true" role="textbox" aria-label="输入要向“Test contact”发送的消息"></div></footer>
</div>
"""


class WhatsAppDOMTests(unittest.TestCase):
    def test_current_layout_reads_incoming_order_only_and_guards_recipient(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.set_content(HTML)
                for name in ("core.js", "whatsapp.js"):
                    page.add_script_tag(path=str(EXTENSION / name))

                orders = page.evaluate("""() => {
                    window.originalChat = WhatsAppPage.snapshot();
                    return originalChat.thread.map(message => WhatsAppPage.orderIn(message));
                }""")
                self.assertEqual(orders, ["", "", "DL20990101000000A1B2"])
                self.assertTrue(page.evaluate("WhatsAppPage.sameChat(originalChat)"))

                page.evaluate("""() => {
                    document.querySelector('[aria-selected]').removeAttribute('aria-selected');
                    document.querySelector('#pane-side [role=row]:last-child > div').setAttribute('aria-selected', 'true');
                }""")
                self.assertFalse(page.evaluate("WhatsAppPage.sameChat(originalChat)"))

                page.locator("#info").evaluate("button => button.setAttribute('aria-label', '群组信息')")
                self.assertIsNone(page.evaluate("WhatsAppPage.snapshot()"))
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
