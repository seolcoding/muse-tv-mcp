'use strict';
(() => {
  const $ = selector => document.querySelector(selector);
  const video = $('video'), launch = $('.open'), screen = $('.screen');
  const failure = $('.failure'), status = $('.status'), share = $('#share');
  const chapters = [...document.querySelectorAll('.chapter')];
  const original = video.src, local = location.protocol === 'file:';
  const caption = status.textContent;
  let generation = 0, requested = 0, movie, pending, noticeTimer;
  const at = link => Number(link.dataset.at);
  const sceneAt = t => t < 54 && chapters.filter(a => at(a) <= t + 0.005).pop();

  function showNotice(message) {
    $('.notice').textContent = message;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { $('.notice').textContent = ''; }, 3100);
  }
  function mark(t) {
    const active = sceneAt(t);
    for (const a of chapters) {
      if (a === active) a.setAttribute('aria-current', 'true');
      else a.removeAttribute('aria-current');
    }
    share.querySelector('span').textContent = active ? '장면 링크 복사' : '링크 복사';
  }
  function openAt(t) {
    launch.dataset.at = String(t);
    const title = sceneAt(t)?.querySelector('span')?.textContent;
    launch.setAttribute('aria-label', title ? title + ' 장면 재생' : '홍보 영상 재생');
    launch.hidden = false;
    video.controls = false;
    status.textContent = title ? '선택한 장면 · ' + title : caption;
    mark(t);
  }
  function fail() {
    launch.hidden = true;
    video.controls = false;
    failure.hidden = false;
    status.textContent = '연결을 확인하거나 대본을 읽어 보세요.';
  }
  function metadata(signal) {
    if (video.readyState >= 1) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const done = () => { clearTimeout(timer); video.removeEventListener('loadedmetadata', ready);
        video.removeEventListener('error', error); signal.removeEventListener('abort', error); };
      const ready = () => { done(); resolve(); };
      const error = () => { done(); reject(new Error('Metadata unavailable')); };
      const timer = setTimeout(error, 16000);
      video.addEventListener('loadedmetadata', ready);
      video.addEventListener('error', error);
      signal.addEventListener('abort', error);
      video.preload = 'auto';
    });
  }
  async function seek(t, signal) {
    await metadata(signal);
    signal.throwIfAborted();
    // Whole-file hosts cannot seek. Only buffer a local copy when asked to jump.
    const ranges = video.seekable;
    if (!local && !movie && (!ranges.length || ranges.end(ranges.length-1) < t)) {
      const response = await fetch(original, {signal});
      if (!response.ok) throw new Error('Media unavailable');
      const blob = await response.blob();
      signal.throwIfAborted();
      movie = URL.createObjectURL(blob);
      video.src = movie;
      await metadata(signal);
    }
    signal.throwIfAborted();
    video.currentTime = t;
  }
  async function play(t) {
    const ticket = ++generation;
    requested = t;
    pending?.abort();
    pending = new AbortController();
    const signal = pending.signal;
    failure.hidden = launch.hidden = true;
    video.controls = true;
    if (video.error) video.load();
    status.textContent = '영상 준비 중…';
    const rect = screen.getBoundingClientRect();
    if (rect.top < 0 || rect.bottom > innerHeight) screen.scrollIntoView({block:'center'});
    video.focus({preventScroll:true});
    const timeout = setTimeout(() => {
      if (ticket !== generation || !video.paused) return;
      generation++;
      pending.abort();
      video.pause();
      fail();
    }, 24000);
    try {
      if (t > 0) await seek(t, signal);
      else video.currentTime = 0;
      if (ticket !== generation) return;
      await video.play();
      if (ticket === generation) { status.textContent = caption; mark(t); }
    } catch (error) {
      if (ticket !== generation) return;
      if (error.name === 'NotAllowedError') {
        status.textContent = '영상 아래 재생 버튼을 눌러 주세요.';
      } else if (error.name !== 'AbortError') fail();
      else status.textContent = caption;
    } finally { clearTimeout(timeout); }
  }

  document.querySelectorAll('[data-at]').forEach(link => link.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    play(at(link));
  }));
  $('#retry').addEventListener('click', () => {
    if (movie) { URL.revokeObjectURL(movie); movie = undefined; }
    video.src = original;
    play(requested);
  });
  video.addEventListener('timeupdate', () => { if (launch.hidden) mark(video.currentTime); });
  video.addEventListener('playing', () => { status.textContent = caption; });
  video.addEventListener('ended', () => openAt(0));
  video.addEventListener('error', fail);
  window.addEventListener('pagehide', event => { if (movie && !event.persisted) URL.revokeObjectURL(movie); });

  share.hidden = local || !navigator.clipboard;
  share.addEventListener('click', async () => {
    const active = $('.chapter[aria-current="true"]');
    const url = new URL(location.pathname, location.origin);
    if (active) url.hash = 'scene=' + active.dataset.scene;
    try {
      await navigator.clipboard.writeText(url.href);
      showNotice(active ? '이 장면의 링크를 복사했어요.' : '영상 링크를 복사했어요.');
    } catch {
      window.prompt('주소를 복사해 주세요.', url.href);
    }
  });
  const transcript = $('#transcript');
  function route() {
    if (location.hash === '#transcript') transcript.open = true;
    const target = chapters.find(a => '#scene=' + a.dataset.scene === location.hash);
    if (target) {
      generation++; pending?.abort(); video.pause(); failure.hidden = true;
      openAt(at(target));
    }
  }
  document.querySelectorAll('a[href="#transcript"]').forEach(a => a.addEventListener('click', () => {
    transcript.open = true;
  }));
  window.addEventListener('hashchange', route);
  if (local) {
    // Avoid file-origin cross-origin restrictions on sidecar VTT files.
    const track = $('track');
    track.src = URL.createObjectURL(new Blob([$('template').content.textContent], {type:'text/vtt'}));
  }
  openAt(0);
  route();
})();
