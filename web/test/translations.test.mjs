import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";

const dir = new URL("../src/strings/", import.meta.url);
const all = new Map();
const placeholders = (value) => [...value.matchAll(/\{(\w+)}/g)].map((match) => match[1]).sort();
for (const file of readdirSync(dir).filter((name) => name.endsWith(".ts"))) {
  const source = ts.createSourceFile(file, readFileSync(new URL(file, dir), "utf8"), ts.ScriptTarget.Latest);
  const pairs = [];
  function read(node) {
    if (ts.isPropertyAssignment(node) && ts.isArrayLiteralExpression(node.initializer)) {
      const key = node.name.getText(source);
      const pair = node.initializer.elements.map((piece) => piece.text);
      pairs.push([key, pair]);
      if (file !== "labels.ts") {
        assert(!all.has(key), file + " duplicates " + key);
        all.set(key, pair);
      }
    }
    ts.forEachChild(node, read);
  }
  read(source);
  test(file + " pairs and placeholders", () => {
    assert(pairs.length);
    for (const [key, pair] of pairs) {
      assert.equal(pair.length, 2, key);
      for (const value of pair) assert(value?.trim(), key);
      assert.deepEqual(placeholders(pair[0]), placeholders(pair[1]), key);
    }
  });
}
test("runtime label families are translated", () => {
  const aid = [
    "forgot",
    "confirm",
    "scenario",
    "deeper",
    "not_understood",
    "application",
    "obsolete",
    "procedure",
    "prerequisite",
  ];
  const families = {
    aid,
    feedback: ["support", "condition", "exception", "matched", "missing", "conflict", "uncertain"],
    whyAid: aid,
    kind: ["recall", "explain", "compare", "apply", "counterexample", "transfer"],
    format: ["advance", "retry", "simplify", "consolidate"],
    why: [
      "forgot",
      "due",
      "important",
      "repeated",
      "assisted",
      "miss",
      "new",
      "focus",
      "manual",
      "prerequisite",
    ],
    status: ["pending", "confirmed", "conflict", "stale", "invalid", "updated", "missing", "review"],
    pref: ["auto", "important", "reference", "once"],
    route: ["api", "compatible", "plan", "local"],
    operation: ["generate", "verify", "embed"],
    link: [
      "related",
      "analogy",
      "contrast",
      "application",
      "prerequisite",
      "derivation",
      "exception",
      "correction",
    ],
    decide: [
      "forgot",
      "confirm",
      "scenario",
      "deeper",
      "wrong",
      "mute",
      "not_understood",
      "application",
      "obsolete",
      "procedure",
      "prerequisite",
    ],
  };
  for (const [prefix, suffixes] of Object.entries(families))
    for (const value of suffixes) {
      const key = prefix + "_" + value;
      assert(all.has(key), key);
    }
});
