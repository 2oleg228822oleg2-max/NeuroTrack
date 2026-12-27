"""Offline regression tests. All PDFs are fabricated fixtures, not clinical guidance."""
import json, tempfile, unittest, threading, urllib.request, urllib.error
from pathlib import Path
import fitz
import server

class IngestionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.original_cache=server.CACHE
        server.CACHE=Path(self.temp.name)
        self.id="704_2"
        self.record=server.DOCS[self.id]
        self.font=fitz.Font("cjk")
    def tearDown(self):
        server.CACHE=self.original_cache
        self.temp.cleanup()
    def fixture(self,year=None,count=None,marker="тестовый маркер"):
        # Embed a Cyrillic-supporting font without relying on system font paths.
        pdf=fitz.open()
        for i in range(count or self.record["expected_pages"]):
            page=pdf.new_page()
            writer=fitz.TextWriter(page.rect)
            if i==0:
                writer.append((40,60),self.record["title"]+" "+str(year or self.record["year"]),font=self.font,fontsize=12)
            if i==2:
                writer.append((40,60),"2. Диагностика",font=self.font,fontsize=14)
                writer.append((40,95),marker,font=self.font,fontsize=12)
            else:
                writer.append((40,110),"Искусственная страница для проверки программы, не медицинский текст.",font=self.font,fontsize=12)
            writer.write_text(page)
        data=pdf.tobytes();pdf.close();return data
    def test_batch_and_search(self):
        data=self.fixture()
        self.assertEqual(server.auto_import(data)["result"],"imported")
        self.assertEqual(server.auto_import(data)["result"],"duplicate")
        self.assertEqual(server.auto_import(self.fixture(marker="другой маркер"))["result"],"conflict")
        self.assertEqual(server.auto_import(self.fixture(year=1999))["result"],"unmatched")
        self.assertEqual(server.auto_import(self.fixture(count=2))["result"],"unmatched")
        self.assertEqual(server.search_documents("ТЕСТОВЫЙ МАРКЕР")["results"][0]["page"],3)
        self.assertEqual(server.search_documents("тестовый маркер",self.id)["total"],1)
        self.assertEqual(server.search_documents("другой маркер")["total"],0)
        self.assertTrue(server.index_path(self.id).exists())
        server.index_path(self.id).unlink()
        self.assertEqual(server.search_documents("тестовый маркер")["total"],1)
        self.assertTrue(server.index_path(self.id).exists())
    def test_http(self):
        http=server.ThreadingHTTPServer(("127.0.0.1",0),server.Handler)
        t=threading.Thread(target=http.serve_forever,daemon=True);t.start()
        base="http://127.0.0.1:"+str(http.server_port)
        try:
            req=urllib.request.Request(base+"/api/import-auto",data=self.fixture(),headers={"Content-Type":"application/pdf","X-NeuroTrack":"local"})
            with urllib.request.urlopen(req) as r:self.assertEqual(json.load(r)["result"],"imported")
            with urllib.request.urlopen(base+"/api/search?q="+urllib.parse.quote("тестовый маркер")) as r:
                self.assertEqual(json.load(r)["results"][0]["doc_id"],self.id)
            with urllib.request.urlopen(base+"/api/page/"+self.id+"/3") as r:self.assertIn("маркер",json.load(r)["text"])
            with self.assertRaises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(urllib.request.Request(base+"/api/import-auto",data=b"bad",headers={"Content-Type":"application/pdf"}))
            self.assertEqual(err.exception.code,403)
        finally:http.shutdown();http.server_close();t.join()

if __name__=="__main__":unittest.main()
