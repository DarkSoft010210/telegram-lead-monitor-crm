/** Import a reviewed Parcel ticket into this tab only. The original conversation is not part of the format. */
const fields = ["schema", "request_id", "language", "reason", "handbook", "summary"];
const reasons = new Map([
  ["individual", "Индивидуальный случай"], ["unknown", "Нет ответа в справочнике"],
  ["multiple", "Несколько тем"], ["ambiguous", "Нужно уточнение"],
]);
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
const month = /^\d{4}\.(?:0[1-9]|1[0-2])$/;
const contact = /@|(?:\d[ ().+-]*){5,}|https?:|www\.|(?:^|\s)t\.me\/|[\p{Cc}\p{Cf}\p{Cs}]/iu;
export const maxBytes = 4096;

export function parseTicket(text) {
  if (new TextEncoder().encode(text).length > maxBytes) throw new Error("size");
  let value;
  try {
    value = JSON.parse(text.replace(/^\uFEFF/, ""));
  } catch {
    throw new Error("json");
  }
  if (!value || Array.isArray(value) || typeof value !== "object" || Object.keys(value).length !== fields.length ||
      !fields.every(key => Object.hasOwn(value, key) && typeof value[key] === "string")) throw new Error("fields");
  if (value.schema !== "parcel.ticket.v1" || !uuid.test(value.request_id) || !month.test(value.handbook)
      || !reasons.has(value.reason) || !["ru", "en"].includes(value.language)) throw new Error("fields");
  const length = Array.from(value.summary).length;
  if (length < 8 || length > 240 || value.summary !== value.summary.trim().replace(/\s+/gu, " ")
      || contact.test(value.summary.normalize("NFKC"))) throw new Error("summary");
  return Object.freeze(Object.fromEntries(fields.map(key => [key, value[key]])));
}

export function preview(cards, ticket) {
  const prior = cards.find(card => card.ticket?.request_id === ticket.request_id);
  if (prior) {
    const same = fields.every(key => prior.ticket[key] === ticket[key]);
    return { state: same ? "repeat" : "conflict", card: prior };
  }
  if (cards.filter(card => card.ticket).length >= 30) throw new Error("limit");
  const category = reasons.get(ticket.reason);
  const title = Array.from(ticket.summary).length <= 67 ? ticket.summary
    : Array.from(ticket.summary).slice(0, 64).join("") + "…";
  const card = {
    id: Math.max(0, ...cards.map(c => c.id)) + 1,
    title, source_name: "Поддержка · " + ticket.language.toUpperCase(),
    text: ticket.summary, category, ticket, score: 0, urgency: "normal",
    user_status: "inbox", revision: 0, history: [],
  };
  return { state: "new", card };
}

export function accept(cards, ticket) {
  const checked = preview(cards, ticket);
  return { ...checked, cards: checked.state === "new" ? [...cards, checked.card] : cards };
}
