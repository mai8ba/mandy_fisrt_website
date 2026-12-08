"use strict";

const workbookLimit = 96 * 1024 * 1024;
let signingIn;
let failedSignIn;

async function recoverLogin() {
  const account = await BeBeautyAdmin.credential("get");
  if (!account) throw new Error("后台未登录。请在插件的「后台账号设置」中保存账号密码。");
  if (failedSignIn?.revision === account.revision && Date.now() < failedSignIn.until) {
    throw failedSignIn.error;
  }
  signingIn ||= BeBeautyAdmin.signIn(account).catch((error) => {
    if (!isNetworkError(error)) failedSignIn = { revision: account.revision, error, until: Date.now() + 10 * 60 * 1000 };
    throw error;
  }).finally(() => { signingIn = null; });
  await signingIn;
}

function isNetworkError(error) {
  return error instanceof TypeError || ["TimeoutError", "AbortError", "NetworkError"].includes(error.name);
}

async function retrieve(orderNo, token) {
  const stage = (value) => {
    void chrome.runtime.sendMessage({ type: "order-stage-progress", orderNo, token, stage: value }).catch(() => {});
  };
  const downloadWorkbook = () => BeBeautyAdmin.api(`/api/orders/${orderNo}/excel`, {
    signal: AbortSignal.timeout(30000),
  });
  let xlsx;
  try {
    stage("download");
    let response = await downloadWorkbook();
    if (response.status === 401 || response.status === 403) {
      stage("login");
      await recoverLogin();
      stage("download");
      response = await downloadWorkbook();
    }
    if (response.status === 401 || response.status === 403) {
      throw new Error("后台未接受本次登录会话，请检查插件后台账号设置。");
    }
    if (response.status === 404) throw new Error(`后台找不到订单 ${orderNo}。`);
    if (!response.ok) {
      throw Object.assign(new Error(`订单下载失败（HTTP ${response.status}）。`), {
        retryable: [408, 429, 500, 502, 503, 504].includes(response.status),
      });
    }
    if (!response.headers.get("content-type")?.includes("spreadsheetml.sheet")) {
      throw new Error("后台返回的文件并非订单 Excel。");
    }
    if (Number(response.headers.get("content-length")) > workbookLimit) throw new Error("订单 Excel 超过预览大小上限。");
    xlsx = await response.blob();
  } catch (error) {
    if (!isNetworkError(error)) throw error;
    const message = error.name === "TimeoutError" ? "连接 BeBeauty 下载超时。" : "Chrome 到 BeBeauty 的网络连接中断。";
    throw Object.assign(new Error(message), { retryable: true });
  }
  if (xlsx.size > workbookLimit) throw new Error("订单 Excel 超过预览大小上限。");

  stage("read");
  const book = await OrderWorkbook.read(await xlsx.arrayBuffer(), orderNo);
  stage("render");
  const images = await OrderImage.render(book);
  stage("save");
  const blobUrl = URL.createObjectURL(xlsx);
  let archiveError;
  try {
    const download = await OrderAssistant.deadline(
      chrome.runtime.sendMessage({ type: "save-workbook", orderNo, token, blobUrl }), 10000, "Chrome 保存 Excel 等待超时。",
    );
    if (!download?.ok) throw new Error(download?.error || "Chrome 无法保存 Excel。");
  } catch (error) {
    archiveError = error.message;
  }
  setTimeout(() => URL.revokeObjectURL(blobUrl), 10 * 60 * 1000);

  return {
    orderNo,
    region: book.summary[0][1],
    shipping: book.summary[3][1],
    total: book.summary[4][1],
    images,
    archiveError,
  };
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (message.type !== "retrieve-workbook" || sender.tab || sender.id !== chrome.runtime.id ||
      !OrderAssistant.orderNumber.test(message.orderNo) || !OrderAssistant.requestId.test(message.token)) return;
  retrieve(message.orderNo, message.token)
    .then((order) => respond({ ok: true, order }))
    .catch((error) => respond({ ok: false, error: error.message, retryable: error.retryable === true }));
  return true;
});
