import {stages,folders,formatCode,choices,change,describe,csv} from "./inbox.mjs";
import {accept,maxBytes,parseTicket,preview} from "./ticket.mjs";

const el=id=>document.getElementById(id);
const put=(id,t)=>{ el(id).textContent=t; };
const make=(tag,text)=>{
  const item=document.createElement(tag);
  item.textContent=text;
  return item;
};
const pressed=(button,y)=>button.setAttribute("aria-pressed",String(y));
const mobile=matchMedia("(max-width: 760px)");

function start(raw) {
  let cards,folder,active,version,url;
  const tabs=new Map();
  const panes=document.querySelector(".panes");
  for (const [key,label] of stages) el("stage").append(new Option(label,key));
  for (const [key,label] of folders) {
    const button=make("button",label);
    button.type="button";
    button.append(make("span",""));
    button.onclick=()=>{
      folder=key;
      active=null;
      el("filter").value="";
      panes.classList.remove("reading");
      put("feedback","");
      refresh();
    };
    tabs.set(key,button);
    el("folders").append(button);
  }

  function detail(item) {
    version=item.revision;
    put("number",formatCode(item.id));
    put("channel",item.source_name);
    put("subject",item.ticket ? item.category : item.title);
    put("message",item.text);
    el("message").lang=item.ticket?.language ?? "ru";
    el("origin").hidden=!item.ticket;
    put("origin",item.ticket ? "Справочник "+item.ticket.handbook+" · Заявка "+item.ticket.request_id : "");
    const hot=item.urgency==="hot";
    put("priority","Важная");
    pressed(el("flag"),hot);
    el("stage").value=item.user_status;
    el("change").disabled=true;
    const history=el("journal");
    history.replaceChildren();
    for (const entry of [...item.history].reverse()) {
      history.append(make("li",describe(entry)));
    }
    history.append(make("li","Получена заявка · "+item.source_name));
  }

  function syncURL() {
    const query=new URLSearchParams();
    if (folder!=="inbox") query.set("view",folder);
    const shared=raw.cards.some(item=>item.id===active);
    if (shared && (!mobile.matches || panes.classList.contains("reading"))) query.set("request",active);
    history.replaceState(null,"",location.pathname+(query.size?"?"+query:""));
  }

  function refresh() {
    for(const [key,button] of tabs) {
      pressed(button,folder===key);
      button.querySelector("span").textContent=choices(cards,key).length;
    }
    const queue=el("queue");
    queue.replaceChildren();
    const rows=choices(cards,folder,el("filter").value);
    const card=rows.find(item=>item.id===active)||rows[0];
    active=card?.id;
    el("missing").hidden=Boolean(card);
    el("panel").hidden=!card;
    el("empty").hidden=Boolean(card);
    for(const item of rows) {
      const row=document.createElement("button");
      row.type="button";
      row.dataset.id=item.id;
      const meta=make("span",item.source_name);
      meta.append(make("span",formatCode(item.id)));
      const title=make("strong",item.title);
      if (item.ticket) title.lang=item.ticket.language;
      const category=make("small",item.category);
      if (item.urgency==="hot") {
        category.append(make("span","Важная"));
      }
      pressed(row,active===item.id);
      row.append(meta,title,category);
      row.onclick=()=>{
        panes.classList.add("reading");
        active=item.id;
        put("feedback","");
        refresh();
        if (mobile.matches) el("subject").focus();
        else document.querySelector('#queue [aria-pressed=true]').focus({preventScroll:true});
      };
      queue.append(row);
    }
    if(card) detail(card);
    else panes.classList.remove("reading");
    syncURL();
    if(url) URL.revokeObjectURL(url);
    url=URL.createObjectURL(new Blob([csv(cards)],{type:"text/csv;charset=utf-8"}));
    el("save").href=url;
  }

  function commit(field,value) {
    const index=cards.findIndex(c=>c.id===active);
    if(index<0) return;
    const changed=change(cards[index],field,value,version);
    cards[index]=changed;
    if(!choices(cards,folder,el("filter").value).some(r=>r.id===active)) {
      folder=changed.user_status;
      el("filter").value="";
    }
    refresh();
    put("feedback",formatCode(active)+" · "+describe(changed.history.at(-1)));
  }

  function reset(first=false) {
    cards=structuredClone(raw.cards);
    const params=new URLSearchParams(first?location.search:"");
    folder=folders.has(params.get("view"))?params.get("view"):"inbox";
    active=Number(params.get("request"));
    const match=cards.find(c=>c.id===active);
    if(match && !choices(cards,folder).some(c=>c.id===active)) folder=match.user_status;
    panes.classList.toggle("reading",Boolean(match));
    el("filter").value="";
    refresh();
    put("feedback",first?"":"Исходные шесть заявок восстановлены.");
  }

  function showImport(replay) {
    const records=raw[replay?"replay":"initial"];
    const labels={created:"Добавлена",same_url:"Ссылка уже есть",same_text:"Текст совпал"};
    const added=records.filter(r=>r.result==="created").length;
    put("batch","Новых — "+added+" из "+records.length+". В исходном наборе — "+raw.cards.length+".");
    put("detail",replay?"Повторный запуск в SQLite не создал новых карточек. Сохранённые в этой вкладке статусы остались на месте.":
      "В первой выгрузке восемь обращений. CRM сверила их по исходной ссылке и тексту сообщения.");
    el("decisions").replaceChildren();
    for(const record of records) {
      const li=document.createElement("li");
      const title=make("strong",record.title);
      title.append(make("small",record.source));
      li.append(title,make("span",labels[record.result]));
      li.dataset.result=record.result;
      el("decisions").append(li);
    }
    put("repeat",replay?"К первому импорту":"Показать повторный импорт");
    el("repeat").onclick=()=>showImport(!replay);
  }

  const transfer=el("transfer");
  let pending=null, attempt=0;
  const problems={
    size:"Файл больше 4 КБ. Выберите одну карточку JSON.",
    json:"Не удалось прочитать JSON. Проверьте файл и его кодировку.",
    fields:"Ждём карточку parcel.ticket.v1 из справочной «Посылка». Проверьте формат и поля.",
    summary:"Проверьте описание. Нужен учебный текст без ссылок, контактов и скрытых символов.",
    limit:"В этой вкладке уже 30 обращений из поддержки. Скачайте CSV перед сбросом.",
  };
  function clearTransfer() {
    attempt++;
    pending=null;
    el("ticket").value="";
    el("preview").hidden=true;
    el("accept").disabled=true;
    for (const id of ["load-status","metadata","summary","previous","result"]) put(id,"");
  }
  async function loadTicket(file) {
    clearTransfer();
    const seq=attempt;
    put("load-status","Проверяем файл…");
    try {
      if (file.size>maxBytes) throw new Error("size");
      const bytes=await file.arrayBuffer();
      if (seq!==attempt || !transfer.open) return;
      const ticket=parseTicket(new TextDecoder("utf-8",{fatal:true}).decode(bytes));
      const {state,card}=preview(cards,ticket);
      pending=ticket;
      put("metadata",[ticket.language.toUpperCase(),"Справочник "+ticket.handbook,ticket.request_id.slice(0,8)].join(" · "));
      put("summary",ticket.summary);
      el("summary").lang=ticket.language;
      const id=formatCode(card.id);
      const conflict=state==="conflict";
      el("existing").hidden=!conflict;
      put("previous",conflict ? card.text : "");
      const differences=conflict ? [
        ["summary","описание"],["reason","причина"],["handbook","версия справочника"],["language","язык"],
      ].filter(([key])=>ticket[key]!==card.ticket[key]).map(([,label])=>label).join(", ") : "";
      const result=state==="new" ? "Карточка появится во «Входящих». В CSV войдёт заголовок из описания." :
        conflict ? "У "+id+" тот же номер. Отличия — "+differences+". Исходная карточка сохранена." :
        "Уже в очереди · "+id+" · "+stages.get(card.user_status)+". Статус и история сохранятся.";
      put("result",result);
      put("accept",state==="new" ? "Добавить в очередь" : "Открыть "+id);
      put("load-status","");
      el("preview").hidden=false;
      el("accept").disabled=false;
      el("accept").focus();
    } catch (error) {
      if (seq===attempt && transfer.open) put("load-status",problems[error.message] || problems.json);
    }
  }
  el("support").onclick=()=>{clearTransfer();transfer.showModal();};
  el("leave").onclick=()=>transfer.close();
  transfer.onclose=clearTransfer;
  el("choose").onclick=()=>el("ticket").click();
  el("ticket").onchange=()=>{
    const file=el("ticket").files[0];
    if (file) loadTicket(file);
  };
  el("sample").onclick=async()=>{
    clearTransfer();
    const seq=attempt;
    put("load-status","Открываем пример…");
    try {
      const response=await fetch("./parcel-ticket.json");
      if (!response.ok) throw new Error("sample");
      const sample=await response.blob();
      if (seq===attempt && transfer.open) await loadTicket(sample);
    } catch {
      if (seq===attempt && transfer.open) put("load-status","Пример не загрузился. Выберите локальный файл.");
    }
  };
  el("accept").onclick=()=>{
    if (!pending || !transfer.open) return;
    const result=accept(cards,pending);
    pending=null;
    cards=result.cards;
    active=result.card.id;
    folder=result.card.user_status;
    el("filter").value="";
    panes.classList.add("reading");
    transfer.close();
    refresh();
    put("feedback",formatCode(active)+(result.state==="new"?" · Добавлено из справочной":" · Исходная карточка без изменений"));
    el("subject").focus();
    el("panel").scrollIntoView({block:"nearest"});
  };

  el("stage").onchange=()=>{
    el("change").disabled=el("stage").value===cards.find(c=>c.id===active)?.user_status;
  };
  el("change").onclick=()=>commit("user_status",el("stage").value);
  el("flag").onclick=()=>commit("urgency",cards.find(c=>c.id===active).urgency==="hot"?"normal":"hot");
  el("filter").oninput=()=>{put("feedback","");refresh();};
  el("back").onclick=()=>{
    panes.classList.remove("reading");
    syncURL();
    document.querySelector('#queue [aria-pressed=true]')?.focus();
  };
  el("imports").onclick=()=>{showImport(false);el("import-log").showModal();};
  el("restart").onclick=()=>reset();
  el("close").onclick=()=>el("import-log").close();
  mobile.addEventListener("change",syncURL);
  el("support").disabled=el("restart").disabled=el("imports").disabled=false;
  el("status").hidden=true;
  el("desk").hidden=false;
  reset(true);
}

try {
  const response=await fetch("./inbox.json");
  if(!response.ok) throw new Error("Missing sample");
  const raw=await response.json();
  if(raw.cards?.length!==6||raw.initial?.length!==8||raw.replay?.length!==8) throw new Error("Missing events");
  start(raw);
} catch {
  el("status").hidden=false;
  el("desk").hidden=true;
  put("status","Не удалось открыть учебную очередь. Обновите страницу.");
}
