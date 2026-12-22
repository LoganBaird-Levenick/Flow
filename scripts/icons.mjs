// Takes the icons that the interface uses out of the Lucide set (https://lucide.dev, ISC licence).
//
//   npm pack lucide-static && tar xzf lucide-static-*.tgz
//   node scripts/icons.mjs package
import { readFileSync, writeFileSync } from "node:fs";

const NAMES = `
app-window arrow-left arrow-up bell bell-ring book-open bookmark briefcase-business calendar-clock camera
check chevron-down chevron-right circle-check circle-exclamation-point circle-question-mark circle-x clipboard-paste clock cloud
cookie copy cpu download ellipsis external-link eye eye-off file file-code file-spreadsheet file-text folder gauge
globe hand house image inbox key-round keyboard languages layout-grid link list-checks loader-circle
lock log-in log-out mail menu message-square monitor moon mouse-pointer-click newspaper palette panel-left
paperclip pause pencil play plug plus puzzle receipt repeat rotate-cw scale search server settings shield-check
shield-off smartphone square sun table-2 tag terminal text-cursor-input trash undo-2 upload user-round users
webhook x zoom-in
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
