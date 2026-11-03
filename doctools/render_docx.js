// Рендерер: blocks.json (см. docmodel.py) -> .docx
//   NODE_PATH=$(npm root -g) node render_docx.js blocks.json out.docx [pages.json]
// pages.json — {закладка: номер страницы} для кэшированных строк оглавления (получается из PDF, см. make_doc.py).
// Рядом с out.docx пишется out.docx.headings.json со списком заголовков и их закладок.
const fs = require("fs");
const path = require("path");
const D = require("docx");
const {
  Document, Packer, Paragraph, TextRun, Table, TableRow, TableCell, ImageRun, Header, Footer, PageNumber, AlignmentType,
  HeadingLevel, BorderStyle, WidthType, ShadingType, LevelFormat, PageBreak, PageOrientation, TableOfContents, BookmarkStart, BookmarkEnd,
  SimpleField, TableLayoutType, VerticalAlign, TabStopType, LineRuleType,
} = D;

const [, , inFile, outFile, pagesFile] = process.argv;
if (!inFile || !outFile) { console.error("usage: render_docx.js blocks.json out.docx [pages.json]"); process.exit(2); }
const model = JSON.parse(fs.readFileSync(inFile, "utf8"));
const blocks = model.blocks;
const meta = model.meta || {};
const pages = pagesFile && fs.existsSync(pagesFile) ? JSON.parse(fs.readFileSync(pagesFile, "utf8")) : {};

const FONT = "Times New Roman";
const MONO = "Courier New";
const PX_PER_CM = 96 / 2.54;
const PAGE = { w: 11906, h: 16838 };
const MARGIN = { top: 850, right: 850, bottom: 850, left: 1134, header: 400, footer: 400 };
const TEXT_W = { portrait: PAGE.w - MARGIN.left - MARGIN.right, landscape: PAGE.h - MARGIN.left - MARGIN.right };
const NAVY = "172554";
const BORDER_COLOR = "BFC5CE";

// ------------------------------------------------------------------------------------------------ мини-разметка
function runs(text, o = {}) {
  const out = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let last = 0, m;
  const s = String(text == null ? "" : text);
  while ((m = re.exec(s)) !== null) {
    if (m.index > last) out.push(new TextRun({ text: s.slice(last, m.index), ...o }));
    const tok = m[0];
    if (tok.startsWith("**")) out.push(new TextRun({ text: tok.slice(2, -2), ...o, bold: true }));
    else out.push(new TextRun({ text: tok.slice(1, -1), ...o, font: MONO, size: o.size ? Math.max(14, Math.round(o.size * 0.88)) : 21 }));
    last = m.index + tok.length;
  }
  if (last < s.length) out.push(new TextRun({ text: s.slice(last), ...o }));
  if (!out.length) out.push(new TextRun({ text: "", ...o }));
  return out;
}

const ALIGN = { left: AlignmentType.LEFT, center: AlignmentType.CENTER, right: AlignmentType.RIGHT, justify: AlignmentType.JUSTIFIED, l: AlignmentType.LEFT, c: AlignmentType.CENTER, r: AlignmentType.RIGHT };
const halfpt = (pt) => Math.round(pt * 2);

// ------------------------------------------------------------------------------------------------ нумерация (списки)
let numCounter = 0;
const numberingConfigs = [
  {
    reference: "bul",
    levels: [
      { level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 567, hanging: 284 } } } },
      { level: 1, format: LevelFormat.BULLET, text: "–", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 1021, hanging: 284 } } } },
      { level: 2, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 1474, hanging: 284 } } } },
    ],
  },
  {
    reference: "bulcell",
    levels: [{ level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 227, hanging: 227 } } } }],
  },
];
function newNumbered() {
  numCounter += 1;
  const ref = "num" + numCounter;
  numberingConfigs.push({
    reference: ref,
    levels: [{ level: 0, format: LevelFormat.DECIMAL, text: "%1.", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 567, hanging: 340 } } } }],
  });
  return ref;
}

// ------------------------------------------------------------------------------------------------ заголовки и оглавление
let bmCounter = 0;
const headingList = [];
for (const b of blocks) {
  if (b.t === "h") {
    b.bm = "_Toc" + (700000 + (++bmCounter));
    b.bmId = bmCounter;
    headingList.push({ bm: b.bm, level: b.level, text: b.text, toc: b.toc !== false && b.level <= 3 });
  }
}

function tocEntries() {
  return headingList.filter((h) => h.toc).map((h) => ({ title: h.text, level: h.level, page: pages[h.bm] != null ? pages[h.bm] : "", href: h.bm }));
}

// оглавление: правая табуляция с точками по ширине текста
TableOfContents.prototype.getTabStopsForLevel = function () {
  return [{ type: TabStopType.RIGHT, position: TEXT_W.portrait, leader: "dot" }];
};

// ------------------------------------------------------------------------------------------------ абзацы
function para(b, textW) {
  const size = halfpt(b.size || 12);
  const o = { size };
  if (b.bold) o.bold = true;
  if (b.italic) o.italics = true;
  if (b.color) o.color = b.color;
  return new Paragraph({
    alignment: ALIGN[b.align || "left"],
    spacing: { before: Math.round((b.before || 0) * 20), after: b.after != null ? Math.round(b.after * 20) : 100, line: b.line || 276, lineRule: LineRuleType.AUTO },
    indent: b.indent ? { left: Math.round(b.indent * 567) } : undefined,
    keepNext: !!b.keep,
    keepLines: true,
    children: runs(b.text, o),
  });
}

function bulletParas(items, size, level = 0, ref = "bul") {
  const out = [];
  for (const it of items) {
    const text = Array.isArray(it) ? it[0] : it;
    const kids = Array.isArray(it) ? it[1] : null;
    out.push(new Paragraph({
      numbering: { reference: ref, level },
      spacing: { after: 40, line: 264, lineRule: LineRuleType.AUTO },
      children: runs(text, { size: halfpt(size || 12) }),
    }));
    if (kids && kids.length) out.push(...bulletParas(kids, size, Math.min(level + 1, 2), ref));
  }
  return out;
}

// ------------------------------------------------------------------------------------------------ таблицы
const thin = (color = BORDER_COLOR, size = 4) => ({ style: BorderStyle.SINGLE, size, color });
const none = { style: BorderStyle.NONE, size: 0, color: "FFFFFF" };

function splitWidths(rel, total) {
  const sum = rel.reduce((a, c) => a + c, 0);
  const cols = rel.map((w) => Math.floor((total * w) / sum));
  cols[cols.length - 1] += total - cols.reduce((a, c) => a + c, 0);
  return cols;
}

function cellParas(cell, size, align, bold, keepNext) {
  const c = typeof cell === "object" && cell !== null ? cell : { text: cell };
  const out = [];
  const al = ALIGN[c.align || align || "l"];
  const o = { size: halfpt(size) };
  if (bold || c.bold) o.bold = true;
  if (c.italic) o.italics = true;
  if (c.color) o.color = c.color;
  const text = c.text == null ? "" : String(c.text);
  if (text !== "" || !(c.bullets && c.bullets.length)) {
    for (const line of text.split("\n")) {
      out.push(new Paragraph({ alignment: al, keepNext: !!keepNext, spacing: { after: 20, line: 252, lineRule: LineRuleType.AUTO }, children: runs(line, o) }));
    }
  }
  if (c.bullets && c.bullets.length) {
    for (const bt of c.bullets) {
      out.push(new Paragraph({ numbering: { reference: "bulcell", level: 0 }, keepNext: !!keepNext, spacing: { after: 20, line: 252, lineRule: LineRuleType.AUTO }, children: runs(bt, { size: halfpt(size) }) }));
    }
  }
  return { paras: out, c };
}

function mkCell(cell, width, size, align, opts = {}) {
  const { paras, c } = cellParas(cell, size, align, opts.bold, opts.keepNext);
  const props = {
    width: { size: width, type: WidthType.DXA },
    margins: { top: 50, bottom: 50, left: 90, right: 90 },
    verticalAlign: VerticalAlign.TOP,
    children: paras,
    borders: { top: thin(), bottom: thin(), left: thin(), right: thin() },
  };
  const fill = c.fill || opts.fill;
  if (fill) props.shading = { type: ShadingType.CLEAR, fill, color: "auto" };
  if (c.span && c.span > 1) props.columnSpan = c.span;
  return new TableCell(props);
}

function captionPara(label, num, text, kind) {
  const style = kind === "table" ? "TableCaption" : "Caption";
  return new Paragraph({
    style,
    keepNext: kind === "table",
    children: [
      new TextRun({ text: label + " " }),
      new SimpleField(`SEQ ${label} \\* ARABIC`, String(num)),
      new TextRun({ text: " — " + text }),
    ],
  });
}

function mkTable(b, textW) {
  const header = b.header;
  const widthsRel = b.widths;
  const cols = splitWidths(widthsRel, textW);
  const rows = [];
  const size = b.size || 10;
  const align = b.align || [];
  const together = !!b.together;          // короткая таблица: все строки, кроме последней, «держатся» со следующей — таблица не разрывается между страницами
  if (header) {
    rows.push(new TableRow({
      tableHeader: !!b.repeat, cantSplit: true,
      children: header.map((h, i) => mkCell(typeof h === "object" ? { align: "c", ...h } : { text: h, align: "c" }, cols[i], size, "c", { bold: true, fill: b.header_fill || "E5E7EB", keepNext: together })),
    }));
  }
  b.rows.forEach((r, ri) => {
    const cells = [];
    let ci = 0;
    for (const cell of r) {
      const span = typeof cell === "object" && cell && cell.span ? cell.span : 1;
      let w = 0;
      for (let k = 0; k < span; k++) w += cols[ci + k];
      const fill = b.zebra && ri % 2 === 1 ? "F7F8FA" : undefined;
      cells.push(mkCell(cell, w, size, align[ci], { fill, bold: b.first_bold && ci === 0, keepNext: together && ri < b.rows.length - 1 }));
      ci += span;
    }
    rows.push(new TableRow({ cantSplit: b.keep_rows !== false, children: cells }));
  });
  return new Table({ width: { size: textW, type: WidthType.DXA }, columnWidths: cols, layout: TableLayoutType.FIXED, rows });
}

function mkKv(b, textW) {
  const cols = splitWidths(b.widths, textW);
  const size = b.size || 10;
  const rows = b.rows.map((r) => new TableRow({
    cantSplit: true,
    children: [mkCell({ text: r[0], bold: true }, cols[0], size, "l", { fill: "F3F4F6" }), mkCell(r[1], cols[1], size, "l")],
  }));
  return new Table({ width: { size: textW, type: WidthType.DXA }, columnWidths: cols, layout: TableLayoutType.FIXED, rows });
}

const CALL = {
  info: { fill: "EFF6FF", bar: "2563EB" },
  warn: { fill: "FEF3C7", bar: "D97706" },
  ok: { fill: "DCFCE7", bar: "16A34A" },
  bad: { fill: "FEE2E2", bar: "DC2626" },
};
function mkCallout(b, textW) {
  const k = CALL[b.kind] || CALL.info;
  const paras = [];
  if (b.title) paras.push(new Paragraph({ spacing: { after: 40 }, children: runs(b.title, { bold: true, size: 22 }) }));
  for (const line of String(b.text).split("\n")) paras.push(new Paragraph({ spacing: { after: 30, line: 259, lineRule: LineRuleType.AUTO }, children: runs(line, { size: 22 }) }));
  return new Table({
    width: { size: textW, type: WidthType.DXA }, columnWidths: [textW], layout: TableLayoutType.FIXED,
    rows: [new TableRow({ cantSplit: true, children: [new TableCell({
      width: { size: textW, type: WidthType.DXA },
      margins: { top: 90, bottom: 90, left: 160, right: 140 },
      shading: { type: ShadingType.CLEAR, fill: k.fill, color: "auto" },
      borders: { top: none, bottom: none, right: none, left: { style: BorderStyle.SINGLE, size: 24, color: k.bar } },
      children: paras,
    })] })],
  });
}

function mkCode(b, textW) {
  const size = halfpt(b.size || 9);
  const paras = b.lines.map((ln) => new Paragraph({ spacing: { after: 0, line: 240, lineRule: LineRuleType.AUTO }, children: [new TextRun({ text: ln, font: MONO, size })] }));
  return new Table({
    width: { size: textW, type: WidthType.DXA }, columnWidths: [textW], layout: TableLayoutType.FIXED,
    rows: [new TableRow({ children: [new TableCell({
      width: { size: textW, type: WidthType.DXA },
      margins: { top: 80, bottom: 80, left: 140, right: 120 },
      shading: { type: ShadingType.CLEAR, fill: "F3F4F6", color: "auto" },
      borders: { top: thin("D1D5DB"), bottom: thin("D1D5DB"), left: thin("D1D5DB"), right: thin("D1D5DB") },
      children: paras,
    })] })],
  });
}

function imageRun(p, wcm, hcm, alt) {
  return new ImageRun({
    type: "png",
    data: fs.readFileSync(p),
    transformation: { width: Math.round(wcm * PX_PER_CM), height: Math.round(hcm * PX_PER_CM) },
    altText: { title: alt || "Рисунок", description: alt || "Рисунок", name: path.basename(p) },
  });
}

function mkFigure(b) {
  const out = [new Paragraph({ alignment: AlignmentType.CENTER, keepNext: true, spacing: { before: 60, after: 40 }, children: [imageRun(b.path, b.w, b.h, b.caption)] })];
  if (b.caption) {
    if (b.num != null) out.push(captionPara("Рисунок", b.num, b.caption, "fig"));
    else out.push(new Paragraph({ style: "Caption", children: runs(b.caption, {}) }));
  }
  return out;
}

function mkGallery(b, textW) {
  const cols = b.cols;
  const w = Math.floor(textW / cols);
  const rows = [];
  for (let i = 0; i < b.cells.length; i += cols) {
    const cells = [];
    for (let j = 0; j < cols; j++) {
      const c = b.cells[i + j];
      const paras = [];
      if (c) {
        paras.push(new Paragraph({ alignment: AlignmentType.CENTER, keepNext: true, spacing: { before: 40, after: 30 }, children: [imageRun(c.path, c.w, c.h, c.caption)] }));
        paras.push(new Paragraph({
          style: "Caption", spacing: { before: 0, after: 100 }, alignment: AlignmentType.CENTER,
          children: [new TextRun({ text: "Рисунок ", size: halfpt(b.size || 9) }), new SimpleField(`SEQ Рисунок \\* ARABIC`, String(c.num)), new TextRun({ text: " — " + c.caption, size: halfpt(b.size || 9) })],
        }));
      } else paras.push(new Paragraph({ children: [] }));
      cells.push(new TableCell({
        width: { size: w, type: WidthType.DXA }, verticalAlign: VerticalAlign.TOP,
        margins: { top: 20, bottom: 20, left: 40, right: 40 },
        borders: { top: none, bottom: none, left: none, right: none }, children: paras,
      }));
    }
    rows.push(new TableRow({ cantSplit: true, children: cells }));
  }
  return new Table({ width: { size: w * cols, type: WidthType.DXA }, columnWidths: Array(cols).fill(w), layout: TableLayoutType.FIXED, rows });
}

// ------------------------------------------------------------------------------------------------ сборка секций
const sections = [];
function newSection(orientation, first) {
  return { orientation, children: [], first: !!first };
}
let cur = newSection("portrait", true);
let h1Count = 0;
// Пустой абзац после таблицы, выноски или блока кода даёт зазор. Если за ним идёт принудительный разрыв страницы,
// абзац не нужен: при переполнении страницы он сам уходит на следующую страницу и порождает пустой лист.
let lastSpacer = null;
function trailer(after, markSize) {
  const opts = { spacing: { after }, children: [] };
  if (markSize) opts.run = { size: markSize };   // кегль знака абзаца задаёт высоту пустой строки
  const p = new Paragraph(opts);
  lastSpacer = p;
  return p;
}
function dropSpacer() {
  const n = cur.children.length;
  if (lastSpacer && n && cur.children[n - 1] === lastSpacer) cur.children.pop();
  lastSpacer = null;
}

for (const b of blocks) {
  const textW = TEXT_W[cur.orientation];
  switch (b.t) {
    case "section":
      dropSpacer();
      sections.push(cur);
      cur = newSection(b.orientation, false);
      break;
    case "h": {
      const lvl = [HeadingLevel.HEADING_1, HeadingLevel.HEADING_2, HeadingLevel.HEADING_3, HeadingLevel.HEADING_4][b.level - 1];
      if (b.pagebreak) dropSpacer();
      cur.children.push(new Paragraph({
        heading: lvl, pageBreakBefore: !!b.pagebreak && !(cur.children.length === 0),
        children: [new BookmarkStart(b.bm, b.bmId), new TextRun({ text: b.text }), new BookmarkEnd(b.bmId)],
      }));
      break;
    }
    case "p": cur.children.push(para(b, textW)); break;
    case "bullets": cur.children.push(...bulletParas(b.items, b.size)); break;
    case "numbered": {
      const ref = newNumbered();
      for (const it of b.items) {
        cur.children.push(new Paragraph({ numbering: { reference: ref, level: 0 }, spacing: { after: 40, line: 264, lineRule: LineRuleType.AUTO }, children: runs(it, { size: halfpt(b.size || 12) }) }));
      }
      break;
    }
    case "table":
      if (b.caption) cur.children.push(captionPara("Таблица", b.num, b.caption, "table"));
      cur.children.push(mkTable(b, textW));
      cur.children.push(b.compact ? trailer(20, 8) : trailer(80));
      break;
    case "kv":
      if (b.caption) cur.children.push(captionPara("Таблица", b.num, b.caption, "table"));
      cur.children.push(mkKv(b, textW));
      cur.children.push(trailer(80));
      break;
    case "callout":
      cur.children.push(mkCallout(b, textW));
      cur.children.push(trailer(80));
      break;
    case "code":
      cur.children.push(mkCode(b, textW));
      cur.children.push(b.compact ? trailer(20, 8) : trailer(80));
      break;
    case "figure": cur.children.push(...mkFigure(b)); break;
    case "gallery":
      cur.children.push(mkGallery(b, textW));
      cur.children.push(trailer(60));
      break;
    case "spacer": cur.children.push(new Paragraph({ spacing: { after: Math.round(b.pt * 20) }, children: [new TextRun({ text: "", size: 4 })] })); break;
    case "pagebreak": dropSpacer(); cur.children.push(new Paragraph({ children: [new PageBreak()] })); break;
    case "toc":
      cur.children.push(new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 200 }, children: [new TextRun({ text: b.title || "Содержание", bold: true, size: 32, color: NAVY })] }));
      cur.children.push(new TableOfContents(b.title || "Содержание", { hyperlink: true, headingStyleRange: "1-3", cachedEntries: tocEntries(), beginDirty: false }));
      break;
    default:
      throw new Error("неизвестный блок: " + b.t);
  }
}
{
  // последний абзац документа после таблицы не должен переполнять страницу и давать пустой лист
  const n = cur.children.length;
  if (lastSpacer && n && cur.children[n - 1] === lastSpacer) {
    cur.children[n - 1] = new Paragraph({ spacing: { before: 0, after: 0, line: 20, lineRule: LineRuleType.EXACT }, children: [] });
  }
}
sections.push(cur);

// ------------------------------------------------------------------------------------------------ колонтитулы
function headerFor() {
  return new Header({
    children: [new Paragraph({
      alignment: AlignmentType.RIGHT,
      border: { bottom: { style: BorderStyle.SINGLE, size: 4, color: "9CA3AF", space: 2 } },
      spacing: { after: 0 },
      children: [new TextRun({ text: meta.header || "", size: 18, color: "6B7280" })],
    })],
  });
}
function footerFor() {
  return new Footer({
    children: [new Paragraph({
      style: "FooterText",
      alignment: AlignmentType.CENTER,
      children: [new TextRun({ text: "Страница ", size: 18, color: "6B7280" }), new TextRun({ children: [PageNumber.CURRENT], size: 18, color: "6B7280" })],
    })],
  });
}

const docSections = sections.map((s, idx) => {
  const props = {
    page: {
      size: { width: PAGE.w, height: PAGE.h, orientation: s.orientation === "landscape" ? PageOrientation.LANDSCAPE : PageOrientation.PORTRAIT },
      margin: { top: MARGIN.top, right: MARGIN.right, bottom: MARGIN.bottom, left: MARGIN.left, header: MARGIN.header, footer: MARGIN.footer },
    },
  };
  const sec = { properties: props, children: s.children.length ? s.children : [new Paragraph({ children: [] })] };
  if (!s.first || !meta.title_page) {
    sec.headers = { default: headerFor() };
    sec.footers = { default: footerFor() };
  } else {
    sec.headers = { default: new Header({ children: [new Paragraph({ children: [] })] }) };
    sec.footers = { default: new Footer({ children: [new Paragraph({ children: [] })] }) };
  }
  return sec;
});

const para12 = { spacing: { line: 276, lineRule: LineRuleType.AUTO, after: 100 } };
const doc = new Document({
  creator: meta.author || "Афиша 11",
  lastModifiedBy: meta.author || "Афиша 11",
  title: meta.title || "Документ",
  description: meta.description || "",
  styles: {
    default: { document: { run: { font: FONT, size: 24, language: { value: "ru-RU" } }, paragraph: para12 } },
    paragraphStyles: [
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 32, bold: true, color: NAVY }, paragraph: { spacing: { before: 0, after: 200 }, keepNext: true, keepLines: true, outlineLevel: 0 } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 28, bold: true, color: NAVY }, paragraph: { spacing: { before: 280, after: 120 }, keepNext: true, keepLines: true, outlineLevel: 1 } },
      { id: "Heading3", name: "Heading 3", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 25, bold: true, color: "111827" }, paragraph: { spacing: { before: 200, after: 100 }, keepNext: true, keepLines: true, outlineLevel: 2 } },
      { id: "Heading4", name: "Heading 4", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 24, bold: true, italics: true, color: "374151" }, paragraph: { spacing: { before: 140, after: 80 }, keepNext: true, keepLines: true, outlineLevel: 3 } },
      { id: "Caption", name: "Caption", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 22, color: "111827" }, paragraph: { alignment: AlignmentType.CENTER, spacing: { before: 40, after: 160 } } },
      { id: "TableCaption", name: "Table Caption", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 22, color: "111827" }, paragraph: { alignment: AlignmentType.LEFT, spacing: { before: 120, after: 60 }, keepNext: true } },
      { id: "FooterText", name: "Footer Text", basedOn: "Normal", next: "Normal", run: { font: FONT, size: 18, color: "6B7280" }, paragraph: { spacing: { before: 0, after: 0 } } },
      { id: "TOC1", name: "toc 1", basedOn: "Normal", next: "Normal", run: { font: FONT, size: 24, bold: true }, paragraph: { spacing: { before: 80, after: 20, line: 252, lineRule: LineRuleType.AUTO } } },
      { id: "TOC2", name: "toc 2", basedOn: "Normal", next: "Normal", run: { font: FONT, size: 23 }, paragraph: { spacing: { after: 10, line: 247, lineRule: LineRuleType.AUTO }, indent: { left: 284 } } },
      { id: "TOC3", name: "toc 3", basedOn: "Normal", next: "Normal", run: { font: FONT, size: 21 }, paragraph: { spacing: { after: 0, line: 240, lineRule: LineRuleType.AUTO }, indent: { left: 567 } } },
    ],
    characterStyles: [{ id: "IndexLink", name: "Index Link", run: {} }],
  },
  numbering: { config: numberingConfigs },
  sections: docSections,
});

const JSZip = require(require.resolve("jszip", { paths: [require.resolve("docx")] }));   // jszip лежит рядом с docx
Packer.toBuffer(doc).then(async (raw) => {
  // абзац, в котором docx-js размещает свойства раздела, делаем высотой в 1 пт: иначе он может оказаться на отдельной странице
  const zip = await JSZip.loadAsync(raw);
  let xml = await zip.file("word/document.xml").async("string");
  xml = xml.replace(/<w:p><w:pPr><w:sectPr>/g,
    '<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/><w:rPr><w:sz w:val="2"/><w:szCs w:val="2"/></w:rPr><w:sectPr>');
  zip.file("word/document.xml", xml);
  const buf = await zip.generateAsync({ type: "nodebuffer", compression: "DEFLATE" });
  fs.writeFileSync(outFile, buf);
  fs.writeFileSync(outFile + ".headings.json", JSON.stringify(headingList, null, 1));
  console.log("записано:", outFile, (buf.length / 1048576).toFixed(1) + " МБ,", headingList.length, "заголовков");
});
