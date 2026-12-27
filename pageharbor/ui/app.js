(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const key = '__CAPABILITY__';
  const active = ['running','rendering','manual','stopping','preview'];
  let timer;
  let ready = false;
  let version = 0;
  let lastStatus = '';
  let busy = false;

  function showError(text) {
    const box = $('library').open ? $('libraryError') : $('setup').hidden ? $('taskError') : $('formError');
    box.hidden = !text;
    box.textContent = text || '';
  }
  function showPath(id, path) {
    const el = $(id);
    el.title = path;
    el.textContent = path.replace(/^\/(?:Users|home)\/[^/]+(?=\/)/, '~');
  }
  function updateInputs() {
    const n = Number($('pages').value);
    $('less').disabled = n <= 1;
    $('more').disabled = n >= 100;
    $('one').hidden = n > 1;
    $('preview').textContent = n > 1 ? '逐页预览' : '单页预览';
    $('multi').hidden = n <= 1;
    $('clear').hidden = !$('url').value;
    $('paste').hidden = !!$('url').value;
    $('formError').hidden = true;
  }
  function resetForm() {
    $('url').value = '';
    $('pages').value = 1;
    document.querySelector('[name=mode][value=auto]').checked = true;
    $('scope').value='site';
    applyMode();
    updateInputs();
    $('url').focus();
  }
  function render(data) {
    const state = data.status;
    if (!state) { showError(data.error || '暂时无法读取任务状态。'); return; }
    const running = active.includes(state);
    const initial = state === 'idle';
    const changed = lastStatus !== state;
    if (changed) {
      $('formError').hidden = $('taskError').hidden = true;
      $('notes').open = false;
      window.scrollTo(0,0);
    }
    lastStatus = state;
    showPath('directory',data.directory || '');
    $('setup').hidden = !initial;
    $('activity').hidden = initial;
    $('activity').dataset.state = state;
    if (data.error) showError(data.error);
    if (initial) return;
    const headings = {
      running:'正在归档', rendering:'正在加载动态网页', manual:({login:'等待网站确认',login_loop:'网站仍在要求登录',callback:'等待网站跳回目标页',verify:'需要人工验证',away:'等待回到目标页',timeout:'网页仍在加载'})[data.reason] || '等待网页就绪', stopping:'正在停止', cancelled:'已停止',
      restricted:'已按所选抓取规则停止', preview:data.total > 1 ? '逐页预览' : '确认后保存这一页',
      error:'暂时无法归档', partial:'已保存可用内容', done:'归档完成'
    };
    $('statusTitle').textContent = headings[state];
    const preview = state === 'preview';
    const restricted = state === 'restricted';
    $('statusIcon').setAttribute('href', preview ? '#world' :
      (restricted || state === 'manual' || state === 'error' || state === 'partial') ?
        '#alert' : running ? '#smart' : state === 'cancelled' ? '#minus' : '#check');
    $('message').textContent = data.message || '';
    $('countPages').textContent = (data.pages || 0) + (running ? ' / ' + data.total : '');
    $('countImages').textContent = data.images || 0;
    $('countNotes').textContent = data.skipped || 0;
    $('progress').hidden = !running || preview;
    $('counts').hidden = preview || restricted;
    $('clipInfo').hidden = !preview && !restricted;
    $('fallback').hidden = !restricted;
    $('reopen').hidden = $('saveCurrent').hidden = !preview;
    const many = data.total > 1;
    const saved = data.pages || 0;
    $('saveCurrent').disabled = !data.viewer;
    $('saveCurrent').textContent = many ? '加入第 ' + (saved+1) + ' 页' : '保存当前页';
    $('fallback').textContent = many ? '打开逐页预览' : '打开单页预览';
    $('reopen').textContent = data.viewer ? '查看预览' : '重新打开预览';
    $('stop').textContent = preview ? (saved ? '完成并保留 ' + saved + ' 页' : '返回修改') : '停止归档';
    $('nextAddress').hidden = !preview || !many;
    if (restricted) {
      $('clipLabel').textContent = '为何会停止？';
      $('clipDetail').textContent = '你选择了“先检查 robots.txt”。程序读取规则后停止了自动抓取，未下载正文。';
      $('clipHint').textContent = many ? '如有权保存，可逐页预览并确认，最多合并 ' + data.total + ' 页。' : '如有权保存，可在预览中查看并确认当前页面。';
    } else if (preview) {
      if (changed) $('otherUrl').value = '';
      $('clipLabel').textContent = many ? '已加入 ' + saved + ' / ' + data.total + ' 页' : '本次只保存一页';
      $('clipDetail').textContent = many ? '每次确认都会更新同一份文档。可以点击站内链接，或输入另一个网址并点“前往”。' : {
        text: '将当前显示的文字和来源网址整理成 HTML 与 Markdown，不另存图片。',
        images: '提取已显示且浏览器允许读取的图片，去重后生成本地图库。',
        auto: '保留当前显示的文字、来源网址和浏览器允许读取的图片。'
      }[data.mode];
      $('clipHint').textContent = (mac ? '也可以在预览窗口右上角保存，或按 ⌘S。' : '') + '请勿在预览中登录。';
    }
    const progress = Math.round(Math.min(99, Math.max(2, ((data.pages||0)+(data.fraction??.18))/(data.total||1)*100)));
    $('progress').firstElementChild.style.width = progress + '%';
    $('progress').setAttribute('aria-valuenow', progress);
    $('manual').hidden = state !== 'manual' && state !== 'rendering';
    if (!$('manual').hidden) {
      const engine = data.browser === 'chrome' ? '独立 Chrome 窗口' : '内置窗口';
      const notice = data.fallback ? '未能启动 Chrome，已用内置窗口。' : '';
      const instructions = {
        login: '请核对网站域名。如页面提供扫码登录，可用官方 App 确认。无需点击返回，程序会等待 ' + data.domain + ' 出现。',
        login_loop: '无需反复点“快速进入”。若网站仍要求身份核验，可换用下方的网页文件导入。',
        callback: '请等网站跳回 ' + data.domain + '。若已进入其他页面，可在同一窗口打开原网址。',
        verify: '请在网站上自行完成验证。目标内容出现时自动继续。',
        away: '当前窗口显示其他页面，只有 ' + data.domain + ' 的原目标内容会被保存。',
        timeout: '可以等待页面继续加载，或选择重新载入。'
      };
      $('manualText').textContent = notice + (instructions[data.reason] ||
        '正在等待 ' + data.domain + ' 的文字和图片稳定。完成后自动保存，无需点击。');
      $('openViewer').textContent = data.viewer ? '查看' + engine : '正在打开…';
      $('openViewer').disabled = !data.viewer;
      $('resume').hidden = state !== 'manual' || !['timeout','away'].includes(data.reason);
      $('resume').textContent = data.reason === 'timeout' ? '重新载入' : '返回目标页';
      $('resume').disabled = !data.viewer;
      $('importWaiting').hidden = $('saveHint').hidden = state !== 'manual';
      $('saveHint').textContent = '常用浏览器里能看到内容？按 ' + (mac ? '⌘S' : 'Ctrl+S') +
        ' 保存完整网页，再导入。仅整理此页，保留已存页面，不再翻页。';
    }
    $('output').hidden = !data.hasOutput;
    if (data.hasOutput) showPath('location',data.location);
    $('reset').hidden = running;
    $('reset').textContent = data.hasOutput ? '新建归档' : '返回修改';
    $('stop').hidden = !running;
    $('stop').disabled = state === 'stopping';
    $('imageIndex').hidden = !data.hasOutput || !data.images;
    $('folderButton').hidden = $('read').hidden = !data.hasOutput;
    $('notes').hidden = restricted || !data.notes?.length;
    if (data.notes?.length) {
      const list = $('notes').querySelector('ul');
      list.replaceChildren();
      for (const item of data.notes) {
        const li=document.createElement('li');
        li.textContent = item.site + '　' + item.reason;
        list.append(li);
      }
      if (data.skipped > data.notes.length) {
        const li=document.createElement('li');
        li.textContent='其余记录见归档文件夹中的 manifest.json';
        list.append(li);
      }
    }
  }
  async function call(action, data={}) {
    if (!ready || (busy && action !== 'state')) return;
    clearTimeout(timer);
    const id = ++version;
    if (action !== 'state') { busy = true; showError(''); }
    try {
      const current = await window.pywebview.api.dispatch(key,action,data);
      if (id !== version) return;
      render(current);
      if (active.includes(current.status)) timer = setTimeout(()=>call('state'), 480);
      return current;
    } catch (_) {
      showError('暂时无法连接本地程序，请重试。');
      if (active.includes(lastStatus)) timer = setTimeout(()=>call('state'), 1200);
    } finally {
      if (action !== 'state') busy = false;
    }
  }
  async function begin(action) {
    const url = $('url').value.trim();
    const pages = Number($('pages').value);
    if (!url) {
      showError('请先输入要保存的网页地址。');
      $('url').focus();return;
    }
    if (!Number.isInteger(pages) || pages < 1 || pages > 100) {
      showError('抓取页数应为 1 到 100 之间的整数。');
      $('pages').focus();return;
    }
    $('start').disabled = $('preview').disabled = $('fallback').disabled = true;
    await call(action, {url,pages,respectRobots:$('respectRobots').checked,mode:document.querySelector('input[name=mode]:checked').value,scope:$('scope').value});
    $('start').disabled = $('preview').disabled = $('fallback').disabled = false;
  }
  $('importLocal').onclick = $('importWaiting').onclick = () => call('import_file', {
    mode:document.querySelector('input[name=mode]:checked').value
  });
  $('setup').addEventListener('submit',event=>{event.preventDefault();begin('start');});
  $('preview').onclick = $('fallback').onclick = ()=>begin('preview');
  for (const [id,delta] of [['less',-1],['more',1]]) {
    $(id).onclick = ()=>{
      $('pages').value = Math.min(100, Math.max(1, Math.trunc(Number($('pages').value))+delta));
      updateInputs();
    };
  }
  $('pages').oninput = $('url').oninput = updateInputs;
  $('respectRobots').onchange = ()=>{
    $('requestHint').textContent = $('respectRobots').checked ?
      '先检查站点爬虫规则，跳过视频' : '直接读取公开网页，跳过视频';
  };
  $('goOther').onclick = async()=>{
    const url = $('otherUrl').value.trim();
    if(!url) {showError('请输入要预览的网页地址。');return;}
    const state = await call('navigate',{url});
    if(state && !state.error) $('otherUrl').value = '';
  };
  $('otherUrl').onkeydown = event=>{
    if (event.key==='Enter') {event.preventDefault();$('goOther').click();}
  };
  $('clear').onclick = ()=>{ $('url').value=''; updateInputs(); $('url').focus(); };
  $('how').onclick = ()=>$('guide').showModal();
  $('closeGuide').onclick = ()=>$('guide').close();
  $('guide').addEventListener('click',event=>{
    const rect=$('guide').getBoundingClientRect();
    if(event.target===$('guide') && (event.clientX<rect.left || event.clientX>rect.right ||
       event.clientY<rect.top || event.clientY>rect.bottom)) $('guide').close();
  });
  const actions = {choose:'choose',read:'read',imageIndex:'imageIndex',folderButton:'folder',stop:'stop',reopen:'open_viewer',saveCurrent:'save_preview',openViewer:'open_viewer',resume:'resume',skip:'skip'};
  for (const [id,action] of Object.entries(actions)) $(id).onclick=()=>call(action);
  $('reset').onclick=async()=>{
    const clear = !$('read').hidden;
    const result = await call('reset');
    if (result?.status==='idle' && clear) resetForm();
  };
  window.addEventListener('dragover',e=>e.preventDefault());
  window.addEventListener('drop',e=>{
    e.preventDefault();
    const text=e.dataTransfer?.getData('text/plain')?.trim();
    if (text && !$('setup').hidden && /^https?:\/\//i.test(text)) {
      $('url').value=text; updateInputs();
    }
  });
const modeNotes = {
    auto: ['自动加载动态网页，保留正文、图片和可识别的商品链接。', 'HTML、Markdown 和图片'],
    text: ['保留正文、表格和链接，不下载图片。','HTML 和 Markdown'],
    images: ['并发下载并去重，按编号生成图库和 CSV 索引。','图片和离线图库']
  };
  const mac = /mac/i.test(navigator.platform);
  $('shortcut').textContent = mac ? '⌘ ↵' : 'Ctrl ↵';
  function applyMode() {
    const mode = document.querySelector('[name=mode]:checked').value;
    const [hint, formats] = modeNotes[mode];
    $('modeHint').textContent = hint;
    $('formats').textContent = formats;
    $('setup').dataset.mode = mode;
  }
  document.querySelectorAll('[name=mode]').forEach(el => el.onchange = applyMode);
  function appearance(dark) {
    document.documentElement.dataset.theme = dark ? 'dark':'light';
    $('theme').querySelector('use').setAttribute('href', dark ? '#sun':'#moon');
    $('theme').title = dark ? '切换浅色模式' : '切换深色模式';
    $('theme').setAttribute('aria-label',$('theme').title);
  }
  appearance(matchMedia('(prefers-color-scheme: dark)').matches);
  $('theme').onclick = ()=>appearance(document.documentElement.dataset.theme !== 'dark');
  $('paste').onclick = async ()=>{
    const response=await call('paste');
    if(response?.url){
      $('url').value=response.url;
      updateInputs();
    }
    $('url').focus();
  };
  window.addEventListener('keydown',event=>{
    if(document.querySelector('dialog[open]')) return;
    if((mac ? event.metaKey : event.ctrlKey) && event.key==='Enter' && !$('setup').hidden) {
      event.preventDefault();
      if(!busy && ready) $('setup').requestSubmit();
    }
    if((mac ? event.metaKey : event.ctrlKey) && event.key.toLowerCase()==='l' && !$('setup').hidden) {
      event.preventDefault();
      $('url').focus();
      $('url').select();
    }
  });
  let recentItems = [];
  function renderHistory() {
    const query = $('filter').value.trim().toLowerCase();
    const list = $('items');
    list.replaceChildren();
    const matching=recentItems.filter(item=>(item.title+' '+item.site).toLowerCase().includes(query));
    if(!matching.length) {
      const empty=document.createElement('p');
      empty.className='empty';
      empty.textContent = query ? '没有匹配的归档。' : '此位置还没有归档。完成第一次保存后，可以在这里重新打开。';
      list.append(empty); return;
    }
    for(const item of matching) {
      const row=document.createElement('div');
      row.className='recent';
      const open=document.createElement('button');
      open.className='document';
      const title=document.createElement('strong');
      title.textContent=item.title;
      const meta=document.createElement('span');
      meta.className='hint';
      meta.textContent=item.site+'  ·  '+item.pages+' 页  ·  '+item.images+' 张图  ·  '+item.date;
      open.append(title,meta);
      open.title='打开文档';
      open.onclick=()=>call('historyRead',{id:item.id});
      const folder=document.createElement('button');
      folder.className='icon-btn';
      folder.title='显示文件夹';
      folder.setAttribute('aria-label','显示文件夹');
      folder.append($('folderButton').querySelector('svg').cloneNode(true));
      folder.onclick=()=>call('historyFolder',{id:item.id});
      row.append(open,folder);list.append(row);
    }
  }
  $('history').onclick=async()=>{
    const result=await call('history');
    if(!result?.items)return;
    recentItems=result.items;
    $('libraryError').hidden=true;
    $('filter').value='';
    $('libraryPath').textContent=$('directory').textContent+'  ·  最近 30 个归档';
    renderHistory();
    $('library').showModal();
    $('filter').focus();
  };
  $('filter').oninput=renderHistory;
  $('closeLibrary').onclick=()=>$('library').close();
  $('library').addEventListener('close',()=>{recentItems=[];$('items').replaceChildren()});
  $('library').addEventListener('click',event=>{
    const rect=$('library').getBoundingClientRect();
    if (event.target===$('library')&&(event.clientX<rect.left || event.clientX>rect.right ||
       event.clientY<rect.top || event.clientY>rect.bottom)) $('library').close();
  });
  applyMode();
  function connect() {
    if (ready || !window.pywebview?.api?.dispatch) return;
    ready=true;
    $('start').disabled = $('preview').disabled = $('importLocal').disabled = false;
    call('state');
  }
  updateInputs();
  window.addEventListener('pywebviewready',connect);
  connect();
})();
