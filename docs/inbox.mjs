export const stages = new Map([
  ["inbox","Входящие"],["in_progress","В работе"],["done","Завершены"],["skipped","Отложены"]
]);
export const folders = new Map([...stages, ["hot","Важные"]]);
export const formatCode = id => "С-"+String(id).padStart(3,"0");

export function choices(cards, folder, search="") {
  const match=search.trim().toLowerCase();
  const active=item=>["inbox","in_progress"].includes(item.user_status);
  return cards.filter(item=>{
    const visible=folder==="hot" ? item.urgency==="hot" && active(item) : item.user_status===folder;
    return visible && [item.title,item.text,item.source_name,item.category,formatCode(item.id)]
      .some(part=>part.toLowerCase().includes(match));
  }).sort((a,b)=>{
    if (folder==="hot" && a.user_status!==b.user_status) return a.user_status==="in_progress"?-1:1;
    return Number(b.urgency==="hot")-Number(a.urgency==="hot") || b.score-a.score || b.id-a.id;
  });
}

export function change(item, field, value, expected) {
  if(item.revision!==expected) throw new Error("Stale revision");
  if (!(field==="user_status" && stages.has(value)) && !(field==="urgency" && ["hot","normal"].includes(value)))
    throw new Error("Unknown choice");
  if(item[field]===value) return item;
  const revision=expected+1;
  const entry={revision,field,previous:item[field],current:value};
  return {...item,[field]:value,revision,history:[...item.history,entry]};
}

export function describe(entry) {
  if(entry.field==="urgency") return entry.current==="hot"?"Отмечена как важная":"Снят флажок важности";
  return stages.get(entry.previous)+" → "+stages.get(entry.current);
}

const escapeCell=value=>{
  const clean=String(value).replace(/[\r\n]+/g," ").trim();
  return '"'+(/^[=+@-]/.test(clean)?"'":"")+clean.replaceAll('"','""')+'"';
};

export function csv(cards) {
  const rows=[["Код","Канал","Заявка","Раздел","Важная","Изменений"]];
  for(const card of [...cards].sort((a,b)=>a.id-b.id)) {
    rows.push([formatCode(card.id),card.source_name,card.title,stages.get(card.user_status),
      card.urgency==="hot"?"Да":"Нет",card.revision]);
  }
  return "\uFEFF"+rows.map(row=>row.map(escapeCell).join(";")).join("\r\n")+"\r\n";
}
