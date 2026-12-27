(() => {
  // Scroll only the list on the confirmed page. Never click an unknown control.
  const state = __PROBE__;
  if (state.kind !== 'ready') return {kind:state.kind};
  const hints = 'img.main-picture, .offer-card-container img.main-img, [data-offer-id], [data-product-id], .offer-item, .product-card, ' +
                'article, .quote, [role=article], [role=listitem], .feed-item, .list-item, main img';
  const cards = Array.from(document.querySelectorAll(hints)).filter(el=>el.getClientRects().length);
  const root = document.scrollingElement || document.documentElement;
  let scroller = root;
  let node = cards.at(-1)?.parentElement;
  while (node && node !== document.body && node !== root) {
    if (node.clientHeight >= 220 && node.scrollHeight > node.clientHeight + 64 &&
        /^(auto|scroll)$/.test(getComputedStyle(node).overflowY) &&
        node.querySelectorAll(hints).length >= 2) {
      scroller = node;
      break;
    }
    node = node.parentElement;
  }
  // A direct jump may skip the list's loading sentinel and land on the footer.
  const end = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
  const top = scroller.scrollTop;
  const next = Math.min(end, top + Math.max(160, Math.floor(scroller.clientHeight * .85)));
  if (next > top + 1) scroller.scrollTo({top:next, behavior:'instant'});
  return {kind:'ready', end:next >= end - 1};
})()
