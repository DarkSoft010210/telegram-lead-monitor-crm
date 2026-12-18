import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

import {change,choices,csv,describe,folders} from "../docs/inbox.mjs";

const fixture=()=>JSON.parse(readFileSync(new URL("../docs/inbox.json",import.meta.url)));

test("view counts and urgency order agree with the database",()=>{
  const {cards,counts}=fixture();
  for(const key of folders.keys()) assert.equal(choices(cards,key).length,counts[key]);
  assert.deepEqual(choices(cards,"hot").map(c=>c.id),[4,1]);
  assert.deepEqual(choices(cards,"inbox").map(c=>c.id),[1,5,3,2]);
  assert.equal(choices(cards,"inbox","мОнТаЖник")[0].id,2);
  assert.equal(choices(cards,"inbox","  Почта ").length,2);
});

test("actions update counts, preserve original data and reject stale edits",()=>{
  const {cards}=fixture();
  const updated=change(cards[0],"user_status","done",0);
  assert.equal(cards[0].user_status,"inbox");
  assert.equal(choices([updated],"hot").length,0);
  assert.equal(choices([updated],"done").length,1);
  assert.equal(describe(updated.history[0]),"Входящие → Завершены");
  assert.equal(change(updated,"user_status","done",1),updated);
  assert.throws(()=>change(updated,"urgency","normal",0));
  assert.throws(()=>change(updated,"user_status","unknown",1));
  assert.throws(()=>change(updated,"id",5,1));
});

test("CSV includes every card once and quotes cells",()=>{
  const {cards}=fixture();
  cards[0].title='=SUM(A1:A2); "test"';
  const lines=csv(cards).trim().split("\r\n");
  assert.equal(lines.length,7);
  assert.ok(lines[1].includes('"\'=SUM(A1:A2); ""test"""'));
  assert.ok(lines[4].includes('"В работе"'));
});

test("a repeat import creates no new request",()=>{
  const {initial,replay}=fixture();
  assert.equal(initial.filter(d=>d.result==="created").length,6);
  assert.equal(replay.filter(d=>d.result==="created").length,0);
  assert.equal(initial.filter(d=>d.result==="same_text").length,1);
  assert.equal(initial.filter(d=>d.result==="same_url").length,1);
});
