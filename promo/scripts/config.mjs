import {createHash} from 'node:crypto';
import {fileURLToPath} from 'node:url';
import path from 'node:path';

export const root = fileURLToPath(new URL('../',import.meta.url));
export const src = path.join(root,'site');
export const output = path.join(root,'배포','production');
export const video = path.join(src,'film.mp4');
export const release = 'v1.0.0';
export const repo = 'seolcoding/muse-tv-mcp';
export const videoHash = 'b34d744fbff9edcc855a70a3639e965ec53e44199d8ffbfb8823eb8b2f54fea0';
export const digest = data => createHash('sha256').update(data).digest('hex');
export const files = ['index.html','main.css','player.js','film.mp4','ko.vtt','hub.svg','hub.woff2',
  'Pretendard-LICENSE.txt','poster-832.webp','tv.webp','phone.webp','speaker.webp','share.jpg','_headers'];
export const headers = {
  'Content-Security-Policy': "default-src 'none'; font-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; media-src 'self' blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  'X-Content-Type-Options':'nosniff',
  'Referrer-Policy':'no-referrer',
  'Permissions-Policy':'camera=(), microphone=(), geolocation=()',
  'X-Frame-Options':'DENY',
  'Cache-Control':'no-cache'
};
