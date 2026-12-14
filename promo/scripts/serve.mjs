import http from 'node:http';
import {createReadStream,statSync} from 'node:fs';
import {pipeline} from 'node:stream';
import {join,extname} from 'node:path';
import {fileURLToPath} from 'node:url';
import {files,headers,output} from './config.mjs';
const types={'.html':'text/html; charset=utf-8','.vtt':'text/vtt; charset=utf-8','.css':'text/css; charset=utf-8',
  '.js':'text/javascript; charset=utf-8','.svg':'image/svg+xml','.webp':'image/webp','.jpg':'image/jpeg',
  '.mp4':'video/mp4','.woff2':'font/woff2','.txt':'text/plain; charset=utf-8'};

export function byteRange(range,size) {
  const match=/^bytes=(\d*)-(\d*)$/.exec(range);
  if (!match || (!match[1] && !match[2])) return null;
  const start=match[1] ? Number(match[1]) : Math.max(0,size-Number(match[2]));
  const end=match[1] && match[2] ? Math.min(size-1,Number(match[2])) : size-1;
  if (start>end || start>=size) return null;
  return {start,end};
}

// Local preview only. Serve exactly the production allowlist.
export function preview(dir=output) {
  return http.createServer((req,res)=>{
    const reject=(code,extra={})=>{res.writeHead(code,{...headers,...extra});res.end();};
    if (!['GET','HEAD'].includes(req.method)) return reject(405,{Allow:'GET, HEAD'});
    const pathname=req.url.split('?')[0];
    const file=pathname==='/' ? 'index.html' : pathname.slice(1);
    if (!files.includes(file) || !types[extname(file)]) return reject(404);
    const source=join(dir,file);
    const stat=statSync(source,{throwIfNoEntry:false});
    if (!stat?.isFile()) return reject(404);
    const range=req.headers.range;
    const part=range ? byteRange(range,stat.size) : {start:0,end:stat.size-1};
    if (!part) return reject(416,{'Content-Range':'bytes */'+stat.size});
    const {start,end}=part;
    res.writeHead(range?206:200,{...headers,'Content-Type':types[extname(file)],'Accept-Ranges':'bytes',
      'Content-Length':end-start+1,...range?{'Content-Range':'bytes '+start+'-'+end+'/'+stat.size}:{}});
    if (req.method==='HEAD') return res.end();
    pipeline(createReadStream(source,part),res,()=>{});
  });
}
if (fileURLToPath(import.meta.url)===process.argv[1]) {
  const port=Number(process.env.PORT||34824);
  preview().listen(port,'127.0.0.1',()=>console.log('Local preview on http://127.0.0.1:'+port+'/'));
}
