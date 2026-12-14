import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {join} from 'node:path';
import {validateChapters,parseCues,siteBase,render} from '../scripts/template.mjs';
import {byteRange,preview} from '../scripts/serve.mjs';
import {src} from '../scripts/config.mjs';

const read=f=>fs.readFileSync(join(src,f),'utf8');
const chapters=JSON.parse(read('chapters.json'));
const vtt=read('ko.vtt');
test('All seven chapters have stable ids, increasing times and a title',()=>{
  validateChapters(chapters);
  assert.equal(chapters.length,7);
  for(const invalid of [[],[...chapters].reverse(),[['a',1,'a'],['a',3,'b']],[['b',55,'x']],[['a',2,' ']]]) {
    assert.throws(()=>validateChapters(invalid));
  }
});
test('Korean captions are ordered, present and fit the film',()=>{
  const cues=parseCues(vtt);
  assert.equal(cues.length,19);
  assert.match(cues[0].text,/뮤즈/);
  assert(cues.at(-1).end>59);
  assert.throws(()=>parseCues(vtt.replace('02.910','00.550')));
  assert.throws(()=>parseCues('WEBVTT\n\n00:00:02.000 --> 00:00:01.000\ntext'));
});
test('Site URLs are optional and support a subdirectory',()=>{
  assert.equal(siteBase(''),'');
  assert.equal(siteBase('https://example.com/demo'),'https://example.com/demo/');
  for (const url of ['file:///tmp','/relative','http://example.com','https://example.com/?foo']) assert.throws(()=>siteBase(url));
});
test('Static output includes a transcript, direct links and local assets',()=>{
  const template=read('index.html');
  const html=render(template,chapters,vtt.replace('잠깐','<b>'),'https://example.com/demo/');
  assert.match(html,/https:\/\/example.com\/demo\/share.jpg/);
  assert.match(html,/&lt;b&gt;/);
  assert(!html.includes('@@'));
  assert(!/<(?:script|img|video|link)[^>]+(?:src|href)="https?:[^"]+"/i.test(html.replace(/<link rel="canonical".+?>/g,'')));
  for (const [id,at] of chapters) {
    assert(html.includes('data-scene="'+id+'"'));
    assert(html.includes('href="film.mp4#t='+at+'"'));
  }
});
test('Single byte, tail, bounded, open and invalid ranges',()=>{
  assert.deepEqual(byteRange('bytes=0-0',99),{start:0,end:0});
  assert.deepEqual(byteRange('bytes=-3',99),{start:96,end:98});
  assert.deepEqual(byteRange('bytes=11-101',99),{start:11,end:98});
  assert.deepEqual(byteRange('bytes=10-',99),{start:10,end:98});
  for (const bad of ['bytes=99-','bytes=10-1','bytes=-0','bytes=-','bytes=0-3,7-9']) assert.equal(byteRange(bad,99),null);
});
test('Preview serves VTT, supports 206/416 and excludes non-site files', async t=>{
  const server=preview(src);
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  t.after(()=>server.close());
  const get=(path,init)=>fetch('http://127.0.0.1:'+server.address().port+'/'+path,init);
  const res=await get('ko.vtt',{headers:{Range:'bytes=0-5'}});
  assert.equal(res.status,206);
  assert.match(res.headers.get('content-type'),/^text\/vtt/);
  assert.equal(await res.text(),'WEBVTT');
  assert.equal((await get('ko.vtt',{headers:{Range:'bytes=99999-'}})).status,416);
  assert.equal((await get('index.html',{method:'HEAD'})).status,200);
  assert.equal((await get('index.html',{method:'POST'})).status,405);
  for (const path of ['chapters.json','_headers','README.md','.env','scripts/config.mjs']) assert.equal((await get(path)).status,404);
});
