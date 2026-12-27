(() => {
  // Check the rendered document, not cookies, application state or form values.
  const body = document.body;
  if (!body || document.readyState === "loading") return {kind:"loading"};
  const visible = el => !!el && el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility !== "hidden" && getComputedStyle(el).display !== "none";
  const shown = sel => Array.from(document.querySelectorAll(sel)).some(visible);
  const text = body.innerText.trim();
  const header = document.title + "\n" + text.slice(0,600);
  if (shown('iframe[src*="captcha"],iframe[src*="challenges.cloudflare.com"],#challenge-form,punish-component,#nc_1_wrapper,#nocaptcha,[class*="captcha-container"]') ||
      /安全验证|人机验证|拖动滑块|按住滑块|滑动验证|访问受限|请完成验证|verify (?:that )?you are (?:a )?human|are you a robot|just a moment|checking your browser/i.test(header)) {
    return {kind:"verify"};
  }
  if (/请确认继续用以下账号登录|请输入实名认证时的证件|为确认是你本人操作/.test(header) ||
      /证件验证|验证身份/.test(header) && /证件号码|其他验证方式|身份证号码/.test(header) ||
      shown('input[autocomplete="one-time-code"],iframe[src*="//login.taobao.com/"],iframe[src*="//login.1688.com/"]') ||
      shown('input[type="password"]') || /^(?:用户登录|登录 -|会员登录|sign in\b)/i.test(document.title))
    return {kind:"login"};
  const useful = Array.from(document.images).filter(el => (el.currentSrc || el.src || el.dataset.src || el.dataset.original)
    && (el.width >= 36 || el.naturalWidth >= 36 || !el.complete));
  const count = useful.length;
  const links = document.links.length;
  const complete = document.readyState === "complete";
  const emptySlot = Array.from(body.querySelectorAll('main, #app, #root, #__next, #__nuxt, [id$="placeholder" i]'))
    .some(el=>!el.textContent.trim() && !el.querySelector('img, picture, article, table'));
  const pending = (text.length<180 && !count && emptySlot) || (text.length < 80 && /加载中|正在打开|加载网页|^loading\b|enable javascript/i.test(text)) ||
     !text && !count;
  const items = document.querySelectorAll(
    '.offer-card-container img.main-img,img.main-picture,[data-offer-id],[data-product-id],.offer-item,.product-card,.feed-item,.list-item,article,[role=article],.quote'
  ).length;
  return {kind:pending ? "loading" : "ready", address:location.href, complete, count, links, items,
    chars:text.length, loaded:useful.filter(el=>el.complete && el.naturalWidth > 0).length};
})()
