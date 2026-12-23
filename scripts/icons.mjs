// Takes the icons that the interface uses out of the Lucide set (https://lucide.dev, ISC licence).
//
//   npm pack lucide-static && tar xzf lucide-static-*.tgz
//   node scripts/icons.mjs package
import { readFileSync, writeFileSync } from "node:fs";

const NAMES = `
app-window arrow-left arrow-up bell bell-ring book-open bookmark briefcase-business calendar-days check chevron-down chevron-left
chevron-right circle-check coins external-link text-quote circle-exclamation-point circle-question-mark circle-x clipboard-paste clock
cloud cookie copy cpu download ellipsis eye eye-off file file-code file-spreadsheet file-text folder
gauge globe hand house id-card image inbox key-round landmark layout-grid languages list-checks loader-circle lock log-out mail menu
message-square monitor moon mouse-pointer-click newspaper palette panel-left paperclip pause pencil play plug plus puzzle
qr-code receipt refresh-cw repeat rotate-ccw scale scan-search search server settings shield shield-check shield-off smartphone
square sun table-2 tag
terminal trash upload user-key user-round users vault wallet webhook flask-conical x
film step-back step-forward file-down notebook-pen rows-3 circle-dot undo-2 send mic skip-forward list-plus user-plus
`.trim().split(/\s+/);

const folder = process.argv[2];
if (!folder) throw new Error("Say where the unpacked lucide-static package is.");
const nodes = JSON.parse(readFileSync(`${folder}/icon-nodes.json`));
const { version } = JSON.parse(readFileSync(`${folder}/package.json`));
const target = new URL("../src/flow/server/static/", import.meta.url);
const lines = NAMES.map((name) => {
  if (!nodes[name]) throw new Error(`There is no icon ${name}.`);
  return `  ${JSON.stringify(name)}: ${JSON.stringify(nodes[name])},`;
});
writeFileSync(new URL("icons.js", target), `// Made by scripts/icons.mjs from lucide-static ${version}. See icons-license.txt.\nexport const ICONS = {\n${lines.join("\n")}\n};\n`);
writeFileSync(new URL("icons-license.txt", target), readFileSync(`${folder}/LICENSE`));
console.log(`${NAMES.length} icons`);
