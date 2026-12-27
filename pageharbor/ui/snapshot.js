(() => {
  if ((__PROBE__).kind !== "ready") return {blocked:true};
  const matchOffer = __PROJECT_OFFER__;
  const root = document.documentElement.cloneNode(true);
  const imgs = root.querySelectorAll("img");
  Array.from(document.images).forEach((img, i) => {
    if (!imgs[i]) return;
    imgs[i].removeAttribute("data-ph-offer-id");
    imgs[i].removeAttribute("data-ph-title");
    try {
      const offer = matchOffer(img);
      if (offer) {
        imgs[i].setAttribute("data-ph-offer-id",offer.id);
        imgs[i].setAttribute("data-ph-title",offer.title);
        if (!img.currentSrc || img.currentSrc.startsWith('data:'))
          imgs[i].setAttribute("data-rendered-src",offer.url);
      }
    } catch (_) { /* A plain DOM image still has usable attributes. */ }
    if (img.currentSrc && /^https?:\/\//i.test(img.currentSrc))
      imgs[i].setAttribute("data-rendered-src", img.currentSrc);
  });
  root.querySelectorAll('form').forEach(f => {
    if (f.querySelector('input[type="password"],input[autocomplete="one-time-code"]')) f.remove();
  });
  root.querySelectorAll("script,style,iframe,input,textarea,select,button,object,embed,video,audio,template,noscript,svg,canvas,link[rel=stylesheet],[contenteditable=true]")
    .forEach(el => el.remove());
  root.querySelectorAll("*").forEach(el => {
    // Keep public catalog attributes until link extraction. Never copy event handlers.
    for (const attr of Array.from(el.attributes)) {
      const key = attr.name;
      if (/^on/i.test(key) || /^(?:nonce|integrity|srcdoc|value|formaction|action|autofocus|tabindex)$/i.test(key) ||
          /(?:token|session|password|cookie|credential|csrf)/i.test(key) ||
          (key==="style" && !/background[^;]*url\(/i.test(attr.value))) el.removeAttribute(key);
    }
  });
  const markup = root.outerHTML;
  return {address:location.href, markup:markup.length <= 5242880 ? markup : ''};
})()
