(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const key = '__CAPABILITY__';
  const active = ['running','manual','stopping'];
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
      running:'正在归档', manual:'需要你操作', stopping:'正在停止', cancelled:'已停止',
      error:'暂时无法归档', partial:'已保存可用内容', done:'归档完成'
    };
    $('statusTitle').textContent = headings[state];
    $('statusIcon').setAttribute('href', state === 'manual' || state === 'error' || state === 'partial'
        ? '#alert' : running ? '#smart' : state === 'cancelled' ? '#minus' : '#check');
    $('message').textContent = data.message || '';
    $('countPages').textContent = (data.pages || 0) + (running ? ' / ' + data.total : '');
    $('countImages').textContent = data.images || 0;
    $('countNotes').textContent = data.skipped || 0;
    $('progress').hidden = !running;
    const progress = Math.round(Math.min(99, Math.max(2, ((data.attempts||1)-.65)/(data.total||1)*100)));
    $('progress').firstElementChild.style.width = progress + '%';
    $('progress').setAttribute('aria-valuenow', progress);
    $('manual').hidden = state !== 'manual';
    if (state === 'manual') {
      $('manualText').textContent = '请打开 ' + data.domain
        + '，手动完成验证或等待内容显示，再回到这里读取当前页面。不要输入账号或密码。';
      $('openViewer').textContent = data.viewer ? '查看网页' : '打开网页';
      $('resume').disabled = !data.viewer;
    }
    $('output').hidden = !data.hasOutput;
    if (data.hasOutput) showPath('location',data.location);
    $('reset').hidden = running;
    $('reset').textContent = data.hasOutput ? '新建归档' : '返回修改';
    $('stop').hidden = !running;
    $('stop').disabled = state === 'stopping';
    $('folderButton').hidden = $('read').hidden = !data.hasOutput;
    $('notes').hidden = !data.notes?.length;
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
  $('setup').addEventListener('submit', async event=>{
    event.preventDefault();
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
    $('start').disabled=true;
    await call('start', {url,pages,mode:document.querySelector('input[name=mode]:checked').value,scope:$('scope').value});
    $('start').disabled=false;
  });
  for (const [id,delta] of [['less',-1],['more',1]]) {
    $(id).onclick = ()=>{
      $('pages').value = Math.min(100, Math.max(1, Math.trunc(Number($('pages').value))+delta));
      updateInputs();
    };
  }
  $('pages').oninput = $('url').oninput = updateInputs;
  $('clear').onclick = ()=>{ $('url').value=''; updateInputs(); $('url').focus(); };
  $('how').onclick = ()=>$('guide').showModal();
  $('closeGuide').onclick = ()=>$('guide').close();
  $('guide').addEventListener('click',event=>{
    const rect=$('guide').getBoundingClientRect();
    if(event.target===$('guide') && (event.clientX<rect.left || event.clientX>rect.right ||
       event.clientY<rect.top || event.clientY>rect.bottom)) $('guide').close();
  });
  const actions = {choose:'choose',read:'read',folderButton:'folder',stop:'stop',openViewer:'open_viewer',resume:'resume',skip:'skip'};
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
    auto: ['保留正文和插图，图片较多时自动排成图库。', 'HTML、Markdown 和图片'],
    text: ['保留正文、表格和链接，不下载图片。','HTML 和 Markdown'],
    images: ['优先下载清晰大图，去重后生成可点击的图库。','图片和离线图库']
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
    $('start').disabled=false;
    call('state');
  }
  updateInputs();
  window.addEventListener('pywebviewready',connect);
  connect();
})();
