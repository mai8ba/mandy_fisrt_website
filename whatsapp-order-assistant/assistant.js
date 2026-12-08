"use strict";

(async () => {
  let { autoWelcome, autoOrder } = await chrome.storage.local.get({ autoWelcome: true, autoOrder: true });
  let chat;
  let ready;
  let fetching;
  let busy = false;
  let detected = "";
  let attempted = "";
  let retry;
  const retryDelays = [2000, 6000, 15000];
  let orderAutoAttempt = "";
  let messagesAfterOrder = [];
  let welcomeStatus = "";
  let unreadSweep;
  let nextSweepAt = 0;
  let activeArrival;
  let observedMain;
  const unreadState = new Map();
  const unreadQueue = new Map();
  const earlierOrderMessages = new Set();
  let progress = {};
  let ledgerVersion = 0;

  const host = document.createElement("div");
  host.style.cssText = "all:initial;position:fixed;right:18px;top:72px;z-index:2147483640";
  const root = host.attachShadow({ mode: "closed" });
  root.innerHTML = `
    <style>
      :host,*{box-sizing:border-box}
      .toggle,.panel{font:14px/1.5 Arial,sans-serif;color:#172721}
      .toggle,.panel{border:1px solid #cad9d1;box-shadow:0 6px 22px #14282022}
      .toggle{border-radius:22px;padding:8px 14px;background:#eff7f2;cursor:pointer;font-weight:bold}
      .panel{width:min(360px,calc(100vw - 36px));max-height:calc(100vh - 90px);overflow:auto;background:#fff;border-radius:14px;padding:14px}
      header,.line{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
      header{justify-content:space-between;margin-bottom:9px}
      h2{font-size:16px;margin:0}
      section{border-top:1px solid #e4ebe7;margin-top:12px;padding-top:10px}
      .hint,small{color:#4e6258;font-size:12px}
      label{display:block;margin-bottom:8px}
      button,select,a{font:inherit}
      button,select{cursor:pointer;border:1px solid #cad9d1;background:#f5f9f6;color:#172721;padding:5px 8px;border-radius:6px}
      button.primary{background:#186347;color:white;border-color:#186347;font-weight:bold}
      button:disabled,select:disabled{cursor:default;opacity:.55}
      a{color:#186347}
      p{margin:6px 0}
      .images{max-height:165px;overflow:auto;background:#eef4f0;border-radius:6px}
      .images:empty{display:none}
      img{display:block;width:100%;height:auto;margin:0 0 5px}
      output{display:block;overflow-wrap:anywhere;color:#16503c;margin-top:8px}
      output[data-error]{color:#8e3228}
      [hidden]{display:none!important}
    </style>
    <button class="toggle" type="button" aria-expanded="false">外贸订单助手</button>
    <aside class="panel" aria-label="外贸订单助手" hidden>
      <header><h2>外贸订单助手</h2><button data-close type="button" aria-label="收起">收起</button></header>
      <p data-chat class="hint"></p>
      <section>
        <label><input data-auto type="checkbox"> 新客户发来首条消息后，自动逐条发送 7 段</label>
        <small data-welcome-status></small>
      </section>
      <section>
        <div class="line"><strong>订单确认</strong><button data-admin type="button">后台账号设置</button></div>
        <label><input data-auto-order type="checkbox"> 自动下载、生成确认图并回复客户</label>
        <p data-order class="hint">等待客户发送网站生成的订单消息。</p>
        <button data-retry type="button" hidden>重新获取订单</button>
        <div data-preview hidden>
          <label>送货国家 <select data-country aria-label="送货国家">
            <option value="">选择或确认送货国家</option>
            <option value="France">France</option>
            <option value="Belgium">Belgium</option>
            <option value="Europe">Europe</option>
            <option value="United States">United States</option>
            <option value="omit">已核对，回复省略国家</option>
          </select></label>
          <p data-amount></p>
          <p data-archive class="hint" hidden></p>
          <div data-images class="images"></div>
          <p data-reply class="hint"></p>
          <div class="line">
            <button class="primary" data-send type="button">发送确认图及两条回复</button>
            <button class="primary" data-text-only type="button" hidden>图片已发齐，只补发文字</button>
            <button data-save type="button">保存确认图</button>
            <button data-copy type="button">复制回复</button>
          </div>
        </div>
        <button data-reconcile type="button" hidden>上一条已发出</button>
        <button data-retry-send type="button" hidden>上一条未发出</button>
      </section>
      <output aria-live="polite"></output>
    </aside>`;
  document.documentElement.append(host);

  const find = (selector) => root.querySelector(selector);
  const toggle = find(".toggle");
  const panel = find(".panel");
  const country = find("[data-country]");
  const output = find("output");
  const auto = find("[data-auto]");
  const autoOrderInput = find("[data-auto-order]");
  auto.checked = autoWelcome;
  autoOrderInput.checked = autoOrder;

  function openPanel(open) {
    toggle.hidden = open;
    toggle.setAttribute("aria-expanded", String(open));
    panel.hidden = !open;
  }

  function status(message = "", error = false) {
    output.textContent = message;
    output.toggleAttribute("data-error", error);
  }

  function hasPhotoAfterOrder() {
    return messagesAfterOrder.some((message) => message.outgoing && WhatsAppPage.isPhotoMessage(message));
  }

  function hasTextReplyAfterOrder(total) {
    return messagesAfterOrder.some((message) => WhatsAppPage.hasOrderTotal(message, total)) &&
      messagesAfterOrder.some((message) => WhatsAppPage.matchesSentText(message, OrderAssistant.reply(0, "")[1], true));
  }

  function render() {
    find("[data-chat]").textContent = chat
      ? ["当前一对一聊天", chat.title].filter(Boolean).join(" · ")
      : WhatsAppPage.diagnostic();
    find("[data-welcome-status]").textContent = !autoWelcome ? "自动接待已暂停。" :
      welcomeStatus || "正在监听左侧未读会话。";
    const foundReply = hasPhotoAfterOrder() && hasTextReplyAfterOrder(ready?.total);
    const orderLabel = progress.order?.conflict ? " · 已由另一会话处理" :
      progress.order?.complete ? " · 已发送" : foundReply ? " · 聊天中已有图文回复" : "";
    const phase = fetching?.orderNo === detected ? OrderAssistant.stageLabel[fetching.stage] : "";
    const recovering = retry?.orderNo === detected;
    find("[data-order]").textContent = detected
      ? (phase ? `${phase} · ${detected}` : detected + orderLabel)
      : "等待客户发送网站生成的订单消息。";
    find("[data-retry]").hidden = !detected || !!fetching || Boolean(progress.order?.conflict ||
      ((ready || progress.order?.complete) && !ready?.archiveError));
    find("[data-retry]").textContent = recovering ? "立即重试" : "重新获取订单";
    find("[data-preview]").hidden = !ready;
    const pending = Boolean(progress.order?.pending);
    find("[data-reconcile]").hidden = !pending || busy;
    find("[data-retry-send]").hidden = !pending || busy;
    if (!ready) return;
    const selection = country.value;
    const conflict = selection && selection !== "omit" &&
      ((selection === "United States") !== (ready.region === "United States"));
    const replies = OrderAssistant.reply(ready.total, selection === "omit" ? "" : selection);
    find("[data-amount]").textContent = `Excel 合计 ${OrderAssistant.usd(ready.total)} · 运费 ${OrderAssistant.usd(ready.shipping)} · ${ready.region}`;
    find("[data-archive]").hidden = !ready.archiveError;
    find("[data-archive]").textContent = ready.archiveError ? `原始 Excel 未确认已保存 · ${ready.archiveError}` : "";
    find("[data-reply]").textContent = conflict ? "所选国家与 Excel 的运费地区不一致，请核对订单。" : replies.join(" ");
    find("[data-send]").textContent = progress.order?.complete ? "已发送" :
      progress.order?.done ? "继续发送剩余内容" : "发送确认图及两条回复";
    const existingPhoto = hasPhotoAfterOrder() && !progress.order?.done && !progress.order?.complete;
    const disabled = busy || !selection || Boolean(conflict) || pending || Boolean(progress.order?.complete) || foundReply;
    find("[data-send]").hidden = existingPhoto;
    find("[data-send]").disabled = disabled || existingPhoto;
    find("[data-text-only]").hidden = !existingPhoto || foundReply;
    find("[data-text-only]").disabled = disabled || !existingPhoto;
    find("[data-copy]").disabled = !selection || Boolean(conflict);
    country.disabled = busy || Boolean(progress.order?.done || progress.order?.pending);
  }

  async function storageKey(target, kind, orderNo = "") {
    const input = new TextEncoder().encode(`${target.id}|${kind}|${orderNo}`);
    const hash = await crypto.subtle.digest("SHA-256", input);
    return "progress:" + Array.from(new Uint8Array(hash), (value) => value.toString(16).padStart(2, "0")).join("");
  }

  async function getProgress(key) {
    return (await chrome.storage.local.get(key))[key] || { done: 0 };
  }

  async function orderKeys(target, orderNo) {
    const owner = await storageKey({ id: orderNo }, "order-recipient");
    const ids = new Set([target.id, ...target.aliases]);
    const aliases = await Promise.all([...ids].map((id) => storageKey({ id }, "order", orderNo)));
    const claim = (await chrome.storage.local.get(owner))[owner];
    const conflict = claim && !claim.aliases.some((alias) => aliases.includes(alias));
    return { owner, aliases: [...new Set([...(claim?.aliases || []), ...aliases])], key: claim?.key || aliases[0], conflict };
  }

  async function refreshProgress() {
    const version = ++ledgerVersion;
    if (!chat) return;
    const target = chat;
    const order = detected;
    const [welcome, orderProgress] = await Promise.all([
      storageKey(target, "welcome").then(getProgress),
      order ? orderKeys(target, order).then((entry) =>
        entry.conflict ? { conflict: true } : getProgress(entry.key)) : null,
    ]);
    if (version !== ledgerVersion || !WhatsAppPage.sameChat(target, chat) || detected !== order) return;
    progress = { welcome, order: orderProgress };
    if (ready && orderProgress?.destination) country.value = orderProgress.destination;
    render();
  }

  function setPreview(order, target) {
    ready = order;
    const guess = order.region === "United States" ? order.region :
      OrderAssistant.countryFor(target.phone) || order.region;
    country.value = progress.order?.destination || guess;
    const images = order.images.map((source, index) => {
      const image = document.createElement("img");
      image.src = source;
      image.alt = `订单确认图，第 ${index + 1} 页`;
      return image;
    });
    find("[data-images]").replaceChildren(...images);
  }

  async function prepare(target, orderNo, attempt = 0) {
    if (fetching || !WhatsAppPage.sameChat(target, chat)) return;
    const job = { orderNo, requestId: crypto.randomUUID(), stage: "connect" };
    fetching = job;
    retry = null;
    attempted = orderNo;
    status();
    render();
    try {
      if ((await orderKeys(target, orderNo)).conflict) {
        throw new Error("这笔订单已有处理记录，记录属于另一个 WhatsApp 会话。");
      }
      const request = chrome.runtime.sendMessage({ type: "read-order", orderNo, requestId: job.requestId })
        .catch((error) => {
          throw Object.assign(new Error("Chrome 扩展后台暂时无法响应。", { cause: error }), { retryable: true });
        });
      const response = await OrderAssistant.deadline(request, 120000, "订单处理等待超时。");
      if (!response?.ok) {
        throw Object.assign(new Error(response?.error || "扩展后台暂时无法读取订单。"), {
          retryable: response?.retryable ?? true,
        });
      }
      if (!WhatsAppPage.sameChat(target, chat) || detected !== orderNo) return;
      setPreview(response.order, target);
      if (!autoOrder || hasPhotoAfterOrder()) openPanel(true);
      status(response.order.archiveError ? "确认图已生成，原始 Excel 未确认已保存。" : "Excel 已交给 Chrome 下载，确认图已生成。",
        Boolean(response.order.archiveError));
    } catch (error) {
      if (WhatsAppPage.sameChat(target, chat) && detected === orderNo) {
        openPanel(true);
        if (error.retryable && attempt < retryDelays.length) {
          retry = { orderNo, attempt: attempt + 1, due: Date.now() + retryDelays[attempt] };
          status(navigator.onLine ? `${error.message}将自动重试（${retry.attempt}/${retryDelays.length}）。` :
            "Chrome 当前离线。网络恢复后将自动重试。", true);
        } else {
          status(error.message, true);
        }
      }
    } finally {
      fetching = null;
      render();
      schedule();
    }
  }

  async function sendSequence(kind, unread = 0, automatic = false, textOnly = false) {
    if (busy || !chat) return;
    const welcome = kind === "welcome";
    const enabled = () => welcome ? autoWelcome : !automatic || autoOrder;
    const target = chat;
    const order = ready;
    const selection = country.value;
    const priorMessages = messagesAfterOrder.slice();
    if (kind === "order" && (!order || find(textOnly ? "[data-text-only]" : "[data-send]").disabled)) return;
    if (progress[kind]?.pending) return;
    busy = true;
    if (welcome) welcomeStatus = "正在确认新客户聊天…";
    render();
    status();
    try {
      const chatLock = welcome ? await storageKey(target, "sending") : `bebeauty-order-${order.orderNo}`;
      await navigator.locks.request(chatLock, { ifAvailable: true, mode: "exclusive" }, async (lock) => {
        if (!lock) throw new Error("同一聊天的发送正在另一个标签页进行。");
        if (welcome && (!enabled() || !WhatsAppPage.sameChat(target) ||
          !WhatsAppPage.firstContact(WhatsAppPage.snapshot(), unread))) return;
        if (!enabled() || !WhatsAppPage.sameChat(target)) return;
        const ownership = welcome ? null : await orderKeys(target, order.orderNo);
        if (ownership?.conflict) throw new Error("这笔订单已有处理记录，记录属于另一个 WhatsApp 会话。");
        const key = ownership ? ownership.key : await storageKey(target, "welcome");
        const record = await getProgress(key);
        if (record.pending || record.complete) return;
        const texts = kind === "welcome"
          ? OrderAssistant.welcome
          : OrderAssistant.reply(order.total, selection === "omit" ? "" : selection);
        const images = kind === "order" ? order.images : [];
        const count = texts.length + images.length;
        const save = async (updates, claim = false) => {
          Object.assign(record, updates);
          const changes = { [key]: record };
          if (claim && ownership) changes[ownership.owner] = { key, aliases: ownership.aliases };
          await chrome.storage.local.set(changes);
          if (WhatsAppPage.sameChat(target, chat) && (kind === "welcome" || detected === order.orderNo)) {
            progress[kind] = { ...record };
            render();
          }
        };
        if (textOnly && record.done < images.length) {
          await save({ done: images.length, count, destination: selection }, true);
        }
        for (let step = record.done; step < count; step++) {
          if (!enabled()) break;
          if (textOnly && priorMessages.some((message) => step === images.length
            ? WhatsAppPage.hasOrderTotal(message, order.total)
            : WhatsAppPage.matchesSentText(message, texts[step - images.length], true))) {
            await save({ done: step + 1, pending: false, complete: step + 1 === count });
            continue;
          }
          const beforeClick = async () => {
            if (!enabled()) return false;
            await save({ pending: true, count, ...(kind === "order" ? { destination: selection } : {}) }, true);
            return enabled();
          };
          const sent = step < images.length
            ? await WhatsAppPage.sendImage(target, images[step], fileName(order, step), beforeClick, automatic)
            : await WhatsAppPage.sendText(target, texts[step - images.length], beforeClick, welcome || automatic);
          if (!sent) {
            await save({ pending: false });
            break;
          }
          await save({ done: step + 1, pending: false, complete: step + 1 === count });
          if (welcome) {
            welcomeStatus = `已逐条发出 ${step + 1} / 7 段`;
            render();
          }
        }
      });
      if (WhatsAppPage.sameChat(target, chat) && progress[kind]?.complete) status("已在当前聊天确认所有消息已发出。");
    } catch (error) {
      if (welcome) welcomeStatus = error.message;
      if (WhatsAppPage.sameChat(target, chat)) {
        if (!welcome) openPanel(true);
        status(error.message, true);
      }
    } finally {
      busy = false;
      render();
      schedule();
    }
  }

  async function reconcile(sent) {
    const target = chat;
    const kind = "order";
    const orderNo = detected;
    if (!target || busy || !progress[kind]?.pending) return;
    const ownership = await orderKeys(target, orderNo);
    if (ownership.conflict) return;
    const { key } = ownership;
    const chatLock = `bebeauty-order-${orderNo}`;
    await navigator.locks.request(chatLock, { ifAvailable: true }, async (lock) => {
      if (!lock || !WhatsAppPage.sameChat(target, chat) || (kind === "order" && detected !== orderNo)) return;
      const record = await getProgress(key);
      if (!record.pending) return;
      const done = record.done + (sent ? 1 : 0);
      await chrome.storage.local.set({ [key]: { ...record, done, complete: done === record.count, pending: false } });
      await refreshProgress();
      orderAutoAttempt = "";
      schedule();
      status("发送记录已更新。可以继续剩余步骤。");
    });
  }

  function fileName(order, index) {
    return `order-${order.orderNo}-${index + 1}.png`;
  }

  function saveImages() {
    if (!ready || !chat || !WhatsAppPage.sameChat(chat)) return;
    for (const [index, image] of ready.images.entries()) {
      const link = document.createElement("a");
      link.href = image;
      link.download = fileName(ready, index);
      link.click();
    }
    status("已请求 Chrome 保存确认图。");
  }

  async function copy(text) {
    try {
      await navigator.clipboard.writeText(text);
      status("已复制。");
    } catch {
      status("剪贴板不可用，请检查 Chrome 权限。", true);
    }
  }

  toggle.addEventListener("click", () => openPanel(true));
  find("[data-close]").addEventListener("click", () => openPanel(false));
  country.addEventListener("change", render);
  auto.addEventListener("change", async () => {
    autoWelcome = auto.checked;
    await chrome.storage.local.set({ autoWelcome });
    schedule();
  });
  autoOrderInput.addEventListener("change", async () => {
    autoOrder = autoOrderInput.checked;
    orderAutoAttempt = "";
    await chrome.storage.local.set({ autoOrder });
    schedule();
  });
  find("[data-admin]").addEventListener("click", () => chrome.runtime.sendMessage({ type: "open-admin-settings" }));
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "local") return;
    if (changes.autoWelcome) {
      auto.checked = autoWelcome = changes.autoWelcome.newValue ?? true;
      schedule();
    }
    if (changes.autoOrder) {
      autoOrderInput.checked = autoOrder = changes.autoOrder.newValue ?? true;
      schedule();
    }
    if (changes.adminAccountRevision && !ready && !fetching) {
      attempted = "";
      retry = null;
      schedule();
    }
    if (Object.keys(changes).some((key) => key.startsWith("progress:"))) refreshProgress();
  });
  find("[data-retry]").addEventListener("click", () => {
    orderAutoAttempt = "";
    if (chat && detected) void prepare(chat, detected);
  });
  find("[data-send]").addEventListener("click", (event) => {
    if (event.isTrusted) sendSequence("order");
  });
  find("[data-text-only]").addEventListener("click", (event) => {
    if (event.isTrusted) sendSequence("order", 0, false, true);
  });
  find("[data-save]").addEventListener("click", saveImages);
  find("[data-copy]").addEventListener("click", () => ready && copy(
    OrderAssistant.reply(ready.total, country.value === "omit" ? "" : country.value).join("\n\n")));
  find("[data-reconcile]").addEventListener("click", () => reconcile(true));
  find("[data-retry-send]").addEventListener("click", () => reconcile(false));
  chrome.runtime.onMessage.addListener((message) => {
    if (message.type === "show-panel") openPanel(true);
    if (message.type === "order-stage" && fetching && message.requestId === fetching.requestId &&
        message.orderNo === fetching.orderNo && Object.hasOwn(OrderAssistant.stageLabel, message.stage)) {
      fetching.stage = message.stage;
      render();
    }
  });

  async function updateChat(current, unread = 0) {
    if (!current) {
      if (chat) {
        chat = null;
        ready = null;
        progress = {};
        messagesAfterOrder = [];
        detected = attempted = "";
        retry = null;
        orderAutoAttempt = "";
        find("[data-images]").replaceChildren();
      }
      render();
      return false;
    }
    const changed = !chat || !WhatsAppPage.sameChat(chat, current);
    chat = current;
    if (changed) {
      ready = null;
      detected = attempted = "";
      retry = null;
      orderAutoAttempt = "";
      progress = {};
      find("[data-images]").replaceChildren();
      status();
    }
    if (unread) {
      for (const message of current.thread.slice(0, Math.max(0, current.thread.length - unread))) {
        if (WhatsAppPage.orderIn(message)) earlierOrderMessages.add(message.id);
      }
    }
    const orderIndex = current.thread.findLastIndex((message) =>
      !earlierOrderMessages.has(message.id) && WhatsAppPage.orderIn(message));
    const number = orderIndex < 0 ? "" : WhatsAppPage.orderIn(current.thread[orderIndex]);
    messagesAfterOrder = orderIndex < 0 ? [] : current.thread.slice(orderIndex + 1);
    const replied = messagesAfterOrder.some((message) => message.outgoing && WhatsAppPage.orderReference(message) !== number);
    if (number && number !== detected) {
      detected = number;
      attempted = "";
      retry = null;
      orderAutoAttempt = "";
      ready = null;
      find("[data-images]").replaceChildren();
      await refreshProgress();
    } else if (changed) {
      await refreshProgress();
    }
    render();
    return replied;
  }

  function observeUnread() {
    if (!autoWelcome && !autoOrder) {
      unreadState.clear();
      return;
    }
    const rows = WhatsAppPage.unreadChats();
    if (!rows) return;
    for (const row of rows) {
      const previous = unreadState.get(row.key);
      if (row.count && !row.outgoing && !row.group &&
          (!previous || row.count !== previous.count || row.revision !== previous.revision)) {
        unreadQueue.set(row.key, row);
      }
      if (!row.count) unreadQueue.delete(row.key);
      unreadState.set(row.key, { count: row.count, revision: row.revision });
    }
  }

  function sweepUnread() {
    if (busy || fetching || retry || WhatsAppPage.draftOccupied() || WhatsAppPage.searchActive()) return;
    if (unreadSweep && !WhatsAppPage.unreadSweepActive(unreadSweep)) {
      unreadSweep = null;
    }
    if (unreadSweep) {
      if ((autoWelcome || autoOrder) && (unreadQueue.size || WhatsAppPage.nextUnreadPage())) return;
      WhatsAppPage.finishUnreadSweep(unreadSweep);
      unreadSweep = null;
      return;
    }
    if ((!autoWelcome && !autoOrder) || unreadQueue.size || Date.now() < nextSweepAt) return;
    nextSweepAt = Date.now() + 30000;
    unreadSweep = WhatsAppPage.startUnreadSweep();
  }

  async function autoReply() {
    if (!autoWelcome && !autoOrder) {
      unreadQueue.clear();
      activeArrival = null;
      return;
    }
    if (busy || fetching || retry || WhatsAppPage.draftOccupied() || WhatsAppPage.searchActive() ||
        (!activeArrival && !unreadQueue.size)) return;
    await navigator.locks.request("bebeauty-welcome-queue", { ifAvailable: true }, async (lock) => {
      if (!lock || (!autoWelcome && !autoOrder) || busy || fetching || retry || WhatsAppPage.draftOccupied() ||
          WhatsAppPage.searchActive()) return;
      if (autoWelcome && activeArrival) {
        const target = activeArrival;
        activeArrival = null;
        if (WhatsAppPage.sameChat(target, chat) && WhatsAppPage.firstContact(chat) && !progress.welcome?.done) {
          await sendSequence("welcome");
          return;
        }
      }
      const next = unreadQueue.entries().next();
      if (next.done) return;
      const [key, candidate] = next.value;
      unreadQueue.delete(key);
      const opened = await WhatsAppPage.openUnread(candidate);
      if (!opened || (!autoWelcome && !autoOrder) || !WhatsAppPage.sameChat(opened.chat)) return;
      const replied = await updateChat(opened.chat, opened.count);
      if (detected && autoOrder && !replied && !progress.order?.complete && !progress.order?.conflict) {
        await prepare(opened.chat, detected);
        await sendPreparedOrder();
      } else if (autoWelcome && !progress.welcome?.done && WhatsAppPage.firstContact(opened.chat, opened.count)) {
        await sendSequence("welcome", opened.count);
      }
    });
  }

  async function sendPreparedOrder() {
    if (!chat || !autoOrder || !ready || orderAutoAttempt === ready.orderNo || busy ||
        find("[data-send]").disabled || WhatsAppPage.draftOccupied()) return;
    orderAutoAttempt = ready.orderNo;
    await sendSequence("order", 0, true);
  }

  async function scan() {
    observeUnread();
    const current = WhatsAppPage.snapshot();
    const main = document.querySelector("#main");
    if (autoWelcome && current && main === observedMain &&
        (!chat || (!chat.thread.length && WhatsAppPage.sameChat(chat, current))) &&
        WhatsAppPage.firstContact(current)) activeArrival = current;
    observedMain = main;
    const replied = await updateChat(current);
    const resumed = progress.order?.done || progress.order?.pending;
    const missingTextReply = hasPhotoAfterOrder() && !hasTextReplyAfterOrder();
    const retryReady = retry?.orderNo === detected && navigator.onLine && Date.now() >= retry.due;
    if (current && !busy &&
      detected && !fetching && !progress.order?.complete && !progress.order?.conflict &&
      (retryReady || (!attempted && (!replied || resumed || missingTextReply)))) {
      void prepare(current, detected, retryReady ? retry.attempt : 0);
    }
    await sendPreparedOrder();
    await autoReply();
    sweepUnread();
  }

  let timer;
  let scanning = false;
  function schedule() {
    if (timer || scanning) return;
    timer = setTimeout(async () => {
      timer = undefined;
      scanning = true;
      try {
        await scan();
      } catch (error) {
        status(error.message, true);
      } finally {
        scanning = false;
      }
    }, 250);
  }

  new MutationObserver(schedule).observe(document.body, {
    childList: true, subtree: true, characterData: true,
    attributes: true, attributeFilter: ["aria-label", "aria-pressed", "aria-selected", "title", "data-id"],
  });
  setInterval(schedule, 1800);
  window.addEventListener("online", () => {
    if (retry) retry.due = Date.now();
    schedule();
  });
  document.addEventListener("visibilitychange", schedule);
  render();
  schedule();
})();
