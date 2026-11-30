(() => {
  'use strict';
  if (!location.pathname.startsWith('/admin')) { window.EmployeePortal.start(); return; }
  const app = document.querySelector('#app');
  const identity = document.querySelector('#identity');
  const tokenKey = 'ticket.token', userKey = 'ticket.user', noticeKey = 'ticket.adminNotice';
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const queues = {
    pending: {path:'/api/it/tickets/pending', title:'待接工单', empty:'暂无待接工单', items:[], phase:'idle', revision:0},
    assigned: {path:'/api/it/tickets/assigned', title:'我的处理中', empty:'暂无处理中工单', items:[], phase:'idle', revision:0},
    history: {path:'/api/it/tickets/history', title:'我的处理记录', empty:'暂无处理记录', items:[], phase:'idle', revision:0, page:1, pageSize:20, total:0},
  };
  const requests = new Set(), operations = new Set();
  let user = null, generation = 0, loginBusy = false, closingTicket = null;
  document.body.classList.add('admin-portal');
  document.querySelector('.brand span').textContent = 'IT 服务管理';
  document.querySelector('.brand small').textContent = '企业 IT 支持';

  function clearSession() {
    generation++;
    requests.forEach(controller => controller.abort()); requests.clear(); operations.clear();
    Object.keys(sessionStorage).filter(key => ['ticket.token','ticket.user','ticket.loginNotice',noticeKey].includes(key) || key.startsWith('ticket.agent.')).forEach(key => sessionStorage.removeItem(key));
    user = null;
    Object.values(queues).forEach(queue => { queue.items = []; queue.phase = 'idle'; queue.revision++; if ('page' in queue) { queue.page=1; queue.total=0; } });
    document.querySelectorAll('[data-admin-list]').forEach(node => node.replaceChildren());
    document.querySelector('#close-dialog')?.close(); closingTicket = null;
    identity.replaceChildren();
  }
  function leave(expired = false) {
    clearSession(); app.replaceChildren();
    if (expired) sessionStorage.setItem(noticeKey, '登录已过期，请重新登录');
    location.replace('/admin/login');
  }
  async function api(path, options = {}, authenticated = true) {
    const controller = new AbortController(), revision = generation;
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; controller.abort(); }, 25000);
    requests.add(controller);
    const headers = {...options.headers};
    if (authenticated) headers.Authorization = `Bearer ${sessionStorage.getItem(tokenKey) || ''}`;
    if (options.body) headers['Content-Type'] = 'application/json';
    try {
      const response = await fetch(path, {...options, headers, signal:controller.signal, cache:'no-store'});
      if (revision !== generation) throw new DOMException('Session changed', 'AbortError');
      if (authenticated && response.status === 401) { leave(true); throw new DOMException('Session expired', 'AbortError'); }
      if (!response.ok) { const error = new Error('请求失败'); error.status = response.status; throw error; }
      const result = await response.json();
      if (revision !== generation) throw new DOMException('Session changed', 'AbortError');
      return result;
    } catch (error) {
      if (timedOut && revision === generation) throw new DOMException('Request timed out', 'TimeoutError');
      throw error;
    } finally { clearTimeout(timer); requests.delete(controller); }
  }
  function setIdentity() {
    identity.innerHTML = `<span class="admin-avatar" aria-hidden="true">${escape(user.username?.slice(0,1).toUpperCase())}</span><span><strong>${escape(user.username)}</strong><small>${user.role === 'IT' ? 'IT 人员' : '员工'}</small></span><button class="secondary" id="logout">退出登录</button>`;
    document.querySelector('#logout').onclick = () => leave();
  }
  function notice(text, error = false) {
    const node = document.querySelector('#admin-notice');
    if (!node) return;
    node.textContent = text; node.className = error ? 'error' : 'notice';
    node.setAttribute('role', error ? 'alert' : 'status');
  }
  function denied() {
    setIdentity();
    app.innerHTML = '<section class="panel denied"><div class="eyebrow">访问权限</div><h1>该账号没有 IT 管理权限</h1><p class="muted">请使用 IT 账号登录管理端。</p><a href="/tickets">返回我的工单</a><button id="switch-account" class="secondary">切换 IT 账号</button></section>';
    document.querySelector('#switch-account').onclick = () => leave();
  }
  function renderLogin() {
    const message = sessionStorage.getItem(noticeKey) || '';
    sessionStorage.removeItem(noticeKey);
    identity.innerHTML = '<span class="admin-header-label">IT 人员工作台</span>';
    app.innerHTML = `<div class="auth"><section class="intro"><div class="eyebrow">IT 服务 · 管理工作台</div><h1>接住每一个问题，<br>推进每一次解决。</h1><p>集中查看待接工单，跟进自己的处理任务。<br>从接单到关闭，每一步都有记录。</p><div class="admin-login-flow"><span>待接单</span><i>→</i><span>处理中</span><i>→</i><span>已关闭</span></div></section><section class="panel admin-login"><span class="eyebrow">欢迎回来</span><h2>IT 管理端登录</h2><p class="muted">使用你的 IT 服务台账号继续</p><div id="login-notice" class="notice" role="status">${escape(message)}</div><form id="login-form" novalidate><label for="username">账号</label><input id="username" name="username" autocomplete="username" placeholder="请输入 IT 账号"><label for="password">密码</label><input id="password" name="password" type="password" autocomplete="current-password" placeholder="请输入密码"><div class="error" id="error" role="alert"></div><button id="login-button" class="submit" type="submit">登录</button></form><a class="switch" href="/login">前往员工登录</a></section></div>`;
    document.querySelector('#login-form').onsubmit = async event => {
      event.preventDefault(); if (loginBusy) return;
      const username = document.querySelector('#username').value.trim(), password = document.querySelector('#password').value;
      const errorNode = document.querySelector('#error'), button = document.querySelector('#login-button');
      errorNode.textContent = '';
      if (!username || !password.trim()) { errorNode.textContent = '请填写完整的账号和密码'; return; }
      clearSession(); loginBusy = true; button.disabled = true; button.textContent = '登录中';
      try {
        const result = await api('/api/auth/login', {method:'POST', body:JSON.stringify({username,password})}, false);
        if (typeof result.token !== 'string' || !result.token) throw new Error('Missing token');
        sessionStorage.setItem(tokenKey, result.token);
        user = await api('/api/auth/me');
        sessionStorage.setItem(userKey, JSON.stringify(user));
        if (user.role !== 'IT') { errorNode.textContent = '该账号没有 IT 管理权限'; return; }
        location.assign('/admin/tickets');
      } catch (error) {
        if (error.name === 'AbortError') return;
        clearSession();
        errorNode.textContent = error.status === 401 ? '账号或密码错误' : '登录失败，请稍后重试';
      } finally { loginBusy = false; button.disabled = false; button.textContent = '登录'; }
    };
  }
  function renderQueue(kind) {
    const queue = queues[kind], node = document.querySelector(`#${kind}-list`);
    if (!node || user?.role !== 'IT') return;
    document.querySelector(`#${kind}-count`).textContent = queue.phase === 'ready' ? (kind==='history' ? queue.total : queue.items.length) : '—';
    if (queue.phase === 'loading') {
      node.innerHTML = `<div class="admin-list-state" role="status"><span class="admin-spinner" aria-hidden="true"></span><p>正在加载${queue.title}</p></div>`;
    } else if (queue.phase === 'error') {
      node.innerHTML = `<div class="admin-list-state"><span class="state-symbol" aria-hidden="true">!</span><h3>${queue.title}加载失败</h3><p>${queue.forbidden ? '当前账号没有 IT 管理权限' : '暂时无法获取工单，请重试或刷新列表。'}</p><button type="button" class="secondary" id="${kind}-retry">重试</button></div>`;
      document.querySelector(`#${kind}-retry`).onclick = () => loadQueue(kind);
    } else if (!queue.items.length) {
      node.innerHTML = `<div class="admin-list-state"><span class="state-symbol" aria-hidden="true">✓</span><h3>${queue.empty}</h3><p>${kind === 'pending' ? '新提交的工单会出现在这里。' : kind === 'history' ? '完成的工单和历史关闭记录会保留在这里。' : '接单后，可以在这里跟进并完成工单。'}</p></div>`;
    } else if (kind === 'history') {
      node.innerHTML = queue.items.map(ticket => {
        const ended = ticket.status==='COMPLETED' ? ticket.completedAt : ticket.closedAt;
        const date = ended ? new Date(ended) : null;
        const time = date && !Number.isNaN(date.getTime()) ? date.toLocaleString('zh-CN',{hour12:false}) : '未记录';
        return `<article class="admin-ticket history-ticket" data-number="${escape(ticket.ticketNumber)}"><div class="ticket-head"><span class="number">${escape(ticket.ticketNumber)}</span><span class="badge ${ticket.status==='COMPLETED' ? 'COMPLETED' : 'CLOSED'}">${ticket.status==='COMPLETED' ? '已完成' : '已关闭（历史）'}</span></div><h3>${escape(ticket.title)}</h3><dl class="history-facts"><div><dt>处理说明</dt><dd class="history-resolution">${escape(ticket.resolutionSummary || '未记录')}</dd></div><div><dt>结束时间</dt><dd class="history-time">${escape(time)}</dd></div></dl><details><summary>查看完整问题描述</summary><p class="admin-description">${escape(ticket.description)}</p></details></article>`;
      }).join('');
      const pages=Math.max(1,Math.ceil(queue.total/queue.pageSize));
      node.insertAdjacentHTML('beforeend',`<nav class="history-pagination" aria-label="处理记录分页"><span>共 ${queue.total} 条 · 第 ${queue.page} / ${pages} 页</span><div><button id="history-prev" class="secondary" ${queue.page<=1 ? 'disabled' : ''}>上一页</button><button id="history-next" class="secondary" ${queue.page>=pages ? 'disabled' : ''}>下一页</button></div></nav>`);
      document.querySelector('#history-prev').onclick=()=>{ if(queue.page>1){ queue.page--; loadQueue('history'); } };
      document.querySelector('#history-next').onclick=()=>{ if(queue.page<pages){ queue.page++; loadQueue('history'); } };
    } else {
      node.innerHTML = queue.items.map(ticket => {
        const working = operations.has(ticket.ticketNumber);
        return `<article class="admin-ticket" data-number="${escape(ticket.ticketNumber)}"><div class="ticket-head"><span class="number">${escape(ticket.ticketNumber)}</span><span class="badge ${kind === 'pending' ? 'OPEN' : 'IN_PROGRESS'}">${kind === 'pending' ? '待接单' : '处理中'}</span></div><h3>${escape(ticket.title)}</h3><p class="admin-description">${escape(ticket.description)}</p><div class="admin-ticket-foot"><span>${kind === 'pending' ? '等待 IT 人员接单' : '由我跟进处理'}</span><button type="button" class="${kind === 'pending' ? 'claim' : 'complete-ticket secondary'}" ${working ? 'disabled' : ''}>${working ? (kind === 'pending' ? '接单中' : '完成中') : (kind === 'pending' ? '接单' : '完成工单')}</button></div></article>`;
      }).join('');
      node.querySelectorAll('.admin-ticket').forEach((card,index) => {
        const ticket = queue.items[index];
        card.querySelector('button').onclick = () => kind === 'pending' ? operate('claim',ticket) : askClose(ticket);
      });
    }
    const refresh = document.querySelector('#refresh');
    if (refresh) refresh.disabled = Object.values(queues).some(q => q.phase === 'loading');
  }
  async function loadQueue(kind) {
    const queue = queues[kind], revision = ++queue.revision;
    queue.items = []; queue.phase = 'loading'; queue.forbidden = false; renderQueue(kind);
    try {
      const result = await api(queue.path+(kind==='history' ? `?page=${queue.page}&pageSize=${queue.pageSize}` : ''));
      const items = kind==='history' ? result.items : result;
      if (revision !== queue.revision) return;
      if (!Array.isArray(items)) throw new Error('Invalid list');
      if(kind==='history') {
        if(!Number.isSafeInteger(result.total) || result.total<0) throw new Error('Invalid total');
        queue.total=result.total;
        const last=Math.max(1,Math.ceil(queue.total/queue.pageSize));
        if(queue.page>last){ queue.page=last; return await loadQueue('history'); }
      }
      queue.items = items; queue.phase = 'ready';
    } catch (error) {
      if (revision !== queue.revision || error.name === 'AbortError') return;
      queue.phase = 'error'; queue.forbidden = error.status === 403;
    } finally { if (revision === queue.revision) renderQueue(kind); }
  }
  async function refreshQueues() { await Promise.all(Object.keys(queues).map(loadQueue)); }
  function askClose(ticket) {
    if (operations.has(ticket.ticketNumber)) return;
    closingTicket = {ticketNumber:ticket.ticketNumber, title:ticket.title};
    document.querySelector('#close-ticket-number').textContent = ticket.ticketNumber;
    document.querySelector('#close-ticket-title').textContent = ticket.title;
    document.querySelector('#resolution-summary').value='';
    document.querySelector('#complete-error').textContent='';
    document.querySelector('#close-dialog').showModal();
  }
  async function operate(action, ticket) {
    const number = ticket.ticketNumber;
    if (operations.has(number)) return;
    const summary=action==='complete' ? document.querySelector('#resolution-summary').value.trim() : null;
    if(action==='complete' && !summary){ document.querySelector('#complete-error').textContent='请填写处理说明'; document.querySelector('#resolution-summary').focus(); return; }
    const revision = generation;
    operations.add(number); renderQueue('pending'); renderQueue('assigned'); notice('');
    if (action === 'complete') {
      document.querySelector('#close-confirm').disabled = true;
      document.querySelector('#close-confirm').textContent = '提交中';
      document.querySelector('#close-cancel').disabled = true;
      document.querySelector('#resolution-summary').disabled = true;
      document.querySelector('#complete-error').textContent='';
    }
    try {
      await api(`/api/tickets/${encodeURIComponent(number)}/${action}`, {method:'POST',...(action==='complete' ? {body:JSON.stringify({resolutionSummary:summary})} : {})});
      if (action === 'complete') { document.querySelector('#close-dialog')?.close(); queues.history.page=1; }
      notice(`${action === 'claim' ? '已接单' : '已完成'}：${number}`);
      await refreshQueues();
    } catch (error) {
      if (error.name === 'AbortError' || revision !== generation) return;
      const message = error.status === 409 ? '工单状态已变化' : error.status === 404 ? '工单不存在，请刷新列表' :
        error.status === 403 ? (action === 'complete' ? '没有完成该工单的权限，请刷新列表' : '当前账号没有 IT 接单权限') :
        error.name === 'TimeoutError' ? '操作结果待确认，请刷新列表查看最新状态' : '操作失败，请重试或刷新列表';
      notice(message, true);
      if(action==='complete') document.querySelector('#complete-error').textContent=message;
      if ([403,404,409].includes(error.status)) await refreshQueues();
    } finally {
      operations.delete(number);
      if (revision === generation) {
        Object.keys(queues).forEach(renderQueue);
        const confirm = document.querySelector('#close-confirm'), cancel = document.querySelector('#close-cancel');
        if (confirm) { confirm.disabled = false; confirm.textContent = '确认完成'; }
        if (cancel) cancel.disabled = false;
        const summaryInput=document.querySelector('#resolution-summary');
        if(summaryInput) summaryInput.disabled=false;
      }
    }
  }
  function renderWorkspace() {
    setIdentity();
    app.innerHTML = `<div class="page-heading admin-heading"><div><span class="eyebrow">IT 人员工作台</span><h1>工单管理</h1><p>接单、跟进，让办公恢复顺畅。</p></div><button class="secondary" id="refresh">刷新列表</button></div><div id="admin-notice" class="notice" role="status"></div><div class="admin-queues">${Object.entries(queues).map(([kind,queue]) => `<section class="panel admin-queue admin-queue-${kind}"><div class="admin-queue-heading"><span class="queue-icon ${kind}" aria-hidden="true">${kind === 'pending' ? '↙' : '↗'}</span><div><h2>${queue.title} <span class="admin-count" id="${kind}-count">—</span></h2><p>${kind === 'pending' ? '来自所有员工，等待接单的报修。' : kind === 'history' ? '本人已完成及历史关闭的工单。' : '仅展示由你接单、尚未完成的工单。'}</p></div></div><div id="${kind}-list" data-admin-list></div></section>`).join('')}</div><p class="admin-foot">填写处理说明并完成工单，员工即可查看最新进展。</p><dialog id="close-dialog" aria-labelledby="close-heading" aria-describedby="close-explanation"><div class="eyebrow">完成处理</div><h2 id="close-heading">是否确认已完成该工单？</h2><p id="close-explanation">确认后保存处理说明，员工将看到“已完成”状态。</p><div class="close-summary"><span id="close-ticket-number" class="number"></span><h3 id="close-ticket-title"></h3></div><label for="resolution-summary">处理说明（必填）</label><textarea id="resolution-summary" rows="3" placeholder="请描述采取的措施及验证结果" required></textarea><div id="complete-error" class="error" role="alert"></div><div class="close-actions"><button type="button" id="close-cancel" class="secondary">取消</button><button type="button" id="close-confirm">确认完成</button></div></dialog>`;
    document.querySelector('#refresh').onclick = refreshQueues;
    const dialog = document.querySelector('#close-dialog');
    document.querySelector('#close-cancel').onclick = () => dialog.close();
    document.querySelector('#close-confirm').onclick = () => { if (closingTicket) operate('complete', {...closingTicket}); };
    dialog.oncancel = event => { if (closingTicket && operations.has(closingTicket.ticketNumber)) event.preventDefault(); };
    // A queued close event from the previous opening may arrive after reopen.
    dialog.onclose = () => { if (!dialog.open) closingTicket = null; };
    return refreshQueues();
  }
  async function start() {
    if (location.pathname === '/admin/login') { renderLogin(); return; }
    if (location.pathname === '/admin' || location.pathname === '/admin/') { location.replace('/admin/tickets'); return; }
    if (!sessionStorage.getItem(tokenKey)) { leave(); return; }
    sessionStorage.removeItem(userKey);
    try {
      user = await api('/api/auth/me');
      sessionStorage.setItem(userKey, JSON.stringify(user));
      if (user.role !== 'IT') { denied(); return; }
      await renderWorkspace();
    } catch (error) {
      if (error.name === 'AbortError') return;
      app.innerHTML = '<section class="panel denied"><h1>登录身份验证失败</h1><p class="muted">暂时无法验证当前身份，请重试。</p><button id="identity-retry">重新加载</button></section>';
      document.querySelector('#identity-retry').onclick = () => location.reload();
    }
  }
  start();
})();
