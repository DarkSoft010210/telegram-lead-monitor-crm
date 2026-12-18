import test from "node:test";
import { strict as assert } from "node:assert";
import { readFileSync } from "node:fs";
import { accept, maxBytes, parseTicket, preview } from "../docs/ticket.mjs";
import { change, choices, csv } from "../docs/inbox.mjs";

const read = name => readFileSync(new URL("../docs/" + name, import.meta.url), "utf8");
const { cards } = JSON.parse(read("inbox.json"));
const ticket = parseTicket(read("parcel-ticket.json"));
const patch = overrides => parseTicket(JSON.stringify({ ...ticket, ...overrides }));

test("preview does not add a card and replay preserves operator decisions", () => {
  const check = preview(cards, ticket);
  assert.equal(check.state, "new");
  assert.equal(cards.length, 6);
  const first = accept(cards, ticket);
  assert.equal(first.cards.length, 7);
  const active = change(first.card, "user_status", "in_progress", 0);
  const edited = [...cards, active];
  const replay = accept(edited, parseTicket("\uFEFF" + read("parcel-ticket.json")));
  assert.equal(replay.state, "repeat");
  assert.equal(replay.card, active);
  assert.equal(replay.card.history.length, 1);
  assert.equal(choices(replay.cards, "in_progress", "Поддержка").length, 1);
  assert.ok(csv(replay.cards).includes("Коробка помята"));
  assert.equal(replay.cards, edited);
});

test("data changed under a known ID never replaces the existing card", () => {
  const first = accept(cards, ticket);
  for (const change of [{ language: "en" }, { reason: "unknown" }, { summary: "Другая заявка" }, { handbook: "2027.01" }]) {
    const conflict = accept(first.cards, patch(change));
    assert.equal(conflict.state, "conflict");
    assert.equal(conflict.cards, first.cards);
    assert.equal(conflict.card.ticket.summary, ticket.summary);
  }
  const fresh = patch({ request_id: "00000000-0000-4000-8000-000000000001" });
  assert.equal(accept(first.cards, fresh).cards.length, 8);
});

test("unknown fields, malformed tickets, unsafe summaries and oversized files fail before import", () => {
  for (const problem of [{ schema:"new" }, { language:"fr" }, { reason:"invalid" }, { request_id:"1" },
    { handbook:"2026.99" }, { phone:"secret" }, { summary:9 }, { summary:"A".repeat(241) },
    { summary:"Номер 9 000-000" }, { summary:"example@example.test" }, { summary:"https://example.test" },
    { summary:" С пробелом" }, { summary:"Новая\nстрока" }, { summary:"Невидимый\u200bзнак" }]) {
    assert.throws(() => patch(problem), /fields|summary/);
  }
  for (const item of ["no json", "false", "null", "[]", "{}", '{"schema":"parcel.ticket.v1"}']) {
    assert.throws(() => parseTicket(item), /json|fields/);
  }
  assert.throws(() => parseTicket("я".repeat(maxBytes / 2 + 1)), /size/);
  assert.equal(cards.length, 6);
});

test("limit applies only to new tickets and leaves existing tickets readable", () => {
  let list = cards;
  for (let n = 1; n <= 30; n++) {
    const row = patch({ request_id:"00000000-0000-4000-a000-" + String(n).padStart(12, "0") });
    list = accept(list, row).cards;
  }
  assert.throws(() => preview(list, ticket), /limit/);
  assert.equal(accept(list, list.at(-1).ticket).state, "repeat");
  assert.equal(list.length, 36);
});
