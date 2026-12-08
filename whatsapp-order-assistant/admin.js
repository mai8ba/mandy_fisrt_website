"use strict";

const BeBeautyAdmin = (() => {
  function credential(action, value) {
    return new Promise((resolve, reject) => {
      const open = indexedDB.open("bebeauty-admin", 1);
      open.onupgradeneeded = () => open.result.createObjectStore("login");
      open.onerror = () => reject(open.error);
      open.onsuccess = () => {
        const db = open.result;
        const transaction = db.transaction("login", action === "get" ? "readonly" : "readwrite");
        const store = transaction.objectStore("login");
        const request = action === "put" ? store.put(value, "account") : store[action]("account");
        transaction.oncomplete = () => { db.close(); resolve(request.result); };
        transaction.onabort = () => { db.close(); reject(transaction.error); };
      };
    });
  }

  function api(path, options = {}) {
    return fetch(OrderAssistant.origin + path, {
      credentials: "include", cache: "no-store", redirect: "error",
      signal: AbortSignal.timeout(15000),
      ...options,
    });
  }

  async function signIn({ username, password }) {
    const response = await api("/api/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    if (response.status === 401) throw new Error("BeBeauty 后台账号或密码不正确，请在插件设置中更新。");
    if (response.status === 429) throw new Error("BeBeauty 后台限制了登录频率，请稍后再试。");
    if (!response.ok || !(await response.json()).ok) throw new Error(`BeBeauty 后台登录失败（HTTP ${response.status}）。`);
  }

  return { credential, api, signIn };
})();
