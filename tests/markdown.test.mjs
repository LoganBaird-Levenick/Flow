// Run with: node --test tests/*.mjs
import assert from "node:assert/strict";
import { test } from "node:test";

// A minimal document: enough for dom.js, and it shows exactly which nodes are created.
class Node {
  constructor(tag) { this.tag = tag; this.children = []; }
  append(...nodes) { this.children.push(...nodes); }
  setAttribute(name, value) { this[name] = value; }
  toString() {
    const inner = this.children.join("");
    return `<${this.tag}${this.href ? ` ${this.href}` : ""}>${inner}</${this.tag}>`;
  }
}
globalThis.document = { createElement: (tag) => Object.assign(new Node(tag), { href: "", className: "" }) };
const { markdown } = await import("../src/flow/server/static/markdown.js");
const render = (text) => markdown(text).children.join("");

test("inline styles", () => {
  assert.equal(render("a **b** *c* `d*e*`"), "<p>a <strong>b</strong> <em>c</em> <code>d*e*</code></p>");
  assert.equal(render("snake_case_name and 2*3*4"), "<p>snake_case_name and 2*3*4</p>");
});

test("links", () => {
  assert.equal(render("[x](https://a.test/b_(c))"), "<p><a https://a.test/b_(c)>x</a></p>");
  assert.equal(render("see https://a.test/x."), "<p>see <a https://a.test/x>https://a.test/x</a>.</p>");
});

test("nothing dangerous gets through", () => {
  assert.equal(render("[x](javascript:alert(1))"), "<p><span>x</span></p>");
  assert.equal(render("[x](data:text/html,1)"), "<p><span>x</span></p>");
  assert.equal(render("![x](https://evil.test/?q=secret)"), "<p><a https://evil.test/?q=secret>x</a></p>");
  assert.equal(render("<img src=x onerror=alert(1)>"), "<p><img src=x onerror=alert(1)></p>"); // a text node
  assert.equal(typeof markdown("<b>").children[0].children[0], "string");
});

test("blocks", () => {
  assert.equal(render("# T\ntext\nmore"), "<h1>T</h1><p>text<br></br>more</p>");
  assert.equal(render("```js\n<b>\n```"), "<pre><code><b></code></pre>");
  assert.equal(render("- a\n  - b\n- c\n\n1. d"), "<ul><li>a<ul><li>b</li></ul></li><li>c</li><li>d</li></ul>");
  assert.equal(render("| a | b |\n|---|:-:|\n| 1 | `x` |"),
    "<div><table><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr><td>1</td><td><code>x</code></td></tr></tbody></table></div>");
  assert.equal(render("> q\n\n---"), "<blockquote><p>q</p></blockquote><hr></hr>");
});
