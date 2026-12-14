const html = str => str.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const clock = sec => '00:'+String(Math.round(sec)).padStart(2,'0');
const seconds = t => t.split(':').reduce((sum,n) => sum*60+Number(n),0);

export function parseCues(vtt) {
  const [header,...groups]=vtt.trim().replaceAll('\r','').split(/\n\n+/);
  if (header!=='WEBVTT' || !groups.length) throw new Error('Invalid WEBVTT');
  let until = 0;
  return groups.map(group => {
    const [timing,...lines]=group.split('\n');
    if (!/^00:00:[0-5]\d\.\d{3} --> 00:00:[0-5]\d\.\d{3}$/.test(timing)) throw new Error('Bad timing: '+timing);
    const [at,end]=timing.split(' --> ').map(seconds);
    if (!(at>=until && end>at && end<=60 && lines.join('').trim())) throw new Error('Bad cue: '+timing);
    until=end;
    return {at,end,text:lines.join(' ')};
  });
}

export function validateChapters(chapters) {
  let last = 0;
  const seen = new Set();
  if (!chapters.length) throw new Error('No chapters');
  for (const [id,at,title] of chapters) {
    if (!/^[a-z]+$/.test(id) || seen.has(id) || !Number.isFinite(at) || at<=last || at>=54 || !title?.trim()) {
      throw new Error('Bad chapter: '+id);
    }
    seen.add(id);
    last=at;
  }
}
export function siteBase(value) {
  if (!value) return '';
  const url=new URL(value);
  if (url.protocol!=='https:' || url.password || url.username || url.search || url.hash) throw new Error('Invalid SITE_URL');
  return html(url.href.replace(/\/?$/,'/'));
}
export function render(template, chapters, vtt, origin) {
  validateChapters(chapters);
  const base=siteBase(origin);
  const link=(at,text,attrs='')=>'<a '+attrs+' data-at="'+at+'" href="film.mp4#t='+at+'"><time datetime="PT'+at+'S">'+clock(at)+'</time><span>'+html(text)+'</span></a>';
  const markup=chapters.map(([id,at,title])=>link(at,title,'class="chapter" data-scene="'+id+'"')).join('\n');
  const transcript=parseCues(vtt).map(({at,text})=>'<li>'+link(at,text)+'</li>').join('\n');
  const canonical=base ? '<link rel="canonical" href="'+base+'">\n  <meta property="og:url" content="'+base+'">' : '';
  return template.replace('@@CANONICAL@@',canonical).replace('@@BASE@@',base).replace('@@CHAPTERS@@',()=>markup)
    .replace('@@TRANSCRIPT@@',()=>transcript).replace('</body>',()=>'<template>'+html(vtt)+'</template>\n</body>');
}
