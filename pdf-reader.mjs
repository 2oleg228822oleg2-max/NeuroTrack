/** Extract PDF navigation without altering the source document. */
export async function makeOutline(doc, onProgress=()=>{}) {
  const out=[],outline=await doc.getOutline().catch(()=>null);
  const titleOf=v=>String(v||'').trim().replace(/\s+/g,' ');
  async function visit(items,depth=0){
    for(const item of items||[]){
      try{
        const dest=typeof item.dest==='string'?await doc.getDestination(item.dest):item.dest;
        const ref=dest?.[0]; const page=typeof ref==='number'?ref+1:ref?1+await doc.getPageIndex(ref):null;
        const title=titleOf(item.title);
        if(title&&page>=1&&page<=doc.numPages)out.push({title,page,depth:Math.min(depth,3)});
      }catch{}
      await visit(item.items,depth+1);
    }
  }
  await visit(outline);
  if(out.length>=2)return {method:'Закладки PDF',entries:out};
  const pageLabels=await doc.getPageLabels().catch(()=>null);
  function physical(n){const index=pageLabels?.indexOf(String(n));return index>=0?index+1:n}
  const rx=/^(?:\d{1,2}(?:\.\d{1,2}){0,3}\.?\s+|Приложение\s+|Термины\s+и\s+определения|Список\s+сокращений|Список\s+литературы)/i;
  async function lines(p){
    const text=await (await doc.getPage(p)).getTextContent();
    const rows=[];
    for(const x of text.items){
      if(typeof x.str!=='string'||!x.str.trim())continue;
      const y=x.transform?.[5]||0, last=rows.at(-1);
      if(last&&Math.abs(last.y-y)<2)last.text+=' '+x.str;
      else rows.push({y,text:x.str});
    }
    return rows.map(x=>titleOf(x.text));
  }
  const contents=[];
  for(let p=1;p<=Math.min(14,doc.numPages);p++){
    onProgress(p,doc.numPages);
    let pending='';
    for(const line of await lines(p).catch(()=>[])){
      if(rx.test(line))pending=line;
      else if(pending&&!/^\d+$/.test(line))pending+=' '+line;
      else if(pending)pending+=' '+line;
      if(pending.length>300){pending='';continue}
      const m=pending.match(/^(.+?)(?:\.{2,}|\s{1,})(\d{1,4})$/);
      if(!m)continue;
      const dest=physical(Number(m[2])),title=titleOf(m[1].replace(/\.{2,}$/,''));
      if(dest>=1&&dest<=doc.numPages&&title.length>5&&rx.test(title)){
        const n=title.match(/^\d+(?:\.\d+)*/)?.[0];
        contents.push({title,page:dest,depth:Math.min((n?.split('.').length||1)-1,3)});
      }
      pending='';
    }
  }
  const unique=a=>a.filter((x,i)=>a.findIndex(y=>y.title===x.title&&y.page===x.page)===i);
  if(contents.length>=3)return {method:'Оглавление из текстового слоя · сверить страницы',entries:unique(contents)};
  // Without bookmarks/printed contents, identify numbered headings conservatively.
  const detected=[];
  for(let p=1;p<=doc.numPages;p++){
    onProgress(p,doc.numPages);
    for(const line of await lines(p).catch(()=>[])){
      const m=line.match(/^(\d{1,2}(?:\.\d{1,2}){0,3})\.?\s+([А-ЯЁA-Z][^.!?]{4,145})$/u);
      if(!m)continue;
      if(!/(?:краткая информация|определение|этиологи|патогенез|эпидемиолог|кодирован|классификац|клиническая картина|диагности|жалобы|анамнез|обследован|исследован|лечени|реабилитац|профилактик|организац|диспансер|критери|показани)/i.test(m[2]))continue;
      detected.push({title:line,page:p,depth:Math.min(m[1].split('.').length-1,3)});
    }
  }
  const distinct=unique(detected);
  if(distinct.length)return {method:'Автоматически найденные заголовки · требуют сверки',entries:distinct};
  return {method:'Нет распознанного оглавления; доступны все страницы',entries:Array.from({length:doc.numPages},(_,i)=>({title:'Страница '+(i+1),page:i+1,depth:0}))};
}
