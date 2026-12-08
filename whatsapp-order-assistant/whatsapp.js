"use strict";

const WhatsAppPage = (() => {
  const remoteId = /^(?:true|false)_([^_]+@[^_]+)_/;
  const directId = /^\d+@(?:c\.us|s\.whatsapp\.net|lid)$/;
  const textSelector = ".selectable-text, [data-testid='msg-text']";
  const composerSelector = "[data-testid='conversation-compose-box-input'][contenteditable='true'], [contenteditable='true'][role='textbox'], [contenteditable='true'][data-tab]";
  const contactInfo = /^(?:contact info(?:rmation)?|联系人信息|聯絡人資訊|聯絡人資料|infos du contact|info(?:rmación)? del contacto|dados do contato|kontaktinfo|info contatto)$/i;
  const sendLabels = ["Send", "发送", "傳送", "传送", "Enviar", "Envoyer", "Senden", "Invia"];
  const sendOnePhoto = /^(?:(?:发送|傳送|传送)\s*1\s*(?:项所选内容|項所選內容|個選取的項目)|Send\s+1\s+(?:selected\s+)?items?|Enviar\s+1\s+elemento(?:\s+seleccionado)?|Envoyer\s+1\s+élément(?:\s+sélectionné)?)$/i;
  const sendIcon = ['[data-icon="send"]', '[data-icon="ic-send"]', '[data-icon="ic-send-filled"]',
    '[data-icon="wds-ic-send-filled"]', '[data-testid="send"]', '[data-testid="media-send"]',
    ...sendLabels.flatMap((label) => [`button[aria-label="${label}"]`, `[role="button"][aria-label="${label}"]`])].join(",");
  const photoMenu = /^(?:photos? (?:and|&) videos?|照片和视频|照片和影片|相片和影片|相片和视频|photos et vidéos|fotos y videos|fotos e vídeos|fotos und videos|foto e video)$/i;
  const attachButton = "button[aria-label='Attach'], button[aria-label='附加'], button[aria-label='添加附件'], [data-testid='attach-menu-plus'], [data-icon='ic-attach-file'], [data-icon='plus-rounded'], [data-icon='wds-ic-plus']";
  const mediaDialog = "[role='dialog'], [data-testid='media-editor'], [data-testid='media-editor-container'], [data-testid='media-preview']";
  const previewMedia = "img[src^='blob:'], img[src^='data:image/'], [data-testid='media-preview'] img, canvas";
  const quoted = "[data-testid*='quoted'], [data-testid='reply-message'], [aria-label^='Quoted message'], [aria-label^='引用的消息'], [aria-label^='引用消息']";
  const sidebarRows = "[data-testid='cell-frame-container'], [role='row'], [role='listitem'], [role='option']";
  const unreadBadge = "[data-testid='icon-unread-count'], [data-testid='unread-count'], [aria-label]";
  const unreadLabel = /\bunread messages?\b|未[读讀](?:消息|訊息)|messages? non lus?|mensajes? sin leer|ungelesene nachricht(?:en)?|mensage(?:m|ns) n[aã]o lidas?/i;
  const unreadFilterName = /^(?:unread|未[读讀]|non lus|no leídos|ungelesen|não lidas|non letti)$/i;
  const allFilterName = /^(?:all|所有|全部|tous|todos|alle|tutte)$/i;
  const filtersSelector = "button[aria-pressed], [role='button'][aria-pressed], [role='tab'][aria-selected]";
  let navigation = 0;
  let filterSelection = 0;
  document.addEventListener("click", (event) => {
    if (event.target.closest?.("#pane-side, [data-testid='chat-list']")) navigation++;
    if (event.isTrusted && event.target.closest?.(filtersSelector)?.closest("#side")) {
      filterSelection++;
    }
  }, true);

  function visible(element) {
    return element?.isConnected && element.getClientRects().length > 0 &&
      getComputedStyle(element).visibility === "visible";
  }

  function messages(main) {
    const selector = "[data-id^='true_'], [data-id^='false_'], [data-message-id^='true_'], [data-message-id^='false_']";
    const wrappers = [...main.querySelectorAll(selector)].filter((node) =>
      !node.parentElement.closest(selector) && !node.closest(quoted));
    if (wrappers.length) {
      return [...new Map(wrappers.map((wrapper) => {
        const id = wrapper.getAttribute("data-id") || wrapper.getAttribute("data-message-id");
        const outgoing = id.startsWith("true_");
        const direction = outgoing ? ".message-out" : ".message-in";
        const element = wrapper.querySelector(direction) || wrapper;
        return [id, { element, id, outgoing }];
      })).values()];
    }
    const legacy = [...main.querySelectorAll(".message-in, .message-out")].map((element) => {
      const wrapper = element.closest("[data-id]") || element.querySelector("[data-id]");
      const id = wrapper?.getAttribute("data-id") || "";
      return { element, id, outgoing: element.classList.contains("message-out") };
    });
    if (legacy.length) return legacy;
    const thread = [];
    for (const element of main.querySelectorAll("[data-testid='msg-container']")) {
      if (element.closest(quoted)) continue;
      const id = element.closest("[data-id], [data-testid^='conv-msg-']")?.getAttribute("data-id") ||
        element.closest("[data-testid^='conv-msg-']")?.getAttribute("data-testid");
      const alignment = getComputedStyle(element.parentElement).alignItems;
      if (!id || !["flow-start", "flow-end", "flex-start", "flex-end"].includes(alignment)) continue;
      thread.push({ element, id, outgoing: alignment.endsWith("-end") });
    }
    return thread;
  }

  function chatSurface() {
    const main = document.querySelector("#main") || document.querySelector("[data-testid='conversation-panel-wrapper']");
    return {
      main,
      header: main?.querySelector("header, [data-testid='conversation-header']"),
      footer: main?.querySelector("footer, [data-testid='conversation-compose-box']"),
    };
  }

  function identityForVisibleContact(header, footer) {
    const info = header.querySelector("[data-testid='conversation-info-header-button']");
    const label = info?.getAttribute("aria-label") || info?.getAttribute("title") || "";
    if (!contactInfo.test(label)) return null;
    const name = (info.getAttribute("aria-labelledby") || "").split(/\s+/)
      .map((id) => document.getElementById(id))
      .find((node) => node && node !== info && header.contains(node) && node.textContent.trim());
    const title = name?.textContent.trim();
    if (!title) return null;

    const selected = document.querySelectorAll("#pane-side [aria-selected='true'], [data-testid='chat-list'] [aria-selected='true']");
    const rows = [...new Set([...selected].map((node) => node.closest("[role='row']")).filter(Boolean))];
    const rowTitle = (row) => row.querySelector("[data-testid='cell-frame-title'] [title], [data-testid='cell-frame-title'], span[title]");
    const matchingRows = rows.filter((row) => {
      const node = rowTitle(row);
      return (node?.getAttribute("title") || node?.textContent || "").trim() === title;
    });
    const editor = footer.querySelector(composerSelector);
    const editorName = editor?.getAttribute("aria-label") || "";
    if (matchingRows.length !== 1 && (rows.length || !editorName.includes(title))) return null;
    return { id: "contact:" + title, title, phone: title, selection: matchingRows[0] || null };
  }

  function snapshot() {
    const { main, header, footer } = chatSurface();
    if (!header?.isConnected || !footer?.isConnected) return null;
    const thread = messages(main);
    const chats = [...new Set(thread.map((message) => remoteId.exec(message.id)?.[1]).filter(Boolean))];
    if (!chats.length) {
      const contact = identityForVisibleContact(header, footer);
      return contact ? { main, header, footer, thread, ...contact, aliases: [], navigation } : null;
    }
    if (chats.some((id) => !directId.test(id))) return null;
    const numbers = [...new Set(chats.filter((id) => !id.endsWith("@lid")).map((id) => id.split("@")[0]))];
    const lids = chats.filter((id) => id.endsWith("@lid"));
    if (numbers.length > 1 || lids.length > 1) return null;
    // WhatsApp can render the same direct conversation under both an @lid ID
    // and a phone JID in its message history.
    const id = numbers.length ? numbers[0] + "@c.us" : lids[0];
    const titleNode = header.querySelector("[data-testid='conversation-info-header-chat-title'], [title][dir], span[title]");
    const title = (titleNode?.getAttribute("title") || titleNode?.textContent || "").trim();
    const phone = numbers.length ? "+" + numbers[0] : title;
    return { main, header, footer, thread, id, aliases: chats, title, phone, navigation };
  }

  function sameChat(chat, current = snapshot()) {
    if (!current || current.main !== chat.main || current.header !== chat.header ||
        current.navigation !== chat.navigation) return false;
    if (chat.id.startsWith("contact:")) {
      if (current.id !== chat.id) return false;
      const sameSelection = current.selection === chat.selection;
      if (!sameSelection && chat.selection?.isConnected && current.selection?.isConnected) return false;
      return Boolean(sameSelection && chat.selection) || !chat.thread.length ||
        chat.thread.some((message) => current.thread.some((item) => item.id === message.id));
    }
    return current.id === chat.id || current.aliases.some((id) => chat.aliases.includes(id));
  }

  function diagnostic() {
    const { main, header, footer } = chatSurface();
    if (!main || !header || !footer) return "尚无打开的一对一聊天。";
    if (!footer.querySelector(composerSelector)) return "已找到聊天，但还没找到可用的消息输入框。";
    if (!messages(main).length) return "已找到聊天，正在等待可识别的消息气泡。";
    return "已找到消息气泡，但当前会话无法核实为一对一联系人。";
  }

  function textParts(message) {
    const nodes = [...message.element.querySelectorAll(textSelector)].filter((node) => !node.closest(quoted));
    return nodes.filter((node) => !nodes.some((other) => other !== node && other.contains(node)))
      .map((node) => node.innerText || node.textContent || "");
  }

  function orderReference(message) {
    const parts = textParts(message);
    if (parts.length) return OrderAssistant.findOrder(parts.join(" ")) || OrderAssistant.findOrder(parts.join("\n"));
    const body = message.element.cloneNode(true);
    body.querySelectorAll(quoted + ", [data-testid='msg-meta'], [hidden], [aria-hidden='true']").forEach((node) => node.remove());
    return OrderAssistant.findOrder(body.textContent || "");
  }

  function orderIn(message) {
    return message.outgoing ? "" : orderReference(message);
  }

  function unreadCount(element) {
    const label = element.getAttribute("aria-label") || "";
    const testId = element.getAttribute("data-testid") || "";
    if (!testId.includes("unread") && !unreadLabel.test(label)) return 0;
    const text = element.textContent.trim();
    const count = label.match(/\d+/)?.[0] || (unreadLabel.test(text) ? text.match(/\d+/)?.[0] : text);
    return /^\d+$/.test(count) ? Number(count) : 0;
  }

  function sidebar() {
    return document.querySelector("#pane-side, [data-testid='chat-list']");
  }

  function unreadChats() {
    const list = sidebar();
    if (!visible(list)) return null;
    const chatRows = list.querySelectorAll("[role='row'][data-testid^='list-item-']");
    const rows = chatRows.length ? [...chatRows] :
      [...list.querySelectorAll(sidebarRows)].filter((row) => !row.querySelector(sidebarRows));
    const chats = rows.filter(visible).map((row) => {
      const titleNode = row.querySelector("[data-testid='cell-frame-title'] [title], [data-testid='cell-frame-title'], span[title]");
      const title = (titleNode?.getAttribute("title") || titleNode?.textContent || "").trim();
      const rawId = row.closest("[data-id]")?.getAttribute("data-id") || "";
      const id = /^(\d+@(?:c\.us|s\.whatsapp\.net|lid))$/.exec(rawId)?.[1] || "";
      const count = Math.max(unreadCount(row), 0, ...Array.from(row.querySelectorAll(unreadBadge), unreadCount));
      const outgoing = row.querySelector("[data-icon='msg-check'], [data-icon='msg-dblcheck'], [data-icon='msg-time']");
      const group = rawId.endsWith("@g.us") ||
        /\bgroup chat\b|群组聊天|群組聊天/i.test(row.getAttribute("aria-label") || "") ||
        row.querySelector("[data-icon='default-group'], [data-icon='wds-ic-group-filled']");
      const revision = row.textContent.trim();
      return { row, titleNode, title, id, count, revision, outgoing, group, key: id || title };
    }).filter((candidate) => candidate.title);
    return chats.filter((candidate) => candidate.id ||
      chats.filter((chat) => chat.title === candidate.title).length === 1);
  }

  function searchActive() {
    const side = document.querySelector("#side");
    if (!side) return false;
    return [...side.querySelectorAll("input[type='search'], [role='searchbox'], [contenteditable='true'][role='textbox']")]
      .some((field) => visible(field) && ((field.value || field.textContent).trim() || field === document.activeElement));
  }

  function chatFilters() {
    const side = document.querySelector("#side");
    const candidates = [...(side?.querySelectorAll(filtersSelector) || [])].filter(visible);
    const label = (button) => (button.getAttribute("aria-label") || button.textContent || "").trim();
    return {
      all: candidates.find((button) => allFilterName.test(label(button))),
      unread: candidates.find((button) => unreadFilterName.test(label(button))),
    };
  }

  function filterActive(button) {
    return button?.getAttribute("aria-pressed") === "true" || button?.getAttribute("aria-selected") === "true";
  }

  function startUnreadSweep() {
    const { all, unread } = chatFilters();
    if (!unread || searchActive()) return null;
    if (filterActive(unread)) return { selection: filterSelection, restoreAll: false };
    if (!filterActive(all)) return null;
    unread.click();
    return { selection: filterSelection, restoreAll: true };
  }

  function unreadSweepActive(sweep) {
    return sweep.selection === filterSelection && filterActive(chatFilters().unread) && !searchActive();
  }

  function finishUnreadSweep(sweep) {
    if (sweep.restoreAll && unreadSweepActive(sweep)) chatFilters().all?.click();
  }

  function nextUnreadPage() {
    const list = sidebar();
    const row = list?.querySelector("[role='row'], [data-testid='cell-frame-container']");
    for (let scroller = row?.parentElement; scroller && list.contains(scroller); scroller = scroller.parentElement) {
      if (!/auto|scroll/.test(getComputedStyle(scroller).overflowY) ||
          scroller.scrollHeight <= scroller.scrollTop + scroller.clientHeight + 2) continue;
      scroller.scrollTop += Math.max(1, scroller.clientHeight * 0.8);
      return true;
    }
    return false;
  }

  function matchesCandidate(candidate, chat) {
    if (!chat) return false;
    if (candidate.id && chat.aliases.length) return chat.id === candidate.id || chat.aliases.includes(candidate.id);
    const normalizedTitle = (title) => /^\+[\d\s()-]+$/.test(title) ? title.replace(/[^+\d]/g, "") : title;
    return normalizedTitle(chat.title) === normalizedTitle(candidate.title);
  }

  function draftOccupied() {
    const input = document.querySelector("#main footer [contenteditable='true']");
    return Boolean(input && (input.textContent.trim() || input.querySelector("img")));
  }

  async function openUnread(candidate) {
    const current = (unreadChats() || []).find((row) => row.key === candidate.key &&
      row.count && !row.outgoing && !row.group);
    if (!current || draftOccupied() || searchActive()) return null;
    const before = snapshot();
    if (matchesCandidate(current, before)) return { chat: before, count: current.count };
    const expectedNavigation = navigation + 1;
    (current.titleNode || current.row).click();
    const deadline = performance.now() + 7000;
    let stableId = "";
    let stableSince = 0;
    while (performance.now() < deadline && navigation === expectedNavigation) {
      const chat = snapshot();
      if (matchesCandidate(current, chat)) {
        const threadId = chat.thread.map((message) => message.id).join("|");
        if (threadId !== stableId) {
          stableId = threadId;
          stableSince = performance.now();
        } else if (threadId && performance.now() - stableSince >= 550) {
          return { chat, count: current.count };
        }
      }
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    return null;
  }

  function firstContact(chat, unread = 0) {
    if (!chat?.thread.length || chat.thread.some((message) => message.outgoing || orderIn(message))) return false;
    // A sidebar count covering every loaded message also works when WhatsApp
    // omits the encryption notice in a new conversation.
    if (unread && chat.thread.length !== unread) return false;
    if (unread && !historyCanLoad(chat)) return true;
    return [...chat.main.querySelectorAll("[data-icon*='lock-small'], [data-testid='e2e-notification']")]
      .some((node) => Boolean(node.compareDocumentPosition(chat.thread[0].element) & Node.DOCUMENT_POSITION_FOLLOWING) &&
        !node.closest(".message-in, .message-out"));
  }

  function historyCanLoad(chat) {
    for (let node = chat.thread[0]?.element.parentElement; node && node !== chat.main; node = node.parentElement) {
      if (/auto|scroll/.test(getComputedStyle(node).overflowY) && node.scrollHeight > node.clientHeight + 2) return true;
    }
    return false;
  }

  function composer(chat) {
    const inputs = [...chat.footer.querySelectorAll(composerSelector)]
      .filter(visible);
    if (inputs.length !== 1) throw new Error("找不到当前聊天的输入框。");
    const [input] = inputs;
    if (input.textContent.trim() || input.querySelector("img")) {
      throw new Error("聊天输入框里有草稿，请先发送或清空。");
    }
    return input;
  }

  function guard(chat, background = false, duringPreview = false) {
    if (background || document.visibilityState === "visible") {
      const current = snapshot();
      if (sameChat(chat, current)) return current;
      if (!current && duringPreview && navigation === chat.navigation && chatSurface().main === chat.main &&
          chat.thread.some((message) => message.element.isConnected && chat.main.contains(message.element))) return null;
    }
    throw new Error("当前聊天已切换，发送已暂停。");
  }

  function buttons(scope, media = false) {
    const matches = [...scope.querySelectorAll(sendIcon)]
      .map((icon) => icon.closest("button, [role='button']") || icon)
      .filter(visible);
    if (media) {
      matches.push(...[...scope.querySelectorAll("button[aria-label], [role='button'][aria-label]")].filter((button) =>
        visible(button) && sendOnePhoto.test(button.getAttribute("aria-label").trim())));
    }
    return [...new Set(matches)].filter((button) => !button.disabled && button.getAttribute("aria-disabled") !== "true");
  }

  async function until(check, chat, message, background = false, timeout = 6500, duringPreview = false) {
    const deadline = performance.now() + timeout;
    while (performance.now() < deadline) {
      guard(chat, background, duringPreview);
      const result = check();
      if (result) return result;
      await new Promise((resolve) => setTimeout(resolve, 80));
    }
    if (message) throw new Error(message);
    return null;
  }

  function detectOutgoing(chat, previous, match, background = false, media = false) {
    return until(() => messages(chat.main).find((message) =>
      message.outgoing && message.id && !previous.has(message.id) && match(message)),
    chat, "未能核实上一条消息是否已发出。请先查看聊天记录。", background, media ? 15000 : 6500, media);
  }

  const normalized = (text) => text.replace(/[\s\u200b\u200e\u200f\ufeff]+/g, " ").trim();

  function matchesSentText(message, text, combined = false) {
    if (!message.outgoing) return false;
    const expected = normalized(text);
    return textParts(message).some((part) => {
      const content = normalized(part);
      return content === expected || (combined && (content.startsWith(expected + " ") || content.endsWith(" " + expected)));
    });
  }

  function hasOrderTotal(message, total) {
    if (!message.outgoing) return false;
    return textParts(message).some((part) => {
      const amount = /^total (\$\d+\.\d{2}) including shipping cost by air(?:[.\s]|$)/i.exec(normalized(part))?.[1];
      return amount && (total === undefined || amount === OrderAssistant.usd(total));
    });
  }

  function isPhotoMessage(message) {
    const labels = [...message.element.querySelectorAll("[aria-label]")].map((node) => node.getAttribute("aria-label"));
    if (labels.some((label) => /贴图|貼圖|sticker/i.test(label))) return false;
    if (labels.some((label) => /^(?:打开图片|打开照片|開啟圖片|Open (?:image|photo)|Abrir imagen|Ouvrir l’image)$/i.test(label))) return true;
    return [...message.element.querySelectorAll("img")].some((img) =>
      /^(blob:|data:image\/)/.test(img.getAttribute("src") || "") && !img.closest(quoted) &&
      (img.clientWidth > 60 && img.clientHeight > 60));
  }

  async function sendText(chat, text, beforeClick, background = false) {
    const current = await until(() => {
      const conversation = snapshot();
      return conversation && [...conversation.footer.querySelectorAll(composerSelector)].some(visible) && conversation;
    }, chat, "等待 WhatsApp 恢复文字输入框超时。", background, 6500, true);
    const input = composer(current);
    const previous = new Set(messages(chat.main).map((message) => message.id));
    input.focus();
    if (!document.execCommand("insertText", false, text)) {
      throw new Error("WhatsApp 未接受文字草稿，自动发送已暂停。");
    }
    const send = await until(() => {
      const options = buttons(current.footer);
      return options.length === 1 && normalized(input.innerText) === normalized(text) && options[0];
    }, chat, "无法核对文字草稿或找到发送键，请查看当前输入框。", background);
    if ((await beforeClick()) === false) {
      if (sameChat(chat) && document.activeElement === input && normalized(input.innerText) === normalized(text)) {
        document.execCommand("undo");
      }
      return false;
    }
    guard(chat, background);
    if (!visible(send) || normalized(input.innerText) !== normalized(text)) {
      throw new Error("发送前草稿发生变化，请检查聊天。");
    }
    send.click();
    await detectOutgoing(chat, previous, (message) => matchesSentText(message, text), background);
    return true;
  }

  async function sendImage(chat, png, filename, beforeClick, background = false) {
    const current = guard(chat, background);
    const input = composer(current);
    const previous = new Set(messages(chat.main).map((message) => message.id));
    const preexisting = new Set(buttons(document, true));
    const existingMedia = new Set(document.querySelectorAll(previewMedia));
    const [metadata, base64] = png.split(",", 2);
    if (metadata !== "data:image/png;base64") throw new Error("订单确认图格式无效。");
    const bytes = Uint8Array.from(atob(base64), (character) => character.charCodeAt(0));
    const image = new File([bytes], filename, { type: "image/png" });
    const menuControl = current.footer.querySelector(attachButton);
    if (menuControl) {
      (menuControl.closest("button, [role='button']") || menuControl).click();
      const photos = await until(() => {
        const items = [...document.querySelectorAll("[role='menuitem']")].filter((item) =>
          visible(item) && photoMenu.test((item.getAttribute("aria-label") || item.textContent).trim()));
        return items.length === 1 && items[0];
      }, chat, "找不到 WhatsApp 的「照片和视频」入口。", background);
      const accepted = !photos.dispatchEvent(new CustomEvent("bebeauty-stage-order-photo", {
        bubbles: true, cancelable: true, detail: image,
      }));
      if (!accepted) throw new Error("「照片和视频」入口没有提供可用的照片选择器。");
    } else {
      const attachment = new DataTransfer();
      attachment.items.add(image);
      input.focus();
      input.dispatchEvent(new ClipboardEvent("paste", { clipboardData: attachment, bubbles: true, cancelable: true, composed: true }));
    }
    const previewButton = () => {
      const media = [...document.querySelectorAll(previewMedia)].filter((element) =>
        !existingMedia.has(element) && visible(element) &&
        !element.closest("[data-testid='msg-container'], .message-in, .message-out, #pane-side, header"));
      const options = buttons(document, true).filter((candidate) => {
        if (preexisting.has(candidate)) return false;
        const dialog = candidate.closest(mediaDialog);
        return dialog ? media.some((element) => dialog.contains(element)) :
          !current.footer.contains(candidate) && media.length > 0;
      });
      return options.length === 1 && options[0];
    };
    const send = await until(previewButton, chat, "WhatsApp 未显示可核对的照片预览，已暂停回复。", background, 10000, true);
    if ((await beforeClick()) === false) return false;
    guard(chat, background, true);
    if (previewButton() !== send) throw new Error("照片预览已变化，请查看聊天。");
    send.click();
    await detectOutgoing(chat, previous, isPhotoMessage, background, true);
    return true;
  }

  return {
    snapshot, sameChat, diagnostic, orderIn, orderReference, isPhotoMessage, matchesSentText, hasOrderTotal,
    unreadChats, openUnread, firstContact, draftOccupied, searchActive,
    startUnreadSweep, unreadSweepActive, finishUnreadSweep, nextUnreadPage, sendText, sendImage,
  };
})();
