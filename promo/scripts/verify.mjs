import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {output,files,digest,videoHash} from './config.mjs';

const read = name => fs.readFileSync(path.join(output,name));
const page=read('index.html').toString();
assert.deepEqual(fs.readdirSync(output).sort(),[...files].sort());
assert(!/@@\w+@@|\/Users\/|127\.0\.0\.1|http:\/\/|\.ts\.net\b/.test(page));
for (const [,resource] of page.matchAll(/(?:src|href|poster)="([^"]+)"/g)) {
  if (resource.startsWith('https://')) continue;
  if (resource.startsWith('#')) assert(page.includes('id="'+resource.slice(1)+'"'),resource);
  else assert(files.includes(resource.split('#')[0]),resource);
}
assert.equal((page.match(/class="chapter"/g)||[]).length,7);
assert.equal((page.match(/<li>/g)||[]).length,19);
const weight=['index.html','main.css','player.js','hub.woff2','hub.svg','poster-832.webp','ko.vtt'].reduce((n,f)=>n+read(f).length,0);
assert(weight<260000,'Opening assets >260KB');
const mp4=read('film.mp4');
assert.equal(digest(mp4),videoHash);
assert(mp4.indexOf('moov')>0 && mp4.indexOf('moov')<mp4.indexOf('mdat'),'MP4 must be fast-start');
assert(mp4.length<12500000,'Video >12.5MB');
const {streams}=JSON.parse(execFileSync('ffprobe',['-v','error','-show_streams','-of','json',path.join(output,'film.mp4')]));
const v=streams.find(s=>s.codec_type==='video'), a=streams.find(s=>s.codec_type==='audio');
assert.deepEqual([v.codec_name,v.width,v.height,v.nb_frames,v.avg_frame_rate,v.pix_fmt],['h264',720,1280,'1800','30/1','yuv420p']);
assert.equal(a.codec_name,'aac');
assert.equal(a.channels,2);
for (const track of [v,a]) assert(Math.abs(Number(track.duration)-60)<0.05);
console.log('Verified · '+weight+' bytes before playback + lazy stills · '+mp4.length+' bytes MP4 · '+v.nb_frames+' frames');
