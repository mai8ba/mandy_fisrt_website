"use strict";

const OrderImage = (() => {
  const widths = [45, 155, 300, 132, 144, 90, 60, 157, 122, 225];
  const width = widths.reduce((sum, value) => sum + value, 0);
  const pageHeight = 1600;
  const padding = 9;
  const lineHeight = 20;
  const headHeight = 40;
  const titleHeight = 70;
  const footerHeight = 28;
  const summaryHeight = 174;
  const bodyHeight = pageHeight - headHeight - titleHeight - footerHeight;

  function wrap(ctx, value, available) {
    const lines = [];
    for (const paragraph of String(value).split(/\r?\n/)) {
      let line = "";
      for (const word of paragraph.match(/\S+|\s+/gu) || []) {
        if (ctx.measureText(line + word).width <= available) {
          line += word;
          continue;
        }
        if (line.trim()) lines.push(line.trimEnd());
        line = "";
        if (!word.trim()) continue;
        for (const char of word) {
          if (line && ctx.measureText(line + char).width > available) {
            lines.push(line);
            line = "";
          }
          line += char;
        }
      }
      lines.push(line.trimEnd());
    }
    return lines;
  }

  function displayValues(values) {
    const result = [...values];
    for (const column of [5, 8]) result[column] = OrderAssistant.usd(values[column]);
    result[7] = values[7].toFixed(3);
    return result;
  }

  function layout(book, ctx) {
    ctx.font = "16px Arial";
    const rows = book.rows.flatMap((row) => {
      const columns = displayValues(row.values).map((value, index) => wrap(ctx, value, widths[index] - padding * 2));
      const lines = Math.max(...columns.map((column) => column.length));
      const maxLines = Math.floor((bodyHeight - padding * 2) / lineHeight);
      const fragments = [];
      for (let offset = 0; offset < lines; offset += maxLines) {
        const fragment = columns.map((column) => column.slice(offset, offset + maxLines));
        const picture = offset === 0 ? row.picture : undefined;
        const height = Math.max(picture ? 118 : 52, (Math.min(lines - offset, maxLines) * lineHeight) + padding * 2);
        fragments.push({ fragment, picture, height });
      }
      return fragments;
    });

    const pages = [{ rows: [], height: 0 }];
    for (const row of rows) {
      let page = pages.at(-1);
      if (page.height + row.height > bodyHeight) {
        page = { rows: [], height: 0 };
        pages.push(page);
      }
      page.rows.push(row);
      page.height += row.height;
    }
    if (pages.at(-1).height + summaryHeight > bodyHeight) pages.push({ rows: [], height: 0 });
    pages.at(-1).hasSummary = true;
    pages.at(-1).height += summaryHeight;
    return pages;
  }

  function grid(ctx, x, y, w, h, fill, border = "#d0d5d4") {
    ctx.fillStyle = fill;
    ctx.fillRect(x, y, w, h);
    ctx.strokeStyle = border;
    ctx.strokeRect(x + 0.5, y + 0.5, w - 1, h - 1);
  }

  async function drawPage(book, page, pageNo, pageCount) {
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = titleHeight + headHeight + page.height + footerHeight;
    const ctx = canvas.getContext("2d", { alpha: false });
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, width, canvas.height);
    ctx.fillStyle = "#1f1a17";
    ctx.font = "bold 21px Arial";
    ctx.fillText(`Order No  ${book.orderNo}`, 12, 27);
    ctx.fillStyle = "#444944";
    ctx.font = "16px Arial";
    ctx.fillText(`Created at  ${book.createdAt}`, 12, 51);

    let y = titleHeight;
    let x = 0;
    ctx.font = "bold 15px Arial";
    for (let index = 0; index < widths.length; index++) {
      const columnWidth = widths[index];
      grid(ctx, x, y, columnWidth, headHeight, "#1f1a17", "#1f1a17");
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.fillText(book.headers[index], x + columnWidth / 2, y + 25, columnWidth - 12);
      x += columnWidth;
    }
    y += headHeight;
    ctx.textAlign = "left";
    ctx.font = "16px Arial";

    for (const row of page.rows) {
      x = 0;
      for (let index = 0; index < widths.length; index++) {
        const columnWidth = widths[index];
        grid(ctx, x, y, columnWidth, row.height, "#ffffff");
        const lines = row.fragment[index];
        ctx.fillStyle = "#121715";
        ctx.textAlign = [0, 5, 6, 7, 8].includes(index) ? "right" : "left";
        const textX = ctx.textAlign === "right" ? x + columnWidth - padding : x + padding;
        const firstLineY = y + (row.height - lines.length * lineHeight) / 2 + 15;
        lines.forEach((line, offset) => ctx.fillText(line, textX, firstLineY + offset * lineHeight));
        if (index === 3 && row.picture) {
          const bitmap = await createImageBitmap(await row.picture());
          try {
            const scale = Math.min((columnWidth - 16) / bitmap.width, (row.height - 14) / bitmap.height);
            const w = bitmap.width * scale;
            const h = bitmap.height * scale;
            ctx.drawImage(bitmap, x + (columnWidth - w) / 2, y + (row.height - h) / 2, w, h);
          } finally {
            bitmap.close();
          }
        }
        x += columnWidth;
      }
      y += row.height;
    }

    if (page.hasSummary) {
      y += 12;
      const summaryWidth = 395;
      for (const [index, [label, value]] of book.summary.entries()) {
        const last = index === book.summary.length - 1;
        grid(ctx, width - summaryWidth, y, summaryWidth, 31, last ? "#eaf2ee" : "#f7f9f8");
        ctx.fillStyle = "#121715";
        ctx.font = last ? "bold 19px Arial" : "bold 16px Arial";
        ctx.textAlign = "left";
        ctx.fillText(label, width - summaryWidth + 10, y + 21);
        ctx.textAlign = "right";
        const display = index === 0 ? value : index === 2 ? value.toFixed(3) : OrderAssistant.usd(value);
        ctx.fillText(display, width - 10, y + 21);
        y += 31;
      }
    }
    ctx.fillStyle = "#5b655f";
    ctx.font = "14px Arial";
    ctx.textAlign = "right";
    ctx.fillText(`${pageNo} / ${pageCount}`, width - 11, canvas.height - 8);

    const png = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
    if (!png) throw new Error("订单确认图生成失败。");
    return png;
  }

  async function render(book) {
    const pages = layout(book, document.createElement("canvas").getContext("2d"));
    const images = [];
    let size = 0;
    for (const [index, page] of pages.entries()) {
      const png = await drawPage(book, page, index + 1, pages.length);
      size += png.size;
      if (size > 24 * 1024 * 1024) throw new Error("订单确认图过大，请使用已下载的 Excel。");
      images.push(await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onerror = () => reject(new Error("订单确认图读取失败。"));
        reader.onload = () => resolve(reader.result);
        reader.readAsDataURL(png);
      }));
    }
    return images;
  }

  return { render };
})();
