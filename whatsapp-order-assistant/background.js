"use strict";

importScripts("core.js");

const offscreenPath = "offscreen.html";
const offscreenUrl = chrome.runtime.getURL(offscreenPath);
let creating;
const inProgress = new Map();

async function ensureOffscreen() {
  const existing = await chrome.runtime.getContexts({
    contextTypes: ["OFFSCREEN_DOCUMENT"], documentUrls: [offscreenUrl],
  });
  if (existing.length) return;
  creating ||= chrome.offscreen.createDocument({
    url: offscreenPath,
    reasons: ["BLOBS", "DOM_PARSER"],
    justification: "Download the authenticated workbook and create local order images.",
  }).finally(() => { creating = null; });
  await creating;
}

function publishStage(orderNo, job, stage) {
  job.stage = stage;
  for (const { tabId, requestId } of job.listeners.values()) {
    void chrome.tabs.sendMessage(tabId, { type: "order-stage", orderNo, requestId, stage }, { frameId: 0 }).catch(() => {});
  }
}

function loadOrder(orderNo, tabId, requestId) {
  let job = inProgress.get(orderNo);
  if (!job) {
    const token = crypto.randomUUID();
    job = { token, stage: "connect", listeners: new Map() };
    const load = ensureOffscreen().then(() => chrome.runtime.sendMessage({ type: "retrieve-workbook", orderNo, token }));
    job.result = OrderAssistant.deadline(load, 115000, "订单处理等待超时。")
      .catch((error) => ({ ok: false, error: error.message, retryable: true }))
      .finally(() => inProgress.delete(orderNo));
    inProgress.set(orderNo, job);
  }
  job.listeners.set(tabId, { tabId, requestId });
  publishStage(orderNo, job, job.stage);
  return job.result;
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.id !== chrome.runtime.id) return;
  const isWhatsApp = sender.frameId === 0 && sender.url?.startsWith("https://web.whatsapp.com/");
  if (isWhatsApp && message.type === "open-admin-settings") {
    chrome.runtime.openOptionsPage().then(() => respond({ ok: true }), (error) => respond({ error: error.message }));
    return true;
  }
  if (!OrderAssistant.orderNumber.test(message.orderNo)) return;
  let operation;
  const offscreenJob = sender.url === offscreenUrl && inProgress.get(message.orderNo);
  const sameJob = offscreenJob && message.token === offscreenJob.token;
  if (message.type === "order-stage-progress" && sameJob) {
    const job = offscreenJob;
    if (job && Object.hasOwn(OrderAssistant.stageLabel, message.stage)) publishStage(message.orderNo, job, message.stage);
    return;
  }
  if (message.type === "read-order" && isWhatsApp && sender.tab?.id != null && OrderAssistant.requestId.test(message.requestId)) {
    operation = loadOrder(message.orderNo, sender.tab.id, message.requestId);
  } else if (message.type === "save-workbook" && sameJob &&
      typeof message.blobUrl === "string" && message.blobUrl.startsWith(`blob:chrome-extension://${chrome.runtime.id}/`)) {
    operation = chrome.downloads.download({
      url: message.blobUrl, filename: `BeBeauty Orders/order-${message.orderNo}.xlsx`, conflictAction: "uniquify", saveAs: false,
    }).then(() => ({ ok: true }));
  } else {
    return;
  }
  operation.then(respond, (error) => respond({ ok: false, error: error.message }));
  return true;
});

chrome.action.onClicked.addListener(async (tab) => {
  if (tab.url?.startsWith("https://web.whatsapp.com/")) {
    try {
      await chrome.tabs.sendMessage(tab.id, { type: "show-panel" });
    } catch {
      // A tab already open when the extension was installed needs a reload.
      await chrome.tabs.reload(tab.id);
    }
  } else {
    await chrome.tabs.create({ url: "https://web.whatsapp.com/" });
  }
});
