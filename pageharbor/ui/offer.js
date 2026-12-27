((img) => {
  // Some 1688 cards are <div>s with no link. Only project the public product
  // fields of this particular image's component, never a list or account data.
  if (!/(^|\.)1688\.com$/i.test(location.hostname) || !img.getClientRects().length) return null;
  const key = Object.keys(img).find(k => /^__react(?:Fiber|InternalInstance)\$/.test(k));
  if (!key) return null;
  const text = x => typeof x === 'string' ? x.replace(/\s+/g,'').trim() : '';
  const source = value => {
    if (typeof value !== 'string' || !value || value.length > 1600) return '';
    try {
      const u = new URL(value, location.href);
      if (!/^https?:$/.test(u.protocol) || !/(^|\.)alicdn\.com$/i.test(u.hostname)
          || !/\.(?:jpg|jpeg|webp|png|avif)(?:_|\.|$)/i.test(u.pathname)
          || u.username || u.password || u.port) return '';
      return 'https://' + u.hostname + u.pathname;
    } catch (_) { return ''; }
  };
  const identity = url => url.match(/\/(O1CN[a-zA-Z0-9]+_!!\d+|[0-9]{6,}_[0-9]{5,})/)?.[1] || url;
  const displayed = [img.currentSrc,img.src,img.dataset.src,img.dataset.original].map(source).filter(Boolean);
  let node = img.parentElement, card = '';
  for(let n=0; n<8 && node && node !== document.body; n++, node=node.parentElement) {
    if (node.querySelectorAll('img').length > 5) break;
    const content = text(node.textContent);
    if (content.length > 650) break;
    if (/[¥￥]\d/.test(content)) { card=content;break; }
  }
  if (!card) return null;
  let fiber = img[key];
  for(let n=0;n<13 && fiber;n++,fiber=fiber.return) {
    const p=fiber.memoizedProps;
    if (!p || typeof p !== 'object') continue;
    for (const row of [p.data,p.item,p.offer,p.offerData,p.offerInfo,p.product,p.itemData,p]) {
      if (!row || typeof row!=='object' || Array.isArray(row)) continue;
      const title = row.title || row.subject || row.offerTitle || row.productTitle;
      if (typeof title !== 'string' || text(title).length<6 || title.length>240 || !card.includes(text(title))) continue;
      const url = [row.imgUrl,row.imageUrl,row.mainImage,row.img,row.picUrl,row.image,
          row.offerImgUrl,row.mainImageUrl,row.pictureUrl,row.offerImageUrl].map(source).find(Boolean);
      if (!url) continue;
      if (displayed.length && !displayed.some(x=>identity(x)===identity(url))) continue;
      if (!displayed.length && (!img.classList.contains('main-picture') ||
          (img.src && !img.src.startsWith('data:')))) continue;
      const rawId = row.offerId ?? row.offerID ?? (row.imgUrl && row.title && row.price != null ? row.id : null);
      if (typeof rawId !== 'string' && !Number.isSafeInteger(rawId)) continue;
      if (!/^[1-9]\d{7,18}$/.test(String(rawId))) continue;
      return {id:String(rawId), title, url};
    }
  }
  return null;
})
