// Speaker notes of the internship deck as a Word document: a timing table, then one section per
// slide (title, section, time, what to say and the sources). Reads speaker_notes.json, which
// build_technical_slides.py writes when it moves the notes out of the deck.
//
//   node docs/presentation/technical/build_notes_docx.js
const fs = require("fs");
const path = require("path");
const {
  AlignmentType, BorderStyle, Document, Footer, HeadingLevel, Packer, PageNumber, Paragraph,
  ShadingType, Table, TableCell, TableRow, TextRun, WidthType,
} = require("docx");

const HERE = __dirname;
const notes = JSON.parse(fs.readFileSync(path.join(HERE, "speaker_notes.json"), "utf8"));
const OUT = path.join(HERE, "..", "ICPAC_Internship_Speaker_Notes.docx");
const GREEN = "0B5D33";
const GREY = "59636E";
const FONT = "Calibri";

const seconds = (t) => {
  if (!t) return 0;
  const [m, s] = t.split(":").map(Number);
  return m * 60 + s;
};
const clock = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
const appendix = (n) => n.section.toUpperCase().startsWith("APPENDIX");
const talk = notes.filter((n) => !appendix(n));
const total = talk.reduce((a, n) => a + seconds(n.time), 0);

const border = { style: BorderStyle.SINGLE, size: 4, color: "D5DDD8" };
const borders = { top: border, bottom: border, left: border, right: border };
const WIDTHS = [900, 2300, 4826, 1000]; // DXA, sum 9026 = A4 text width at 1 inch margins
const cell = (text, i, header) =>
  new TableCell({
    width: { size: WIDTHS[i], type: WidthType.DXA },
    borders,
    shading: header ? { fill: GREEN, type: ShadingType.CLEAR, color: "auto" } : undefined,
    margins: { top: 60, bottom: 60, left: 100, right: 100 },
    children: [new Paragraph({
      alignment: i === 0 || i === 3 ? AlignmentType.CENTER : AlignmentType.LEFT,
      children: [new TextRun({ text: String(text), bold: header, color: header ? "FFFFFF" : "1B2A22",
        size: 18, font: FONT })],
    })],
  });

const table = new Table({
  width: { size: 9026, type: WidthType.DXA },
  columnWidths: WIDTHS,
  rows: [
    new TableRow({ tableHeader: true,
      children: ["Slide", "Section", "Slide title", "Time"].map((t, i) => cell(t, i, true)) }),
    ...notes.map((n) => new TableRow({
      children: [n.slide, n.section || "", n.title || "(title slide)", n.time || "-"].map((t, i) => cell(t, i, false)),
    })),
  ],
});

const body = [];
body.push(new Paragraph({ heading: HeadingLevel.TITLE, children: [new TextRun("Speaker notes")] }));
body.push(new Paragraph({ spacing: { after: 120 }, children: [new TextRun({
  text: "AI and machine learning for Week-2 rainfall prediction in Eastern Africa", size: 26, color: GREEN, font: FONT })] }));
body.push(new Paragraph({ spacing: { after: 240 }, children: [new TextRun({
  text: `ICPAC internship presentation · ${notes.length} slides · about ${clock(total)} minutes of talk for slides 1–${talk.length}, then the appendix for questions`,
  color: GREY, font: FONT })] }));
body.push(new Paragraph({ heading: HeadingLevel.HEADING_1, children: [new TextRun("Timing")] }));
body.push(table);

let inAppendix = false;
for (const n of notes) {
  if (appendix(n) && !inAppendix) {
    inAppendix = true;
    body.push(new Paragraph({ heading: HeadingLevel.HEADING_1, pageBreakBefore: true,
      children: [new TextRun("Appendix: for questions")] }));
  } else if (n.slide === 1) {
    body.push(new Paragraph({ heading: HeadingLevel.HEADING_1, pageBreakBefore: true,
      children: [new TextRun("Slide by slide")] }));
  }
  body.push(new Paragraph({ heading: HeadingLevel.HEADING_2,
    children: [new TextRun(`Slide ${n.slide}: ${n.title || "Title slide"}`)] }));
  const meta = [n.section, n.time ? `about ${n.time}` : ""].filter(Boolean).join(" · ");
  if (meta) {
    body.push(new Paragraph({ spacing: { after: 80 }, children: [new TextRun({ text: meta, color: GREY, size: 20, font: FONT })] }));
  }
  if (n.title && n.slide > 1) {
    body.push(new Paragraph({ spacing: { after: 60 }, children: [
      new TextRun({ text: "Key message: ", bold: true, font: FONT, size: 22, color: GREEN }),
      new TextRun({ text: n.title, font: FONT, size: 22 })] }));
  }
  const text = n.notes || (n.slide === 1
    ? "Introduce yourself, your supervisor and the question: can AI and machine learning improve ICPAC's Week-2 (days 8 to 14) rainfall forecasts?"
    : "No notes for this slide.");
  body.push(new Paragraph({ spacing: { after: 200 }, children: [new TextRun({ text, font: FONT, size: 22 })] }));
}

const doc = new Document({
  styles: {
    default: { document: { run: { font: FONT, size: 22 } } },
    paragraphStyles: [
      { id: "Title", name: "Title", basedOn: "Normal", next: "Normal",
        run: { font: FONT, size: 48, bold: true, color: GREEN },
        paragraph: { spacing: { before: 0, after: 120 }, keepNext: true } },
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 32, bold: true, color: GREEN },
        paragraph: { spacing: { before: 240, after: 160 }, keepNext: true, outlineLevel: 0 } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 24, bold: true, color: "1B2A22" },
        paragraph: { spacing: { before: 240, after: 60 }, keepNext: true, outlineLevel: 1 } },
    ],
  },
  sections: [{
    properties: { page: { size: { width: 11906, height: 16838 },
      margin: { top: 1440, right: 1440, bottom: 1440, left: 1440 } } },
    footers: { default: new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER,
      children: [new TextRun({ children: ["Speaker notes · page ", PageNumber.CURRENT], color: GREY, size: 18, font: FONT })] })] }) },
    children: body,
  }],
});

Packer.toBuffer(doc).then((buf) => {
  fs.writeFileSync(OUT, buf);
  console.log(`written ${OUT}: ${notes.length} slides, ${clock(total)} of talk`);
});
