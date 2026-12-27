(() => {
  // Read only after the user chooses Save current page in the trusted window.
  // Never fetch resources, drive the page, inspect cookies, or read form values.
  const imageMode = '__IMAGE_MODE__';
  const matchOffer = __PROJECT_OFFER__;
  const shown = el => {
    const s = getComputedStyle(el);
    return el.getClientRects().length > 0 && s.visibility !== 'hidden'
        && s.display !== 'none' && s.opacity !== '0';
  };
  const restrictions = Array.from(document.querySelectorAll('meta[name]'))
    .filter(el => ['robots','pageharbor'].includes(el.name.toLowerCase()))
    .map(el => el.content).join(',').toLowerCase().split(/[\s,]+/);
  let denied = '';
  const state = (__PROBE__).kind;
  if (state === "login" || state === "verify") return {denied:state};
  if (!document.body || document.readyState === 'loading') denied = 'wait';
  else if (document.querySelector('input[type=password]') &&
           Array.from(document.querySelectorAll('input[type=password]')).some(shown)) denied = 'login';
  else if (restrictions.includes('noarchive') || restrictions.includes('none')) denied = 'archive';
  else if (Array.from(document.querySelectorAll('iframe[src*="captcha"], #challenge-form, [class*="captcha-container"]')).some(shown)) denied = 'verify';
  if (denied) return {denied};

  const result = {
    address: location.href, title: document.title.slice(0,240),
    text: document.body.innerText.trim().slice(0, 1500000), images: [], skipped: 0
  };
  if (imageMode === 'text' || restrictions.includes('noimageindex')) return result;
  const seen = new Set();
  let budget = 12 * 1024 * 1024;
  for (const el of Array.from(document.images).slice(0,300)) {
    if (result.images.length >= 80 || budget <= 0) break;
    if (!el.complete || !el.currentSrc || !shown(el)) continue;
    let offer;
    try { offer=matchOffer(el); } catch (_) {}
    const href=el.closest('a[href]')?.href || '';
    const use=[el.currentSrc, offer?.id || href].join(' ');
    if (seen.has(use)) continue;
    const w=el.naturalWidth, h=el.naturalHeight;
    if (!w || !h || Math.min(w,h)<3 || (imageMode==='auto' && Math.max(w,h)<64)) continue;
    if (w*h>12000000) {result.skipped++;continue;}
    seen.add(use);
    try {
      const canvas=document.createElement('canvas');
      canvas.width=w;canvas.height=h;
      canvas.getContext('2d').drawImage(el,0,0);
      const data=canvas.toDataURL('image/png');
      canvas.width=canvas.height=1;
      if (data.length>budget || !data.startsWith('data:image/png;base64,')) {
        result.skipped++;continue;
      }
      budget-=data.length;
      result.images.push({data, href:href.slice(0,8192), caption:(el.alt || el.title || '').slice(0,220),
        offerId:offer?.id, title:offer?.title});
    } catch (_) {
      // A cross-origin canvas can be unreadable. Do not retry or request a copy.
      result.skipped++;
    }
  }
  return result;
})()
