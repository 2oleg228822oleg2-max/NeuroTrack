#!/usr/bin/env python3
"""NeuroTrack's local document ingestion service. No clinical decision logic."""
from __future__ import annotations
import argparse, datetime as dt, gzip, hashlib, json, os, re, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
import fitz

ROOT = Path(__file__).resolve().parent
CATALOG = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
RECORDS = CATALOG["records"]
DOCS = {r["doc_id"]: r for r in RECORDS}
CACHE = ROOT / "cache"
MAX_BYTES = 90 * 1024 * 1024
PDF_ROOT = "https://apicr.minzdrav.gov.ru/api.ashx"
ALLOWED_HOSTS = {"apicr.minzdrav.gov.ru", "cr.minzdrav.gov.ru"}
ID_RE = re.compile(r"^[0-9]+_[0-9]+$")
LOCK = threading.RLock()
JOB = {"running": False, "total": 0, "done": 0, "current": "", "errors": {}, "finished_at": None}
# Preserve section offsets rather than automatically creating medical recommendations.
HEADINGS = [
    ("overview", r"1[.\s]+(?:Краткая информация|Общие сведения)"),
    ("epidemiology", r"1\.3[.\s]+Эпидемиологи"),
    ("classification", r"1\.5[.\s]+Классификаци"),
    ("diagnostics", r"2[.\s]+Диагностик"),
    ("treatment", r"3[.\s]+Лечени"),
    ("rehab", r"4[.\s]+(?:Медицинская реабилитация|Реабилитаци)"),
    ("prevention", r"5[.\s]+Профилактик"),
    ("organization", r"6[.\s]+Организаци"),
    ("other", r"7[.\s]+Дополнительная информация"),
    ("algorithms", r"Приложение\s+[БB](?:[.\s]|$)"),
]
PATTERNS = [(k, re.compile("^" + v, re.I)) for k, v in HEADINGS]

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def pdf_url(doc_id):
    if doc_id not in DOCS:
        raise ValueError("Unknown version")
    return f"{PDF_ROOT}?id={doc_id}&op=GetClinrecPdf"

def clean_line(line):
    return re.sub(r"\s+", " ", line).strip()

def title_tokens(t):
    return {w for w in re.findall(r"[а-яёa-z0-9]{4,}", t.lower().replace("ё","е")) if w not in {
        "клинические","рекомендации","заболевания","состояния","взрослых","детей","другие","синдромом"}}

def scan_document(data, record, origin, with_text=False):
    if len(data) > MAX_BYTES or not data.startswith(b"%PDF-"):
        raise ValueError("Ответ не является PDF или превышает лимит 90 МБ")
    with fitz.open(stream=data, filetype="pdf") as pdf:
        if pdf.is_encrypted or not pdf.page_count:
            raise ValueError("PDF зашифрован или пуст")
        if pdf.page_count > 1500:
            raise ValueError("Превышено допустимое число страниц")
        texts = [page.get_text("text", sort=True) for page in pdf]
        first = " ".join(texts[:3])
        wanted = title_tokens(record["title"])
        got = title_tokens(first)
        title_score = len(wanted & got) / max(1, len(wanted))
        year_match = str(record["year"]) in first
        text_pages = sum(len(t.strip()) >= 40 for t in texts)
        flags = []
        if title_score < 0.60: flags.append("Заголовок не подтверждён по первым страницам")
        if not year_match: flags.append("Год редакции не подтверждён по первым страницам")
        if record.get("expected_pages") and pdf.page_count != record["expected_pages"]:
            flags.append("Количество страниц отличается от каталога")
        if text_pages < 0.5 * pdf.page_count: flags.append("Недостаточно текстового слоя; требуется OCR или сверка")
        # Prefer document bookmarks, with strict heading matching; otherwise scan candidate lines.
        bookmarks = []
        for level, title, page in pdf.get_toc():
            if page < 1 or page > pdf.page_count:
                continue
            for key, pattern in PATTERNS:
                if pattern.match(clean_line(title)):
                    bookmarks.append((key, page, clean_line(title), "bookmark"))
                    break
        found = list(bookmarks)
        seen = {key for key, _, _, _ in found}
        for num, t in enumerate(texts, 1):
            # Skip table of contents page if it has several dotted leaders.
            if len(re.findall(r"\.{3,}\s*\d+", t)) >= 2 or re.search(r"^\s*(Оглавление|Содержание)\s*$", t, re.M | re.I):
                continue
            for line in t.splitlines():
                line = clean_line(line)
                if len(line) > 250 or re.search(r"\.{3,}\s*\d+$", line): continue
                for key, pattern in PATTERNS:
                    if key not in seen and pattern.match(line):
                        found.append((key, num, line, "heading_candidate")); seen.add(key); break
        found.sort(key=lambda x: (x[1], list(k for k,_ in HEADINGS).index(x[0])))
        # Page anchors only, not inferred section text boundaries; avoid truncated medical recommendations.
        sections = [{"key": k, "page": n, "heading": title, "method": method} for k,n,title,method in found]
        if not sections: flags.append("Заголовки не распознаны автоматически")
        meta = {"doc_id": record["doc_id"], "title":record["title"], "year":record["year"],
                "source_url":pdf_url(record["doc_id"]), "profile_url":record["profile_url"],
                "origin":origin, "sha256":hashlib.sha256(data).hexdigest(),
                "pages":pdf.page_count, "size_bytes":len(data), "text_pages":text_pages,
                "title_match":round(title_score,3), "year_match":year_match,
                "flags":flags, "sections":sections, "status":"needs_review" if flags else "parsed",
                "retrieved_at":now(), "clinical_review":False}
        return (meta, texts) if with_text else meta

def meta_path(doc_id): return CACHE / (doc_id + ".json")
def local_pdf(doc_id): return CACHE / (doc_id + ".pdf")
def index_path(doc_id): return CACHE / (doc_id + ".pages.json.gz")
def atomic_write(path, data):
    tmp = path.with_suffix(path.suffix+".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)

def store_document(doc_id, data, origin):
    meta, texts = scan_document(data, DOCS[doc_id], origin, with_text=True)
    CACHE.mkdir(exist_ok=True)
    with LOCK:
        atomic_write(local_pdf(doc_id), data)
        atomic_write(index_path(doc_id), gzip.compress(json.dumps({"sha256":meta["sha256"],"texts":texts},ensure_ascii=False).encode("utf-8")))
        atomic_write(meta_path(doc_id), json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
    return meta

def get_meta(doc_id):
    if doc_id not in DOCS: return None
    with LOCK:
        try:
            if not local_pdf(doc_id).exists(): return None
            m=json.loads(meta_path(doc_id).read_text(encoding="utf-8"))
            if m.get("doc_id")==doc_id and local_pdf(doc_id).stat().st_size==m.get("size_bytes"): return m
        except (OSError,ValueError):
            return None

def identify_pdf(data):
    """Conservative match: exact page count and year, distinctive title, unique candidate."""
    if len(data)>MAX_BYTES or not data.startswith(b"%PDF-"):
        raise ValueError("Требуется PDF до 90 МБ")
    with fitz.open(stream=data,filetype="pdf") as pdf:
        if pdf.is_encrypted or not 1<=pdf.page_count<=1500:
            raise ValueError("PDF недоступен или слишком велик")
        first=" ".join(pdf[i].get_text("text",sort=True) for i in range(min(3,pdf.page_count)))
        got=title_tokens(first)
        options=[]
        for doc_id,r in DOCS.items():
            wanted=title_tokens(r["title"])
            score=len(wanted & got)/max(1,len(wanted))
            if r["expected_pages"]==pdf.page_count and str(r["year"]) in first and score>=0.60:
                options.append({"doc_id":doc_id,"title":r["title"],"year":r["year"],"title_score":round(score,3)})
        options.sort(key=lambda x:x["title_score"],reverse=True)
        return options

def auto_import(data):
    candidates=identify_pdf(data)
    if len(candidates)!=1 or candidates[0]["title_score"]<0.85:
        return {"result":"unmatched","candidates":candidates,"message":"Не удалось однозначно определить редакцию. Сохранение отменено."}
    doc_id=candidates[0]["doc_id"]
    with LOCK:
        existing=get_meta(doc_id)
        if existing:
            same=existing["sha256"]==hashlib.sha256(data).hexdigest()
            return {"result":"duplicate" if same else "conflict","doc_id":doc_id,"title":DOCS[doc_id]["title"],"message":"PDF уже сохранён" if same else "Другая копия редакции уже сохранена. Автоматическая замена запрещена."}
        meta=store_document(doc_id,data,"user_supplied_pdf")
    return {"result":"imported","doc_id":doc_id,"title":meta["title"],"flags":meta["flags"],"message":"Добавлено для проверки"}

def normalized(s):
    return re.sub(r"\s+"," ",s.casefold().replace("ё","е")).strip()

def read_index(doc_id,meta):
    try:
        index=json.loads(gzip.decompress(index_path(doc_id).read_bytes()))
        if index["sha256"]==meta["sha256"]:return index["texts"]
    except (OSError,ValueError,KeyError):
        pass
    with fitz.open(local_pdf(doc_id)) as pdf:
        texts=[p.get_text("text",sort=True) for p in pdf]
    atomic_write(index_path(doc_id),gzip.compress(json.dumps({"sha256":meta["sha256"],"texts":texts},ensure_ascii=False).encode("utf-8")))
    return texts

def search_documents(query,doc_id=None):
    query=normalized(query)
    if not 3<=len(query)<=120:raise ValueError("Введите от 3 до 120 символов")
    if doc_id and doc_id not in DOCS:raise ValueError("Неизвестный документ")
    results=[];total=0;indexed=0;skipped=[]
    with LOCK:
        for id in ([doc_id] if doc_id else DOCS):
            meta=get_meta(id)
            if not meta:continue
            try:texts=read_index(id,meta)
            except Exception:
                skipped.append(id);continue
            indexed+=1
            for i, original in enumerate(texts,1):
                display=re.sub(r"\s+"," ",original).strip()
                hay=normalized(display)
                offset=hay.find(query)
                if offset<0:continue
                total+=1
                if len(results)>=100:continue
                start=max(0,offset-100);end=min(len(display),offset+len(query)+130)
                sections=meta.get("sections",[])
                page_sections=[x for x in sections if x["page"]<=i]
                results.append({"doc_id":id,"title":meta["title"],"year":meta["year"],"page":i,
                    "snippet":("…" if start else "")+display[start:end]+("…" if end<len(display) else ""),
                    "heading":page_sections[-1]["heading"] if page_sections else None,
                    "origin":meta["origin"],"status":meta["status"]})
    return {"query":query,"results":results,"total":total,"indexed":indexed,"skipped":skipped}

class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed=urlparse(newurl)
        if parsed.scheme!="https" or parsed.hostname not in ALLOWED_HOSTS:
            raise ValueError("Переход за пределы разрешённых официальных доменов")
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def download(doc_id):
    request = urllib.request.Request(pdf_url(doc_id), headers={"User-Agent":"NeuroTrack/0.9 document importer", "Accept":"application/pdf"})
    opener=urllib.request.build_opener(OfficialRedirect())
    with opener.open(request,timeout=25) as resp:
        u=urlparse(resp.geturl())
        if u.scheme!="https" or u.hostname not in ALLOWED_HOSTS: raise ValueError("Неофициальный источник")
        size=resp.headers.get("Content-Length")
        if size and size.isdigit() and int(size)>MAX_BYTES: raise ValueError("Файл слишком большой")
        data=resp.read(MAX_BYTES+1)
        if len(data)>MAX_BYTES: raise ValueError("Файл слишком большой")
    return store_document(doc_id,data,"official_download")

def run_queue(ids, force=False):
    consecutive_unavailable=0
    for doc_id in ids:
        with LOCK: JOB["current"]=doc_id
        stop=False
        try:
            if not force and get_meta(doc_id):
                consecutive_unavailable=0
            else:
                download(doc_id)
                consecutive_unavailable=0
                time.sleep(1.0)
        except Exception as exc:
            with LOCK: JOB["errors"][doc_id]=str(exc)[:350]
            if isinstance(exc,urllib.error.HTTPError) and exc.code in (403,429,500,502,503,504):
                consecutive_unavailable+=1
                stop=consecutive_unavailable>=3
            else:
                consecutive_unavailable=0
            time.sleep(1.0)
        finally:
            with LOCK: JOB["done"]+=1
        if stop:
            with LOCK: JOB["errors"]["queue"]="Серия отказов источника: очередь остановлена. Повторите позже; сохранённые PDF останутся в кэше."
            break
    with LOCK: JOB.update(running=False,current="",finished_at=now())

def start_queue(ids, force=False):
    with LOCK:
        if JOB["running"]: return False
        JOB.update(running=True,total=len(ids),done=0,current="",errors={},finished_at=None)
        threading.Thread(target=run_queue,args=(ids,force),daemon=True).start()
        return True

def status():
    with LOCK: job=json.loads(json.dumps(JOB))
    docs=[]
    for id,r in DOCS.items():
        m=get_meta(id)
        docs.append({"doc_id":id,"title":r["title"],"year":r["year"],"profile_url":r["profile_url"],
                     "pdf_url":pdf_url(id),"status":m["status"] if m else ("error" if id in job["errors"] else "pending"),
                     "flags":m.get("flags",[]) if m else [],"pages":m.get("pages") if m else None,
                     "origin":m.get("origin") if m else None,"error":job["errors"].get(id)})
    return {"schema":1,"catalog_records":len(RECORDS),"unique_documents":len(DOCS),"job":job,"documents":docs}

class Handler(BaseHTTPRequestHandler):
    server_version="NeuroTrack/0.9"
    def safe_host(self):
        return self.headers.get("Host","").split(":")[0] in {"127.0.0.1","localhost"}
    def send_data(self,data,content_type,status_code=200):
        self.send_response(status_code);self.send_header("Content-Type",content_type)
        self.send_header("Content-Length",str(len(data)));self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Cache-Control","no-store");self.end_headers();self.wfile.write(data)
    def send_json(self,obj,status_code=200):
        self.send_data(json.dumps(obj,ensure_ascii=False).encode("utf-8"),"application/json; charset=utf-8",status_code)
    def error(self,msg,status_code=400): self.send_json({"error":msg},status_code)
    def do_GET(self):
        if not self.safe_host(): return self.error("Локальная служба",403)
        path=urlparse(self.path).path
        if path in {"/","/NeuroTrack.html"}: return self.send_data((ROOT/"NeuroTrack.html").read_bytes(),"text/html; charset=utf-8")
        if path in {"/pdf-reader.mjs","/pdfjs/pdf.min.mjs","/pdfjs/pdf.worker.min.mjs","/pdfjs/LICENSE"}:
            file=ROOT/path.lstrip("/")
            if not file.is_file():return self.error("Файл просмотрщика отсутствует",404)
            return self.send_data(file.read_bytes(),"text/plain; charset=utf-8" if path.endswith("LICENSE") else "text/javascript; charset=utf-8")
        if path=="/api/status": return self.send_json(status())
        if path=="/api/search":
            args=parse_qs(urlparse(self.path).query)
            try:return self.send_json(search_documents(args.get("q",[""])[0],args.get("doc",[""])[0] or None))
            except ValueError as e:return self.error(str(e))

        m=re.fullmatch(r"/api/(doc|pdf)/([0-9]+_[0-9]+)",path)
        if m:
            kind,id=m.groups();meta=get_meta(id)
            if not meta:return self.error("PDF ещё не загружен",404)
            if kind=="doc":return self.send_json(meta)
            return self.send_data(local_pdf(id).read_bytes(),"application/pdf")
        m=re.fullmatch(r"/api/page/([0-9]+_[0-9]+)/(\d+)",path)
        if m:
            doc_id,page=m.groups();meta=get_meta(doc_id);page=int(page)
            if not meta or not 1<=page<=meta["pages"]:return self.error("Страница недоступна",404)
            with fitz.open(local_pdf(doc_id)) as pdf: text=pdf[page-1].get_text("text",sort=True)
            return self.send_json({"page":page,"text":text,"doc_id":doc_id,"clinical_review":False})
        return self.error("Не найдено",404)
    def do_POST(self):
        if not self.safe_host():return self.error("Локальная служба",403)
        # Reject cross-origin forms and requests. The UI sends this header.
        if self.headers.get("X-NeuroTrack")!="local":return self.error("Недопустимый запрос",403)
        origin=self.headers.get("Origin")
        if origin and urlparse(origin).netloc!=self.headers.get("Host"):return self.error("Недопустимый источник",403)
        path=urlparse(self.path).path
        try: n=int(self.headers.get("Content-Length","0"))
        except ValueError:return self.error("Неверная длина")
        if n<0 or n>MAX_BYTES:return self.error("Превышен размер файла",413)
        try:
            if path=="/api/sync":
                if n>4096:return self.error("Запрос слишком большой",413)
                v=json.loads(self.rfile.read(n) or b"{}")
                doc_id=v.get("doc_id");ids=[doc_id] if doc_id else list(DOCS)
                if not all(i in DOCS for i in ids):return self.error("Неизвестный документ")
                if not start_queue(ids,bool(v.get("force",False))):return self.error("Загрузка уже идёт",409)
                return self.send_json({"started":True,"total":len(ids)},202)
            if path=="/api/import-auto":
                if self.headers.get("Content-Type","").split(";")[0]!="application/pdf":return self.error("Требуется PDF")
                with LOCK:
                    if JOB["running"]:return self.error("Дождитесь окончания загрузки",409)
                    return self.send_json(auto_import(self.rfile.read(n)))
            m=re.fullmatch(r"/api/import/([0-9]+_[0-9]+)",path)
            if m:
                doc_id=m.group(1)
                if doc_id not in DOCS:return self.error("Неизвестный документ")
                if self.headers.get("Content-Type","").split(";")[0]!="application/pdf":return self.error("Требуется PDF")
                with LOCK:
                    if JOB["running"]:return self.error("Дождитесь окончания загрузки",409)
                    meta=store_document(doc_id,self.rfile.read(n),"user_supplied_pdf")
                return self.send_json(meta)
        except Exception as e:return self.error(str(e)[:350])
        return self.error("Не найдено",404)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,default=8765)
    parser.add_argument("--sync",action="store_true",help="Загрузить документы в кэш и завершиться")
    parser.add_argument("--only",choices=list(DOCS),help="Одна версия при --sync")
    parser.add_argument("--force",action="store_true",help="Повторно загрузить уже сохранённые версии")
    args=parser.parse_args()
    if args.sync:
        ids=[args.only] if args.only else list(DOCS)
        JOB.update(running=True,total=len(ids),done=0)
        run_queue(ids,args.force)
        print(json.dumps(status(),ensure_ascii=False,indent=2))
        return
    server=ThreadingHTTPServer(("127.0.0.1",args.port),Handler)
    print(f"NeuroTrack: http://127.0.0.1:{args.port} (локальный прототип; Ctrl+C для остановки)")
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
if __name__=="__main__":main()
