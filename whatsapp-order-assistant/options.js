"use strict";

const form = document.querySelector("form");
const username = form.elements.namedItem("username");
const password = form.elements.namedItem("password");
const submit = form.querySelector("[type='submit']");
const remove = form.querySelector("#remove");
const output = document.querySelector("output");

function status(text, error = false) {
  output.textContent = text;
  output.toggleAttribute("data-error", error);
}

async function refresh() {
  const account = await BeBeautyAdmin.credential("get");
  remove.hidden = !account;
  username.value = account?.username || "";
  password.value = "";
  status(account ? "此 Chrome 已保存后台账号。密码留空显示。" : "");
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submit.disabled) return;
  const account = { username: username.value.trim(), password: password.value, revision: crypto.randomUUID() };
  if (!account.username || !account.password) return;
  submit.disabled = remove.disabled = true;
  status("正在验证后台登录…");
  try {
    await BeBeautyAdmin.signIn(account);
    await BeBeautyAdmin.credential("put", account);
    await chrome.storage.local.set({ adminAccountRevision: account.revision });
    await refresh();
    status("保存成功，后台已登录。WhatsApp 中可自动处理订单。");
  } catch (error) {
    status(error.message, true);
  } finally {
    submit.disabled = remove.disabled = false;
  }
});

remove.addEventListener("click", async () => {
  if (remove.disabled) return;
  try {
    await BeBeautyAdmin.credential("delete");
    await chrome.storage.local.set({ adminAccountRevision: crypto.randomUUID() });
    await refresh();
    status("已移除保存的账号密码。Chrome 中尚有效的后台会话仍可使用。");
  } catch (error) {
    status(error.message, true);
  }
});

refresh().catch((error) => status(error.message, true));
