const fs = require("fs");
const {
  Document, Packer, Paragraph, TextRun, ImageRun, Table, TableRow, TableCell, Footer,
  AlignmentType, PageOrientation, PageNumber, LevelFormat, WidthType, BorderStyle,
  ShadingType, HeadingLevel, SectionType, VerticalAlign,
} = require("docx");
const { ops, docs } = require("./data.js");

const FONT = "Times New Roman";
const OUT = require("path").join(__dirname, "_build", "Отчет_Афиша11_UML.docx");

function pngSize(path) {
  const b = fs.readFileSync(path);
  return { w: b.readUInt32BE(16), h: b.readUInt32BE(20) };
}

// ---------- helpers ----------
const run = (t, o = {}) => new TextRun({ text: t, ...o });
const P = (text, o = {}) =>
  new Paragraph({
    alignment: o.align ?? AlignmentType.JUSTIFIED,
    spacing: { after: o.after ?? 120, line: 300, before: o.before ?? 0 },
    indent: o.firstLine === undefined ? undefined : { firstLine: o.firstLine },
    keepNext: o.keepNext,
    children: Array.isArray(text) ? text : [run(text, o.run || {})],
  });
const body = (t, o = {}) => P(t, { firstLine: 567, ...o });
const H1 = (t, pb = false) =>
  new Paragraph({ heading: HeadingLevel.HEADING_1, pageBreakBefore: pb, children: [run(t)] });
const H2 = (t) => new Paragraph({ heading: HeadingLevel.HEADING_2, children: [run(t)] });
const bullet = (t) =>
  new Paragraph({
    numbering: { reference: "bullets", level: 0 },
    spacing: { after: 60, line: 288 },
    alignment: AlignmentType.JUSTIFIED,
    children: Array.isArray(t) ? t : [run(t)],
  });
const hl = (t, size = 28, bold = false) => new TextRun({ text: t, size, bold, shading: { type: ShadingType.CLEAR, fill: "FFFF00", color: "auto" }, font: FONT });

function imgPara(file, maxW, maxH, alt, num) {
  const { w, h } = pngSize(file);
  const k = Math.min(maxW / w, maxH / h);
  return new Paragraph({
    alignment: AlignmentType.CENTER,
    keepNext: true,
    spacing: { after: 60 },
    children: [new ImageRun({
      type: "png", data: fs.readFileSync(file),
      transformation: { width: Math.round(w * k), height: Math.round(h * k) },
      altText: { title: `Рис. ${num}`, description: alt, name: `Рис. ${num}` },
    })],
  });
}
const caption = (num, text) =>
  new Paragraph({ style: "Caption", children: [run(`Рис. ${num}. ${text}`)] });
const tcap = (text) =>
  new Paragraph({ style: "TableCaption", keepNext: true, children: [run(text)] });

function figure(file, num, cap, alt, orient) {
  const maxW = orient === "L" ? 1005 : 680;
  const maxH = orient === "L" ? 560 : 800;
  return [imgPara(file, maxW, maxH, alt, num), caption(num, cap)];
}

const bd = { style: BorderStyle.SINGLE, size: 4, color: "808080" };
const borders = { top: bd, bottom: bd, left: bd, right: bd };
function cell(text, width, { head = false, align = AlignmentType.LEFT, size = 20 } = {}) {
  return new TableCell({
    width: { size: width, type: WidthType.DXA },
    borders,
    verticalAlign: VerticalAlign.CENTER,
    shading: head ? { fill: "D9E2F3", type: ShadingType.CLEAR, color: "auto" } : undefined,
    margins: { top: 25, bottom: 25, left: 80, right: 80 },
    children: [new Paragraph({ alignment: align, spacing: { after: 0 },
      children: [new TextRun({ text, size, bold: head })] })],
  });
}
function table(widths, header, rows, { size = 20, center = [] } = {}) {
  const total = widths.reduce((a, b) => a + b, 0);
  return new Table({
    width: { size: total, type: WidthType.DXA },
    columnWidths: widths,
    rows: [
      new TableRow({ tableHeader: true, cantSplit: true,
        children: header.map((t, i) => cell(t, widths[i], { head: true, align: AlignmentType.CENTER, size })) }),
      ...rows.map((r) => new TableRow({ cantSplit: true,
        children: r.map((t, i) => cell(t, widths[i], { size, align: center.includes(i) ? AlignmentType.CENTER : AlignmentType.LEFT })) })),
    ],
  });
}
const gap = () => new Paragraph({ spacing: { after: 60 }, children: [] });

const footer = new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER,
  children: [new TextRun({ children: [PageNumber.CURRENT], size: 22 })] })] });
const emptyFooter = new Footer({ children: [new Paragraph({ children: [] })] });

const A4 = { width: 11906, height: 16838 };
const portrait = { page: { size: { ...A4 }, margin: { top: 850, bottom: 850, left: 1134, right: 850 } } };
const landscape = { page: { size: { ...A4, orientation: PageOrientation.LANDSCAPE },
  margin: { top: 700, bottom: 700, left: 850, right: 850 } } };
const sec = (props, children, extra = {}) => ({
  properties: { ...props, type: SectionType.NEXT_PAGE, ...extra },
  footers: { default: footer, first: emptyFooter },
  children,
});

// ---------- Титульный лист ----------
const C = AlignmentType.CENTER, R = AlignmentType.RIGHT;
const tp = (children, after = 0, align = C) =>
  new Paragraph({ alignment: align, spacing: { after, line: 320 }, children });
const title = [
  tp([hl("[Наименование учебного заведения]", 28)], 120),
  tp([hl("[Факультет / кафедра]", 28)], 1700),
  tp([run("ОТЧЕТ", { bold: true, size: 36 })], 200),
  tp([run("по практикуму «Знакомство с UML»", { size: 28 })], 500),
  tp([run("Проект:", { size: 28 })], 100),
  tp([run("Настольное приложение «Афиша 11» — система продажи билетов на мероприятия", { bold: true, size: 32 })], 300),
  tp([run("Моделирование бизнес-процессов и функциональности с помощью UML", { size: 28 })], 2200),
  tp([run("Выполнил:", { size: 28 })], 60, R),
  tp([run("студент группы ", { size: 28 }), hl("[номер группы]", 28)], 60, R),
  tp([run("Морохин Артур", { size: 28 })], 300, R),
  tp([run("Проверил:", { size: 28 })], 60, R),
  tp([hl("[Фамилия И. О., должность преподавателя]", 28)], 1500, R),
  tp([hl("[Город]", 28), run(", 2026", { size: 28 })], 0),
];


// ---------- Титульный лист (как в отчете «МЕД») ----------
const title2 = [
  tp([hl("[Наименование учебного заведения]", 28)], 120),
  tp([hl("[Факультет / кафедра]", 28)], 1700),
  tp([run("ОТЧЕТ", { bold: true, size: 36 })], 200),
  tp([run("по практикуму «Знакомство с UML»", { size: 28 })], 500),
  tp([run("Учебный проект", { size: 28 })], 100),
  tp([run("«Настольное приложение «Афиша 11» для продажи билетов на мероприятия»", { bold: true, size: 32 })], 300),
  tp([run("Знакомство с UML. Моделирование приложения «Афиша 11»", { size: 28 })], 2200),
  tp([run("Выполнил:", { size: 28 })], 60, R),
  tp([run("студент группы ", { size: 28 }), hl("[номер группы]", 28)], 60, R),
  tp([run("Морохин Артур", { size: 28 })], 300, R),
  tp([run("Проверил:", { size: 28 })], 60, R),
  tp([hl("[Фамилия И. О., должность преподавателя]", 28)], 1500, R),
  tp([hl("[Город]", 28), run(", 2026", { size: 28 })], 0),
];

const sub = (t) => P([run(t, { bold: true })], { after: 80, before: 120, keepNext: true, align: AlignmentType.LEFT });

// ---------- 1. Общие сведения о проекте ----------
const s1 = [
  H1("1. Общие сведения о проекте", true),
  body("«Афиша 11» — настольное приложение для продажи билетов на мероприятия. Пользователи просматривают афишу, ищут события по категориям и датам, оформляют заказы и оставляют отзывы; организаторы публикуют мероприятия и загружают данные из файлов; модераторы проверяют отзывы; администраторы управляют пользователями и настройками внешнего API. Клиентская часть (PySide6) работает с серверной частью (FastAPI), которая хранит данные в СУБД PostgreSQL; справочные данные загружаются из публичного API KudaGo."),
  sub("Цели проекта:"),
  bullet("создание приложения для работы с базой данных мероприятий и продажи билетов;"),
  bullet("разграничение прав пользователей (гость, пользователь, организатор, модератор, администратор);"),
  bullet("интеграция с внешним API и кеширование его ответов."),
  body("В рамках практикума построена серия диаграмм UML, наглядно показывающих взаимодействие приложения с внешними участниками, его функции и ход основных бизнес-процессов."),
  sub("Состав диаграмм отчета"),
  table([900, 5400, 3622], ["Рис.", "Диаграмма", "Задание / назначение"], [
    ["1", "Физическая диаграмма приложения «Афиша 11»", "Задание 1"],
    ["2", "Диаграмма прецедентов приложения «Афиша 11»", "Задание 2"],
    ["3", "Диаграмма действий «Импорт данных из CSV / Excel»", "Задание 3"],
    ["4", "Диаграмма действий «Аутентификация и авторизация»", "Задание 3"],
    ["5", "Диаграмма действий «Оформление заказа билетов»", "Задание 3"],
    ["6", "Диаграмма действий «Синхронизация с внешним API и кеширование»", "Задание 3"],
  ], { center: [0, 2] }),
  sub("Перечень бизнес-процессов"),
  table([700, 2300, 6922], ["№", "Код", "Наименование бизнес-процесса"], [
    ["1", "Импорт_CSV", "Импорт данных из CSV / Excel"],
    ["2", "Аутентификация", "Аутентификация и авторизация"],
    ["3", "Заказ", "Оформление заказа билетов"],
    ["4", "Синх_API", "Синхронизация с внешним API и кеширование"],
  ], { center: [0] }),
  P("Примечание. Для процессов составлены таблицы описания операций и документов (Задание 4), приведенные в разделах 8 и 9.", { before: 120, firstLine: 0 }),
];

// ---------- 2–3. Физическая диаграмма и диаграмма прецедентов ----------
const s2 = [
  H1("2. Физическая диаграмма (Задание 1)", true),
  P("Внешние контрагенты приложения: пользователь (оператор), организатор, модератор и администратор, а также внешний API-сервис KudaGo, файловая система (импорт и экспорт данных) и СУБД PostgreSQL; на связях указаны функции контрагентов по отношению к приложению.", { firstLine: 567, keepNext: true }),
  ...figure("img/n01_physical.png", 1, "Физическая диаграмма приложения «Афиша 11»", "Физическая диаграмма: приложение и внешние контрагенты", "P"),
];
const s3 = [
  H1("3. Диаграмма прецедентов (Задание 2)"),
  P("Актеры (Гость, Пользователь, Организатор, Модератор, Администратор, внешняя система KudaGo) расположены вне границы системы, прецеденты — внутри. Между актерами показано обобщение, между прецедентами — связи include, extend и обобщение.", { firstLine: 567, keepNext: true }),
  ...figure("img/n02_usecase.png", 2, "Диаграмма прецедентов приложения «Афиша 11»", "Диаграмма прецедентов с актерами, include, extend и обобщением", "L"),
];

// ---------- 4–7. Диаграммы действий ----------
const act = (num, heading, intro, file, cap, alt) => [
  H1(heading, true),
  P(intro, { firstLine: 567, keepNext: true, after: 80 }),
  imgPara(file, 680, 790, alt, num),
  caption(num, cap),
];
const s4 = [
  ...act(3, "4. Диаграмма действий: импорт данных (Задание 3)",
    "Участники: организатор или администратор, приложение и СУБД. Процесс завершается ошибкой при отсутствии прав или неверной структуре файла; после проверки параллельно формируется отчет об ошибках и записываются корректные строки.",
    "img/n03_act_import.png", "Диаграмма действий бизнес-процесса «Импорт данных из CSV / Excel» (Импорт_CSV)", "Диаграмма действий импорта данных"),
  ...act(4, "5. Диаграмма действий: аутентификация и авторизация (Задание 3)",
    "Участники: пользователь (гость), клиент PySide6, сервер FastAPI и СУБД. Показаны проверка формата данных, проверка пароля, выдача токена и определение роли; ошибки формата, недоступность сервера и неверные данные приводят к сообщению об ошибке.",
    "img/n04_act_auth.png", "Диаграмма действий бизнес-процесса «Аутентификация и авторизация» (Аутентификация)", "Диаграмма действий аутентификации"),
  ...act(5, "6. Диаграмма действий: оформление заказа билетов (Задание 3)",
    "Участники: пользователь, приложение и СУБД. Заказ не оформляется, если мероприятие недоступно; при нехватке билетов пользователь меняет количество; резервирование остатка и создание заказа выполняются параллельно.",
    "img/n05_act_order.png", "Диаграмма действий бизнес-процесса «Оформление заказа билетов» (Заказ)", "Диаграмма действий оформления заказа"),
  ...act(6, "7. Диаграмма действий: синхронизация с внешним API (Задание 3)",
    "Участники: администратор, приложение, СУБД и внешний API KudaGo. Если запись в кеше актуальна, запрос к API не выполняется; при ошибке ответа приложение работает с последними сохраненными данными.",
    "img/n06_act_sync.png", "Диаграмма действий бизнес-процесса «Синхронизация с внешним API и кеширование» (Синх_API)", "Диаграмма действий синхронизации с API"),
];

// ---------- 8–9. Таблицы операций и документов (альбомная) ----------
const opW = [1750, 2700, 1650, 1400, 2150, 2150, 1100, 2238];
const opHead = ["Диаграмма и номер на диаграмме", "Операция", "Исполнитель", "Как часто", "Входящие документы (основания)", "Исходящий документ", "Проводка", "Комментарий"];
const s5 = [
  H1("8. Описание операций (Задание 4)"),
  P("Номера операций совпадают с номерами на диаграммах действий. Бухгалтерские проводки в приложении не ведутся, поэтому в графе «Проводка» указано «Нет».", { firstLine: 567 }),
  ...["import", "auth", "order", "sync"].flatMap((k) => [
    tcap(ops[k].title), table(opW, opHead, ops[k].rows, { size: 17 }), gap(),
  ]),
];
const docW = [1650, 2250, 2300, 1550, 1450, 1850, 1950, 2138];
const docHead = ["Диаграмма и номер на диаграмме", "Составляемый документ (исходящий)", "Операция", "Кто составляет (исполнитель)", "Как часто", "Документы-основания (входящие)", "Реестр, в котором регистрируется документ", "Комментарий"];
const s6 = [
  H1("9. Описание документов (Задание 4)", true),
  P("Перечислены уникальные документы, создаваемые в ходе процессов; в качестве реестров использованы таблицы базы данных проекта.", { firstLine: 567 }),
  ...docs.tables.flatMap((t, i) => [tcap(t.title), table(docW, docHead, t.rows, { size: 17 }), ...(i < docs.tables.length - 1 ? [gap()] : [])]),
];

// ---------- 10. Заключение ----------
const s7 = [
  H1("10. Заключение"),
  body("В ходе практикума выполнено моделирование приложения «Афиша 11»: построены физическая диаграмма, диаграмма прецедентов и диаграммы действий четырех бизнес-процессов (импорт данных, аутентификация и авторизация, оформление заказа билетов, синхронизация с внешним API). Всего представлено 6 диаграмм."),
  body("Построенные модели, а также таблицы описания операций и документов служат основой для дальнейшей разработки приложения."),
];

const doc = new Document({
  creator: "", title: "Отчет по практикуму: UML-моделирование приложения «Афиша 11»",
  styles: {
    default: { document: { run: { font: FONT, size: 24 } } },
    paragraphStyles: [
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 28, bold: true, color: "000000" },
        paragraph: { spacing: { before: 120, after: 100 }, outlineLevel: 0, keepNext: true } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 26, bold: true, color: "000000" },
        paragraph: { spacing: { before: 160, after: 80 }, outlineLevel: 1, keepNext: true } },
      { id: "Caption", name: "Caption", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 22, italics: true, color: "000000" },
        paragraph: { alignment: AlignmentType.CENTER, spacing: { before: 40, after: 160 } } },
      { id: "TableCaption", name: "Table Caption", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 22, italics: true, color: "000000" },
        paragraph: { alignment: AlignmentType.LEFT, spacing: { before: 120, after: 80 }, keepNext: true } },
    ],
  },
  numbering: { config: [{ reference: "bullets", levels: [{ level: 0, format: LevelFormat.BULLET, text: "•",
    alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 720, hanging: 360 } } } }] }] },
  sections: [
    sec(portrait, [...title2, ...s1, ...s2], { titlePage: true }),
    sec(landscape, s3),
    sec(portrait, s4),
    sec(landscape, [...s5, ...s6]),
    sec(portrait, s7),
  ],
});

Packer.toBuffer(doc).then((buf) => {
  fs.mkdirSync(require("path").dirname(OUT), { recursive: true });
  fs.writeFileSync(OUT, buf);
  console.log("saved");
});
