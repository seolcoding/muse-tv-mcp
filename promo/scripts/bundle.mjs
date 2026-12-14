import fs from 'node:fs';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {root,output,files,digest,release} from './config.mjs';

const out = path.join(root,'배포','muse-tv-mcp-site-'+release+'.zip');
const buffer=execFileSync('zip',['-Xq','-',...files],{cwd:output,maxBuffer:24000000});
fs.writeFileSync(out,buffer);
execFileSync('unzip',['-tq',out]);
console.log(digest(buffer)+'  '+path.basename(out));
