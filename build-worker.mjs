// Build the deployable Worker from the same HTML and PDF library used locally.
import fs from 'node:fs';
const paths={'/':['NeuroTrack.html','text/html; charset=utf-8'],'/pdf-reader.mjs':['pdf-reader.mjs','text/javascript; charset=utf-8'],'/pdfjs/pdf.min.mjs':['pdfjs/pdf.min.mjs','text/javascript; charset=utf-8'],'/pdfjs/pdf.worker.min.mjs':['pdfjs/pdf.worker.min.mjs','text/javascript; charset=utf-8'],'/pdfjs/LICENSE':['pdfjs/LICENSE','text/plain; charset=utf-8']};
const assets=Object.fromEntries(Object.entries(paths).map(([url,[file,type]])=>[url,[type,fs.readFileSync(file).toString('base64')]]));
const ids=JSON.parse(fs.readFileSync('pdf-ids.json','utf8'));
fs.mkdirSync('dist/server',{recursive:true});
fs.writeFileSync('dist/server/index.mjs','const assets='+JSON.stringify(assets)+';\nconst documentIds=new Set('+JSON.stringify(ids)+');\n'+fs.readFileSync('worker/proxy.mjs','utf8'));
