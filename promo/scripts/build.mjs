import fs from 'node:fs';
import path from 'node:path';
import {src,output,video,videoHash,digest,files,headers} from './config.mjs';
import {render} from './template.mjs';

const read = file => fs.readFileSync(path.join(src,file),'utf8');
if (!fs.existsSync(video)) throw new Error('Run npm run media to restore the release video first.');
if (digest(fs.readFileSync(video))!==videoHash) throw new Error('Unexpected release video checksum');
const page=render(read('index.html'),JSON.parse(read('chapters.json')),read('ko.vtt'),process.env.SITE_URL);
const rules='/*\n'+Object.entries(headers).map(([name,value])=>'  '+name+': '+value+'\n').join('');
fs.mkdirSync(output,{recursive:true});
for (const file of files) {
  const dest=path.join(output,file);
  if (file==='index.html') fs.writeFileSync(dest,page);
  else if (file==='_headers') fs.writeFileSync(dest,rules);
  else fs.copyFileSync(path.join(src,file),dest);
}
console.log('Built 배포/production · '+files.length+' files');
