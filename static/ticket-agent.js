(() => {
  'use strict';
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const labels = {COLLECTING:'待补充', AWAITING_CONFIRMATION:'待确认', SUPERSEDED:'已更新', SUBMITTED:'已提交', CANCELLED:'已取消'};

  function mount(root, {request, user, onCreated}) {
    const key = `ticket.agent.${user.id}`;
    const pendingKey = `${key}.confirmation`;
    let alive = true, busy = false, ready = false, cid = null, draft = null, messages = [], conversations = [];
    let retry = null, uncertain = null, modifying = false;
    const el = selector => root.querySelector(selector);
    root.innerHTML = `<div class="agent-heading"><div><span class="section-tag">有问题，聊一聊</span><h2>IT 服务助手 <span class="agent-online">在线</span></h2><p>查询报修进度，或描述遇到的故障。草稿由你确认后才会提交。</p></div><button id="agent-new" type="button" class="secondary">新会话</button></div><div class="agent-layout"><div class="agent-dialog"><div class="agent-history-bar"><label for="agent-conversation">会话记录</label><select id="agent-conversation" aria-label="选择会话"></select></div><div id="agent-messages" role="log" aria-label="当前会话消息" aria-live="polite"></div><div id="agent-notice" role="status"></div><form id="agent-form"><label class="sr-only" for="agent-input">消息或修改要求</label><textarea id="agent-input" rows="2" placeholder="例如：VPN 连接失败，提示连接超时。"></textarea><div class="agent-compose-foot"><span id="agent-mode">告诉我你遇到了什么问题</span><button id="agent-send" type="submit">发送</button></div></form></div><aside id="agent-draft" aria-label="当前工单草稿"></aside></div>`;

    function notice(text = '', retryFn = null) {
      if (!alive) return;
      retry = retryFn;
      el('#agent-notice').replaceChildren();
      if (text) {
        const span = document.createElement('span');
        span.textContent = text;
        el('#agent-notice').append(span);
      }
      if (retryFn) {
        const button = document.createElement('button');
        button.id = 'agent-retry'; button.type = 'button'; button.className = 'secondary'; button.textContent = '重试';
        button.disabled = busy;
        button.onclick = () => { if (!busy) retryFn(); };
        el('#agent-notice').append(button);
      }
    }
    function draw() {
      if (!alive) return;
      el('#agent-send').disabled = busy || !ready || Boolean(uncertain);
      el('#agent-send').textContent = busy ? '正在回复' : '发送';
      el('#agent-input').disabled = busy || !ready || Boolean(uncertain);
      el('#agent-new').disabled = busy || !ready || Boolean(uncertain);
      el('#agent-conversation').disabled = busy || !ready || Boolean(uncertain);
      el('#agent-mode').textContent = modifying ? '请输入修改要求，更新后需要重新确认' : '告诉我你遇到了什么问题';
      if (el('#agent-retry')) el('#agent-retry').disabled = busy;
      el('#agent-messages').innerHTML = messages.length ? messages.map(message => `<article class="chat-message ${message.role === 'user' ? 'from-user' : 'from-agent'}"><div class="chat-meta">${message.role === 'user' ? '我' : 'IT 服务助手'}${message.createdAt ? ` <time datetime="${escape(message.createdAt)}">${escape(new Date(message.createdAt).toLocaleString('zh-CN', {hour12:false}))}</time>` : ''}</div><div class="chat-bubble">${escape(message.content)}</div></article>`).join('') : `<div class="agent-welcome"><span class="assistant-symbol" aria-hidden="true">✦</span><h3>你好，${escape(user.username)}</h3><p>我可以帮你查询自己的工单，<br>也可以把故障描述整理成报修草稿。</p><div class="agent-suggestions"><button type="button" data-message="查询我的工单">查询我的工单</button><button type="button" data-message="我想报修">我想报修</button></div></div>`;
      root.querySelectorAll('[data-message]').forEach(button => {
        button.disabled = busy || !ready;
        button.onclick = () => { el('#agent-input').value = button.dataset.message; el('#agent-form').requestSubmit(); };
      });
      el('#agent-messages').scrollTop = el('#agent-messages').scrollHeight;
      if (!draft) {
        el('#agent-draft').innerHTML = '<div class="draft-placeholder"><span class="section-tag">工单草稿</span><h3>先沟通，再提交</h3><p>描述故障后，草稿会出现在这里。确认前不会创建工单。</p><ol><li>描述问题</li><li>核对或修改草稿</li><li>确认提交，等待 IT 接单</li></ol></div>';
        return;
      }
      const actionable = !busy && ready && !uncertain;
      const complete = draft.status === 'AWAITING_CONFIRMATION';
      const editable = complete || draft.status === 'COLLECTING';
      el('#agent-draft').innerHTML = `<div class="draft-card" data-draft-id="${escape(draft.draftId)}" data-version="${draft.version}"><div class="draft-heading"><span class="section-tag">工单草稿 · 第 ${draft.version} 版</span><span class="draft-status ${escape(draft.status)}">${escape(labels[draft.status] || draft.status)}</span></div><h3>${escape(draft.title || '标题待补充')}</h3><div class="draft-description">${escape(draft.description || '描述待补充')}</div>${draft.ticketNumber ? `<div class="draft-result">已提交工单<br><strong>${escape(draft.ticketNumber)}</strong></div>` : '<p class="draft-hint">确认提交后将生成正式工单号。</p>'}<div class="draft-actions"><button id="draft-confirm" type="button" ${!actionable || !complete ? 'disabled' : ''}>确认提交</button><button id="draft-modify" type="button" class="secondary" ${!actionable || !editable ? 'disabled' : ''}>修改</button><button id="draft-cancel" type="button" class="secondary" ${!actionable || !editable ? 'disabled' : ''}>取消</button></div></div>`;
      el('#draft-confirm').onclick = () => perform(reference('confirm'));
      el('#draft-cancel').onclick = () => perform(reference('cancel'));
      el('#draft-modify').onclick = () => {
        modifying = true; notice('请输入具体修改要求，发送后会生成新版本。'); draw();
        el('#agent-input').placeholder = '例如：描述补充为今天上午开始，同事的 VPN 可以正常连接。';
        el('#agent-input').focus();
      };
    }
    function reference(action) {
      return {action, conversationId:cid, draftId:draft.draftId, draftVersion:draft.version};
    }
    function remember() { if (cid) sessionStorage.setItem(key, cid); }
    function forgetPending() { uncertain = null; sessionStorage.removeItem(pendingKey); }
    function updateSelector() {
      const ids = [...new Set([cid, ...conversations.map(c => c.conversationId)].filter(Boolean))];
      el('#agent-conversation').innerHTML = '<option value="">新的会话</option>' + ids.map((id, index) => `<option value="${escape(id)}">会话 ${ids.length - index} · ${escape(id.slice(0, 8))}</option>`).join('');
      el('#agent-conversation').value = cid || '';
    }
    async function readCurrent() {
      if (!cid) return;
      const result = await request(`/api/agent/conversations/${encodeURIComponent(cid)}`);
      if (!alive) return;
      messages = result.messages; draft = result.draft; cid = result.conversationId; remember();
      if (uncertain && (draft?.status !== 'AWAITING_CONFIRMATION' || draft?.draftId !== uncertain.draftId || draft?.version !== uncertain.draftVersion)) forgetPending();
      draw();
    }
    async function syncHistory() {
      if (busy || !alive) return;
      busy = true; draw(); notice('正在读取会话');
      try { await readCurrent(); ready = true; notice(); }
      catch (error) { if (error.name !== 'AbortError') { ready = false; notice('会话读取失败，请重试', syncHistory); } }
      finally { busy = false; draw(); }
    }
    async function restore() {
      if (busy || !alive) return;
      busy = true; ready = false; draw(); notice('正在恢复会话');
      try {
        conversations = await request('/api/agent/conversations');
        if (!alive) return;
        const saved = sessionStorage.getItem(key);
        cid = conversations.some(c => c.conversationId === saved) ? saved : conversations[0]?.conversationId || null;
        try { uncertain = JSON.parse(sessionStorage.getItem(pendingKey) || 'null'); } catch { forgetPending(); }
        if (uncertain?.conversationId !== cid) forgetPending();
        await readCurrent();
        if (!alive) return;
        ready = true; updateSelector();
        if (uncertain) notice('提交结果待确认，可重试', () => perform({...uncertain}));
        else notice();
      } catch (error) {
        if (error.name !== 'AbortError') notice(error.status === 403 ? '没有访问该会话的权限' : '会话恢复失败，请重试', restore);
      } finally { busy = false; draw(); }
    }
    async function perform(payload) {
      if (busy || !ready || !alive) return;
      busy = true; notice('正在回复'); draw();
      const confirmation = payload.action === 'confirm';
      if (confirmation) sessionStorage.setItem(pendingKey, JSON.stringify(payload));
      try {
        const result = await request('/api/agent/chat', {method:'POST', body:JSON.stringify(payload)});
        if (!alive) return;
        if (confirmation) forgetPending();
        cid = result.conversationId; remember();
        conversations = [{conversationId:cid}, ...conversations.filter(c => c.conversationId !== cid)];
        messages.push({role:'user', content:payload.message || (confirmation ? '确认提交工单' : '取消草稿')}, {role:'assistant', content:result.reply});
        if (result.draft) draft = result.draft;
        modifying = false; el('#agent-input').value = '';
        el('#agent-input').placeholder = '继续描述问题，或查询我的工单';
        updateSelector(); draw();
        if (result.ticket) await onCreated();
        try { await readCurrent(); notice(); }
        catch (error) { if (error.name !== 'AbortError') notice('消息已处理，会话记录同步失败，请重试', syncHistory); }
      } catch (error) {
        if (!alive || error.name === 'AbortError') return;
        if (confirmation && (error.name === 'TimeoutError' || !error.status)) {
          uncertain = {...payload};
          notice('提交结果待确认，可重试', () => perform({...payload}));
        } else {
          if (confirmation) forgetPending();
          if (error.status === 409) {
            notice('草稿状态已变化，正在读取最新状态');
            try { await readCurrent(); notice('草稿状态已变化，请核对最新草稿'); }
            catch (readError) { if (readError.name !== 'AbortError') { ready = false; notice('草稿状态已变化，读取最新状态失败，请重试', restore); } }
          } else if (error.status === 403 || error.status === 404) {
            ready = false; notice(error.status === 403 ? '没有访问该会话的权限' : '会话不存在，请重新加载', restore);
          } else {
            notice(error.status === 503 ? '系统繁忙，请稍后重试' : '发送失败，请稍后重试', () => perform({...payload}));
          }
        }
      } finally { busy = false; draw(); }
    }
    el('#agent-form').onsubmit = event => {
      event.preventDefault();
      if (busy || !ready || uncertain) return;
      const message = el('#agent-input').value.trim();
      if (!message) { notice('请输入内容'); return; }
      perform({message, ...(cid ? {conversationId:cid} : {})});
    };
    el('#agent-new').onclick = () => {
      if (busy || !ready || uncertain) return;
      cid = null; draft = null; messages = []; modifying = false; sessionStorage.removeItem(key);
      el('#agent-input').value = ''; notice(); updateSelector(); draw();
    };
    el('#agent-conversation').onchange = async event => {
      if (busy || !ready || uncertain) return;
      cid = event.target.value || null; draft = null; messages = []; modifying = false;
      el('#agent-input').value = ''; notice(); remember(); draw();
      if (cid) await syncHistory();
    };
    restore();
    return {destroy() { alive = false; messages = []; draft = null; cid = null; root.replaceChildren(); }};
  }
  window.TicketAgent = {mount};
})();
