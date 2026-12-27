const headers={'X-Content-Type-Options':'nosniff'};
const officialHosts=new Set(['apicr.minzdrav.gov.ru','cr.minzdrav.gov.ru']);
async function original(request,id){
  if(!documentIds.has(id))return new Response('Unknown clinical document',{status:404});
  const url=new URL('https://apicr.minzdrav.gov.ru/api.ashx');url.searchParams.set('id',id);url.searchParams.set('op','GetClinrecPdf');
  let next=url;
  try{
    let response;
    for(let i=0;i<4;i++){
      response=await fetch(next.href,{redirect:'manual',headers:{Accept:'application/pdf, application/octet-stream'},signal:AbortSignal.timeout(35000)});
      if(response.status>=300&&response.status<400){const location=response.headers.get('Location');if(!location)throw Error('Missing redirect');next=new URL(location,next);if(next.protocol!=='https:'||!officialHosts.has(next.hostname))return new Response('Use the official link or import PDF',{status:502});continue}break;
    }
    if(!response?.ok)return new Response('Official source unavailable',{status:502});
    const type=response.headers.get('Content-Type')||'',length=Number(response.headers.get('Content-Length')||0);
    if(!/application\/(?:pdf|octet-stream)/i.test(type)||length>80*1024*1024)return new Response('Official source did not return a supported PDF',{status:502});
    return new Response(response.body,{headers:{...headers,'Content-Type':'application/pdf','Cache-Control':'private, no-store',...(length?{'Content-Length':String(length)}:{})}});
  }catch{return new Response('Official source unavailable; download or import PDF manually',{status:502})}
}
function serveAsset(path){const a=assets[path];if(!a)return null;const bytes=Uint8Array.from(atob(a[1]),s=>s.charCodeAt(0));return new Response(bytes,{headers:{...headers,'Content-Type':a[0],'Cache-Control':path==='/'?'no-store':'public, max-age=3600'}})}
export default {async fetch(request){
  const u=new URL(request.url);if(request.method!=='GET'&&request.method!=='HEAD')return new Response('Method not allowed',{status:405});
  const m=u.pathname.match(/^\/api\/clinical-pdf\/(\d+_\d+)$/);if(m)return original(request,m[1]);
  return serveAsset(u.pathname==='/index.html'?'/':u.pathname)||new Response('Not found',{status:404});
}}
