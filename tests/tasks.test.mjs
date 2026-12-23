import assert from "node:assert/strict";
import { test } from "node:test";
import { describe, plain } from "../src/flow/server/static/tasks.js";
import { columns } from "../src/flow/server/static/windows.js";

test("steps in words", () => {
  const cases = {
    'goto("https://www.example.com/")': "Opens example.com",
    'goto("https://duckduckgo.com/?q=two+words%21")': "Searches for “two words!”",
    'search("two words")': "Searches for “two words”",
    'search_web("two words")': "Searches for “two words”",
    "goto(url)": "Opens a page",
    'fill(12, "hello", submit=True)': "Types “hello”",
    'fill("[7]", "flask", submit=True)': "Types “flask”",
    "click([21])": "Clicks",
    'import time\ntext = read("price")': "Looks for “price” on the page",
    "print(read())": "Reads the page",
    "# Collect all prices\nx = 1": "Collect all prices",
    "import json": "import json",
    "": "",
  };
  for (const [code, words] of Object.entries(cases)) assert.equal(String(describe(code)), words, code);
  const page = 'Toner [15] link "No" [5] button "Buy now" [6] textbox "Search"\n[7] link "Help\nSee"';
  assert.equal(describe("click(5)", page), "Clicks “Buy now”");
  assert.equal(describe("click('[7]')", page), "Clicks “Help”");
  assert.equal(describe("click(1)", page), "Clicks");
  assert.equal(describe("df = pd.read_csv('a')").isCode, true);
  assert.equal(describe("goto('a')").isCode, undefined);
});

test("answers in one line", () => {
  assert.equal(plain("**Django**: see [the page](https://x.test/a_b)\n\n- `one_two`\n- three"), "Django: see the page one_two three");
  assert.equal(plain("| A | B |\n|---|---|\n| [Django](https://pyp"), "A B Django");
  assert.equal(plain("| 1 | [Starl"), "1 Starl");
  assert.equal(plain(null), "");
});

test("browsers get as much room as there is", () => {
  const best = (count, width, height) => columns(count, width, height, 1.6, 30, 12).best;
  assert.equal(best(1, 1000, 800), 1);
  assert.equal(best(2, 1000, 800), 1);
  assert.equal(best(2, 1600, 700), 2);
  assert.equal(best(4, 1000, 800), 2);
  assert.equal(best(16, 1000, 800), 4);
});
