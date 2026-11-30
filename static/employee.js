(() => {
  'use strict';
  const tokenKey = 'ticket.token';
  const userKey = 'ticket.user';
  const noticeKey = 'ticket.loginNotice';
  const statuses = {OPEN: '待接单', IN_PROGRESS: '处理中', COMPLETED:'已完成', CLOSED: '已关闭（历史）'};
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let user = null;
  let tickets = [];
  let generation = 0;
  let loginBusy = false;
  let listBusy = false;
  let listReloadRequested = false;
  let agent = null;
  const pending = new Set();
  const app = () => document.querySelector('#app');
  const identity = () => document.querySelector('#identity');

  function clearSession() {
    generation++;
    agent?.destroy();
    agent = null;
    Object.keys(sessionStorage).filter(key => key.startsWith('ticket.agent.')).forEach(key => sessionStorage.removeItem(key));
    pending.forEach(controller => controller.abort());
    pending.clear();
    sessionStorage.removeItem(tokenKey);
    sessionStorage.removeItem(userKey);
    user = null;
    tickets = [];
    identity().replaceChildren();
    app().replaceChildren();
  }
  function leave(expired = false) {
    clearSession();
    if (expired) sessionStorage.setItem(noticeKey, '登录已过期，请重新登录');
    else sessionStorage.removeItem(noticeKey);
    location.replace('/login');
  }
  async function request(path, options = {}, authenticated = true) {
    const controller = new AbortController();
    const {timeoutMs = 25000, ...fetchOptions} = options;
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
    pending.add(controller);
    const revision = generation;
    const headers = {...options.headers};
    if (authenticated) headers.Authorization = `Bearer ${sessionStorage.getItem(tokenKey) || ''}`;
    if (options.body) headers['Content-Type'] = 'application/json';
    try {
      const response = await fetch(path, {...fetchOptions, headers, signal: controller.signal, cache: 'no-store'});
      if (revision !== generation) throw new DOMException('Session changed', 'AbortError');
      if (authenticated && response.status === 401) {
        leave(true);
        throw new DOMException('Session expired', 'AbortError');
      }
      if (!response.ok) {
        const error = new Error('Request failed');
        error.status = response.status;
        throw error;
      }
      const result = await response.json();
      if (revision !== generation) throw new DOMException('Session changed', 'AbortError');
      return result;
    } catch (error) {
      if (timedOut && revision === generation) throw new DOMException('Request timed out', 'TimeoutError');
      throw error;
    } finally { clearTimeout(timer); pending.delete(controller); }
  }
  function employeeAllowed(current) { return current?.role === 'EMPLOYEE' && Boolean(current.employeeId); }
  function showIdentity() {
    identity().innerHTML = `<div class="employee-identity"><span class="avatar">${escape(user.username?.slice(0, 1).toUpperCase())}</span><div><strong>${escape(user.username)}</strong><small>员工 · ${escape(user.employeeId)}</small></div></div><button id="logout" class="secondary">退出登录</button>`;
    document.querySelector('#logout').onclick = () => leave();
  }
  function renderLogin() {
    identity().innerHTML = '<span class="header-caption">员工服务门户</span>';
    const notice = sessionStorage.getItem(noticeKey) || '';
    sessionStorage.removeItem(noticeKey);
    app().innerHTML = `<div class="employee-auth"><section class="auth-story"><span class="section-tag">IT 服务 · 与你同行</span><h1>工作中的小故障，<br>交给我们来解决。</h1><p>登录企业服务台，在一个地方查看报修进度。<br>从提交到解决，每一步都有记录。</p><div class="story-preview" aria-hidden="true"><div class="preview-top"><span class="preview-icon">✓</span><span>办公网络恢复连接</span><span class="badge COMPLETED">已完成</span></div><div class="preview-line"></div><div class="preview-track"><span>问题已记录</span><span>IT 正在处理</span><strong>恢复顺畅办公</strong></div></div><p class="story-foot">让支持更及时，让工作更专注。</p></section><section class="panel employee-login"><span class="section-tag">欢迎回来</span><h2>员工登录</h2><p class="muted">使用你的账号，查看属于你的工单。</p><div id="login-notice" class="notice" role="status">${escape(notice)}</div><form id="login-form" novalidate><label for="username">账号</label><input id="username" name="username" autocomplete="username" placeholder="请输入账号" required><label for="password">密码</label><input id="password" name="password" type="password" autocomplete="current-password" placeholder="请输入密码" required><div id="error" class="error" role="alert"></div><button id="login-button" class="submit" type="submit">登录</button></form><a class="switch" href="/admin/login">IT 人员管理端登录</a></section></div>`;
    document.querySelector('#login-form').onsubmit = async event => {
      event.preventDefault();
      if (loginBusy) return;
      const errorNode = document.querySelector('#error');
      const username = document.querySelector('#username').value.trim();
      const password = document.querySelector('#password').value;
      errorNode.textContent = '';
      if (!username || !password.trim()) {
        errorNode.textContent = '请填写完整的账号和密码';
        return;
      }
      loginBusy = true;
      const button = document.querySelector('#login-button');
      button.disabled = true;
      button.textContent = '登录中';
      // Do not reuse any previous account's token or cached identity.
      sessionStorage.removeItem(tokenKey);
      sessionStorage.removeItem(userKey);
      try {
        const login = await request('/api/auth/login', {method: 'POST', body: JSON.stringify({username, password})}, false);
        if (typeof login.token !== 'string' || !login.token) throw new Error('Missing token');
        sessionStorage.setItem(tokenKey, login.token);
        user = await request('/api/auth/me');
        sessionStorage.setItem(userKey, JSON.stringify(user));
        if (!employeeAllowed(user)) {
          errorNode.textContent = '该账号没有员工页面访问权限';
          return;
        }
        location.assign('/tickets');
      } catch (error) {
        if (error.name === 'AbortError') return;
        sessionStorage.removeItem(tokenKey);
        sessionStorage.removeItem(userKey);
        user = null;
        errorNode.textContent = error.status === 401 ? '账号或密码错误' :
          error.status === 403 ? '该账号没有员工页面访问权限' : '登录失败，请稍后重试';
      } finally {
        loginBusy = false;
        button.disabled = false;
        button.textContent = '登录';
      }
    };
  }
  async function loadTickets() {
    if (listBusy) { listReloadRequested = true; return; }
    listBusy = true;
    tickets = [];
    const list = document.querySelector('#list');
    const refresh = document.querySelector('#refresh');
    refresh.disabled = true;
    list.innerHTML = '<div class="list-state" role="status"><span class="spinner" aria-hidden="true"></span><p>正在加载工单</p></div>';
    try {
      const result = await request('/api/tickets');
      if (!Array.isArray(result)) throw new Error('Invalid ticket list');
      tickets = result;
      document.querySelector('#ticket-count').textContent = String(tickets.length);
      if (!tickets.length) {
        list.innerHTML = '<div class="list-state"><span class="empty-icon" aria-hidden="true">▤</span><h3>您目前没有工单</h3><p>你的报修记录将在这里显示。</p></div>';
        return;
      }
      list.innerHTML = `<div class="table-wrap"><table id="tickets-table"><caption class="sr-only">当前员工的工单</caption><thead><tr><th scope="col">工单号</th><th scope="col">标题</th><th scope="col">描述</th><th scope="col">状态</th></tr></thead><tbody>${tickets.map(ticket => `<tr class="ticket" data-number="${escape(ticket.ticketNumber)}"><td class="number" data-label="工单号">${escape(ticket.ticketNumber)}</td><td class="ticket-title" data-label="标题">${escape(ticket.title)}</td><td class="ticket-description" data-label="描述">${escape(ticket.description)}</td><td data-label="状态"><span class="badge ${['OPEN','IN_PROGRESS','COMPLETED','CLOSED'].includes(ticket.status) ? ticket.status : ''}">${escape(statuses[ticket.status] || ticket.status)}</span></td></tr>`).join('')}</tbody></table></div>`;
    } catch (error) {
      if (error.name === 'AbortError') return;
      if (document.querySelector('#ticket-count')) document.querySelector('#ticket-count').textContent = '—';
      list.innerHTML = '<div class="list-state"><span class="failure-icon" aria-hidden="true">!</span><h3>工单加载失败</h3><p>暂时无法获取工单，请稍后重试。</p><button id="retry" type="button">重试</button></div>';
      document.querySelector('#retry').onclick = loadTickets;
    } finally {
      listBusy = false;
      if (refresh.isConnected) refresh.disabled = false;
      if (listReloadRequested && refresh.isConnected) { listReloadRequested = false; loadTickets(); }
    }
  }
  function renderTickets() {
    showIdentity();
    if (!employeeAllowed(user)) {
      app().innerHTML = '<section class="panel denied"><span class="section-tag">访问权限</span><h1>该账号没有员工页面访问权限</h1><p class="muted">请使用普通员工账号登录。</p><button id="switch-account">切换账号</button></section>';
      document.querySelector('#switch-account').onclick = () => leave();
      return;
    }
    app().innerHTML = `<div class="employee-heading"><div><span class="section-tag">员工工作台</span><h1>我的工单</h1><p>从问题出现，到恢复如常。在这里关注每一步进展。</p></div><button id="refresh" class="secondary">刷新工单</button></div><section class="panel ticket-panel"><div class="list-heading"><div><h2>全部工单 <span id="ticket-count" class="count">—</span></h2><p>仅展示由你创建的工单，已关闭记录也会保留。</p></div><span class="private-label">个人工单记录</span></div><div id="list"></div></section><p class="workspace-foot">工单状态由 IT 人员更新，点击刷新可获取最新进展。</p>`;
    document.querySelector('#refresh').onclick = loadTickets;
    const agentRoot = document.createElement('section');
    agentRoot.className = 'panel agent-panel';
    document.querySelector('.ticket-panel').before(agentRoot);
    agent = window.TicketAgent.mount(agentRoot, {request, user, onCreated: loadTickets});
    return loadTickets();
  }
  async function start() {
    document.body.classList.add('employee');
    document.querySelector('.brand span').textContent = '工单服务台';
    document.querySelector('.brand small').textContent = '企业 IT 支持';
    if (location.pathname === '/') { location.replace('/login'); return; }
    if (location.pathname === '/login') { renderLogin(); return; }
    if (!sessionStorage.getItem(tokenKey)) { leave(); return; }
    // The cached user is never used as the source of identity or permission.
    sessionStorage.removeItem(userKey);
    try {
      user = await request('/api/auth/me');
      sessionStorage.setItem(userKey, JSON.stringify(user));
      await renderTickets();
    } catch (error) {
      if (error.name === 'AbortError') return;
      app().innerHTML = '<section class="panel denied"><h1>登录身份验证失败</h1><p>暂时无法验证当前身份，请重试。</p><button id="identity-retry">重试</button></section>';
      document.querySelector('#identity-retry').onclick = () => location.reload();
    }
  }
  window.EmployeePortal = {start};
})();
