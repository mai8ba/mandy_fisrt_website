"use strict";

const OrderAssistant = (() => {
  const origin = "https://bebeauty.top";
  const orderNumber = /^DL\d{14}[0-9A-F]{4}$/;
  const requestId = /^[0-9a-f-]{36}$/i;
  const stageLabel = Object.freeze({
    connect: "正在连接订单后台",
    login: "正在重新登录 BeBeauty 后台",
    download: "正在下载订单 Excel",
    read: "正在读取 Excel 和核对订单",
    render: "正在生成订单确认图",
    save: "正在保存原始 Excel",
  });
  const welcome = [
    'Dear friend, thanks for your kindly wait, due to the special situation here, we have updated our product list and ordering system here, please kindly check, you can order from our order system as below.\n\nhttps://bebeauty.top/\n\nplease kindly noted these items are copied items, not original.',
    'Ordering steps:\n1, add the items with qty and shade you want into the cart\n2,Click the "Create order& Contact Supplier". then your order will be generated and sent to me for final confirmation.\n3, After all details confriemd by both of us, we will create order and send you the payment link on alibaba',
    'USUALLY Goods will be sent out to forwarder within 5 working days after payment received, then you can get the parcel within 12-15 days after the forwarder sent out.',
    'shipping cost is depending on the weight of the items you order, weight higher, shipping cost higher, but shipping cost is more cost effective if you buy in bulk.',
    'you can add the items you want to buy into the cart, then there will be relative shipping cost for your reference.',
    'if there is items broken during transportation, we will send the replacement with your next order or refund the cost of the broken items to you. dear friend.',
    'Since these are copied items, we do not assure all the barcodes can be scanned to srphora system, please kindly noted, thanks.',
  ];

  function findOrder(text) {
    const body = text.replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff]/g, "");
    const pattern = /(?:^|\n)\s*I\s+have\s+generated\s+the\s+order[\s,，.。:：-]*(?:order\s+)?(?:No\.?|number)\s*[:：#]?\s*(DL\d{14}[0-9A-F]{4})(?=[\s.,，。!]|$)/gi;
    const orders = new Set(Array.from(body.matchAll(pattern), (match) => match[1].toUpperCase()));
    return orders.size === 1 ? orders.values().next().value : "";
  }

  function countryFor(phone) {
    const normalized = phone.trim().replace(/[\s()\-\u00a0]/g, "");
    if (/^\+33\d{9}$/.test(normalized)) return "France";
    if (/^\+32\d{8,9}$/.test(normalized)) return "Belgium";
    return "";
  }

  function usd(value) {
    return new Intl.NumberFormat("en-US", {
      style: "currency", currency: "USD", useGrouping: false,
    }).format(value);
  }

  function reply(total, country) {
    const destination = country ? ` to ${country === "United States" ? "the United States" : country}` : "";
    return [
      `total ${usd(total)} including shipping cost by air${destination}.`,
      "if no problem, please let me know your email address of your alibaba account, so i can create order and send you the payment link, thanks a lot.",
    ];
  }

  function deadline(promise, ms, message) {
    let timer;
    const expired = new Promise((_, reject) => {
      timer = setTimeout(() => reject(Object.assign(new Error(message), { retryable: true })), ms);
    });
    return Promise.race([promise, expired]).finally(() => clearTimeout(timer));
  }

  return { origin, orderNumber, requestId, stageLabel, welcome, findOrder, countryFor, usd, reply, deadline };
})();
