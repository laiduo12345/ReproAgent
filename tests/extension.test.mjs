import test from "node:test";
import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { cleanLink, compose, instance, matches } from "../apps/extension/submission.mjs";

test("only server origins are accepted", () => {
  assert.equal(instance("https://192.168.1.100:8443/"), "https://192.168.1.100:8443");
  assert.equal(instance("http://192.168.1.100:8020/"), "http://192.168.1.100:8020");
  for (const input of ["ftp://example.org", "http://x:y@host", "http://site.com/foo", "https://x:y@site.com", "https://site.com/foo"]) {
    assert.throws(() => instance(input));
  }
});

test("keeps reply and optional selection, strips credentials", () => {
  const link = cleanLink("https://x:y@github.com/org/name/issues/1?token=secret#issuecomment-42");
  assert.equal(link, "https://github.com/org/name/issues/1#issuecomment-42");
  assert.equal(cleanLink("chrome://extensions/"), "");
  assert.equal(compose({ link, instruction: "  说明问题 ", quote: "answer" }),
    "来源网址 " + link + "\n\n说明问题\n\n[网页摘录]\nanswer");
});

test("a matching id with a different body is not a successful submission", async () => {
  const pending = { id: randomUUID(), prompt: "extract 中文" };
  const receipt = { task_id: pending.id.replaceAll("-", ""),
    payload_hash: createHash("sha256").update(pending.prompt).digest("hex") };
  assert.equal(await matches(receipt, pending), true);
  assert.equal(await matches(receipt, { ...pending, prompt: "other" }), false);
  assert.equal(await matches(receipt, { ...pending, id: randomUUID() }), false);
});
