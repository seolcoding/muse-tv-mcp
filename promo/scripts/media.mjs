import fs from 'node:fs';
import {video,videoHash,digest,repo,release} from './config.mjs';

async function download() {
  const url='https://github.com/'+repo+'/releases/download/'+release+'/film.mp4';
  const response=await fetch(url,{signal:AbortSignal.timeout(120000)});
  if(!response.ok) throw new Error('Release download failed: '+response.status);
  return Buffer.from(await response.arrayBuffer());
}
const exists=fs.existsSync(video);
const data=exists ? fs.readFileSync(video) : await download();
if (digest(data)!==videoHash) throw new Error('film.mp4 SHA-256 mismatch. No files changed.');
if (!exists) fs.writeFileSync(video,data,{flag:'wx'});
console.log('Verified film.mp4 · '+videoHash);
