"use strict";

const OrderWorkbook = (() => {
  const decoder = new TextDecoder();
  const headers = [
    "NO", "Brand", "Item Name", "Picture", "Shade/Type", "Unit Price", "QTY",
    "Product weight(kg)", "Extended price", "Informations",
  ];
  const summaryNames = [
    "Shipping country", "Total product cost", "Shipping weight (kg)", "SHIPPING COST", "TOTAL",
  ];

  // The site supplies an ordinary, single-disk OOXML ZIP. Read the central
  // directory so archive entries using a data descriptor also work.
  function zipEntries(bytes) {
    const view = new DataView(bytes);
    const u16 = (offset) => view.getUint16(offset, true);
    const u32 = (offset) => view.getUint32(offset, true);
    let end = bytes.byteLength - 22;
    const first = Math.max(0, end - 65535);
    while (end >= first && (u32(end) !== 0x06054b50 || end + 22 + u16(end + 20) !== bytes.byteLength)) end--;
    if (end < first || u16(end + 4) || u16(end + 6)) throw new Error("Excel 文件不是有效的 XLSX。");
    const entries = new Map();
    let position = u32(end + 16);
    for (let index = 0; index < u16(end + 10); index++) {
      if (u32(position) !== 0x02014b50) throw new Error("Excel 文件目录损坏。");
      const size = u32(position + 24);
      const compressedSize = u32(position + 20);
      const method = u16(position + 10);
      const nameLength = u16(position + 28);
      const localHeader = u32(position + 42);
      const name = decoder.decode(new Uint8Array(bytes, position + 46, nameLength));
      entries.set(name, async () => {
        if (size > 96 * 1024 * 1024 || u32(localHeader) !== 0x04034b50) {
          throw new Error("Excel 文件条目过大或损坏。");
        }
        const start = localHeader + 30 + u16(localHeader + 26) + u16(localHeader + 28);
        const source = new Uint8Array(bytes, start, compressedSize);
        if (method === 0) return source;
        if (method !== 8) throw new Error("Excel 文件采用了不支持的压缩格式。");
        const stream = new Blob([source]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
        const buffer = await new Response(stream).arrayBuffer();
        if (buffer.byteLength !== size) throw new Error("Excel 文件条目解压后长度不匹配。");
        return new Uint8Array(buffer);
      });
      position += 46 + nameLength + u16(position + 30) + u16(position + 32);
    }
    return entries;
  }

  async function readXml(files, name) {
    if (!files.has(name)) throw new Error(`Excel 缺少 ${name}。`);
    const xml = new DOMParser().parseFromString(decoder.decode(await files.get(name)()), "application/xml");
    if (xml.querySelector("parsererror")) throw new Error(`Excel 中的 ${name} 无法读取。`);
    return xml;
  }

  function relations(xml, source) {
    const base = new URL(source, "https://workbook.invalid/");
    return new Map([...xml.getElementsByTagNameNS("*", "Relationship")]
      .filter((node) => node.getAttribute("TargetMode") !== "External")
      .map((node) => [
        node.getAttribute("Id"),
        new URL(node.getAttribute("Target"), base).pathname.slice(1),
      ]));
  }

  function relPath(path) {
    const index = path.lastIndexOf("/") + 1;
    return `${path.slice(0, index)}_rels/${path.slice(index)}.rels`;
  }

  function relationId(node, name = "id") {
    return node?.getAttributeNS("http://schemas.openxmlformats.org/officeDocument/2006/relationships", name);
  }

  function xmlText(node) {
    return [...node.getElementsByTagNameNS("*", "t")].map((element) => element.textContent).join("");
  }

  async function readCells(files, sheet) {
    const shared = files.has("xl/sharedStrings.xml")
      ? [...(await readXml(files, "xl/sharedStrings.xml")).getElementsByTagNameNS("*", "si")].map(xmlText)
      : [];
    const cells = new Map();
    for (const cell of sheet.getElementsByTagNameNS("*", "c")) {
      const address = cell.getAttribute("r");
      const formula = cell.getElementsByTagNameNS("*", "f")[0]?.textContent;
      const value = cell.getElementsByTagNameNS("*", "v")[0]?.textContent;
      const type = cell.getAttribute("t");
      if (formula) cells.set(address, { formula });
      else if (type === "inlineStr") cells.set(address, { value: xmlText(cell) });
      else if (type === "s") cells.set(address, { value: shared[Number(value)] });
      else if (type === "e") cells.set(address, { error: value });
      else if (value !== undefined) cells.set(address, { value: type === "str" ? value : Number(value) });
    }
    return cells;
  }

  // Evaluate the storefront's workbook formulas without executing scripts,
  // following external references, or relying on Excel's optional cached values.
  function worksheetValue(cells) {
    const memo = new Map();
    const visiting = new Set();

    function valueAt(address) {
      if (memo.has(address)) return memo.get(address);
      const cell = cells.get(address);
      if (cell?.error || visiting.has(address)) throw new Error("Excel 公式包含错误或循环引用。");
      if (!cell?.formula) return cell?.value ?? "";
      visiting.add(address);
      try {
        const value = formulaValue(cell.formula, valueAt);
        memo.set(address, value);
        return value;
      } finally {
        visiting.delete(address);
      }
    }
    return valueAt;
  }

  function formulaValue(formula, valueAt) {
    const tokens = formula.match(/"(?:[^"]|"")*"|\$?[A-Z]+\$?\d+|[A-Z]+|\d+(?:\.\d+)?|<=|<>|>=|[()=<>+*,:\s-]|./gi) || [];
    let index = 0;
    const parts = tokens.filter((token) => !/^\s+$/.test(token));
    const error = () => new Error(`Excel 公式无法计算：${formula}`);
    function take(token) {
      if (parts[index] !== token) return false;
      index++;
      return true;
    }
    function need(token) {
      if (!take(token)) throw error();
    }
    function primary() {
      const token = parts[index++];
      if (!token) throw error();
      if (token.startsWith('"')) return () => token.slice(1, -1).replaceAll('""', '"');
      if (/^\d/.test(token)) return () => Number(token);
      if (token === "(") {
        const result = compare();
        need(")");
        return result;
      }
      const address = token.replaceAll("$", "").toUpperCase();
      if (/^[A-Z]+\d+$/.test(address)) {
        if (!take(":")) return () => valueAt(address);
        const end = parts[index++]?.replaceAll("$", "").toUpperCase();
        const startCell = /^([A-Z]+)(\d+)$/.exec(address);
        const endCell = /^([A-Z]+)(\d+)$/.exec(end);
        if (!endCell || endCell[1] !== startCell[1] ||
            Number(endCell[2]) - Number(startCell[2]) > 100000) throw error();
        return () => {
          let sum = 0;
          for (let row = Number(startCell[2]); row <= Number(endCell[2]); row++) {
            const value = valueAt(startCell[1] + row);
            if (typeof value === "number") sum += value;
          }
          return sum;
        };
      }
      need("(");
      const first = compare();
      if (address === "SUM") {
        need(")");
        return first;
      }
      need(",");
      const second = compare();
      if (address === "CEILING") {
        need(")");
        return () => Math.ceil(first() / second()) * second();
      }
      if (address !== "IF") throw error();
      need(",");
      const third = compare();
      need(")");
      return () => first() ? second() : third();
    }

    function multiply() {
      let left = primary();
      while (take("*")) {
        const previous = left;
        const right = primary();
        left = () => previous() * right();
      }
      return left;
    }

    function add() {
      let left = multiply();
      while (parts[index] === "+" || parts[index] === "-") {
        const operator = parts[index++];
        const previous = left;
        const right = multiply();
        left = () => operator === "+" ? Number(previous()) + Number(right()) : previous() - right();
      }
      return left;
    }

    function compare() {
      const left = add();
      const operator = parts[index];
      const operators = {
        "<=": (a, b) => a <= b, ">=": (a, b) => a >= b, "<": (a, b) => a < b,
        ">": (a, b) => a > b, "=": (a, b) => a === b, "<>": (a, b) => a !== b,
      };
      if (!Object.hasOwn(operators, operator)) return left;
      index++;
      const right = add();
      return () => operators[operator](left(), right());
    }

    const calculation = compare();
    if (index !== parts.length) throw error();
    return calculation();
  }

  async function imagesByRow(files, sheet, sheetPath) {
    const pictures = new Map();
    const drawing = sheet.getElementsByTagNameNS("*", "drawing")[0];
    if (!drawing) return pictures;
    const sheetRels = relations(await readXml(files, relPath(sheetPath)), sheetPath);
    const drawingPath = sheetRels.get(relationId(drawing));
    if (!drawingPath) throw new Error("Excel 商品图片缺少有效的绘图路径。");
    const drawingXml = await readXml(files, drawingPath);
    const drawingRels = relations(await readXml(files, relPath(drawingPath)), drawingPath);
    for (const anchor of drawingXml.documentElement.children) {
      const from = anchor.getElementsByTagNameNS("*", "from")[0];
      const blip = anchor.getElementsByTagNameNS("*", "blip")[0];
      if (!from || !blip || from.getElementsByTagNameNS("*", "col")[0]?.textContent !== "3") continue;
      const row = Number(from.getElementsByTagNameNS("*", "row")[0]?.textContent) + 1;
      const readImage = files.get(drawingRels.get(relationId(blip, "embed")));
      if (!readImage) throw new Error("Excel 商品图片缺少有效的图片文件。");
      pictures.set(row, async () => new Blob([await readImage()]));
    }
    return pictures;
  }

  async function read(bytes, orderNo) {
    const files = zipEntries(bytes);
    const workbookPath = "xl/workbook.xml";
    const workbook = await readXml(files, workbookPath);
    const orderSheet = [...workbook.getElementsByTagNameNS("*", "sheet")]
      .find((sheet) => sheet.getAttribute("name") === "Order");
    const workbookRels = relations(await readXml(files, relPath(workbookPath)), workbookPath);
    const sheetPath = workbookRels.get(relationId(orderSheet));
    if (!sheetPath) throw new Error("Excel 缺少 Order 工作表。");
    const sheet = await readXml(files, sheetPath);
    const cells = await readCells(files, sheet);
    const valueAt = worksheetValue(cells);
    if (valueAt("A1") !== "Order No" || valueAt("B1") !== orderNo) {
      throw new Error("Excel 内的订单号与当前聊天中的订单号不一致。");
    }
    const rowNumbers = [...sheet.getElementsByTagNameNS("*", "row")].map((row) => Number(row.getAttribute("r")));
    const headerRow = rowNumbers.find((row) => headers.every((name, col) =>
      valueAt(String.fromCharCode(65 + col) + row) === name));
    const summaryRow = rowNumbers.find((row) => summaryNames.every((name, index) =>
      valueAt("I" + (row + index)) === name));
    if (!headerRow || !summaryRow || summaryRow <= headerRow) {
      throw new Error("Excel 缺少可识别的商品表头或订单汇总。");
    }
    const summary = summaryNames.map((name, index) => [name, valueAt("J" + (summaryRow + index))]);
    if (!["Europe", "United States"].includes(summary[0][1]) ||
        summary.slice(1).some(([, value], index) => !Number.isFinite(value) || (index === 1 ? value < 0 : value <= 0))) {
      throw new Error("Excel 订单汇总包含无效的地区、重量或金额。");
    }

    const pictures = await imagesByRow(files, sheet, sheetPath);
    const rows = [];
    for (let row = headerRow + 1; row < summaryRow; row++) {
      const values = headers.map((_, col) => valueAt(String.fromCharCode(65 + col) + row));
      if (values.every((value) => value === "")) continue;
      if (!Number.isInteger(values[0]) || !Number.isInteger(values[6]) || values[6] <= 0 ||
          !Number.isFinite(values[7]) || values[7] < 0 ||
          [values[5], values[8]].some((value) => !Number.isFinite(value) || value <= 0)) {
        throw new Error(`Excel 商品第 ${row} 行包含无效的数量、重量或金额。`);
      }
      rows.push({ values, picture: pictures.get(row) });
    }
    if (!rows.length) throw new Error("Excel 没有订单商品。");
    return { orderNo, createdAt: valueAt("B2"), headers, rows, summary };
  }

  return { read };
})();
