(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  // Shared inline SVG symbols. Inline keeps the pages fully functional from file://.
  const sprite = `
    <svg aria-hidden="true" style="position:absolute;width:0;height:0;overflow:hidden">
      <symbol id="i-star" viewBox="0 0 24 24"><g fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><path d="M12 2.2v19.6M2.2 12h19.6"/><path d="M3.5 7.1l17 9.8M20.5 7.1l-17 9.8"/><path d="M7.1 3.5l9.8 17M16.9 3.5l-9.8 17"/></g></symbol>
      <symbol id="i-plus" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></symbol>
      <symbol id="i-search" viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/></symbol>
      <symbol id="i-sliders" viewBox="0 0 24 24"><path d="M4 7h7M15 7h5M4 17h3M11 17h9"/><circle cx="13" cy="7" r="2"/><circle cx="9" cy="17" r="2"/></symbol>
      <symbol id="i-chat" viewBox="0 0 24 24"><path d="M5 5.5h14v11H9.5L5 20z"/></symbol>
      <symbol id="i-folder" viewBox="0 0 24 24"><path d="M3.5 7h6l2-2h9v13h-17z"/></symbol>
      <symbol id="i-grid" viewBox="0 0 24 24"><rect x="4" y="4" width="6" height="6" rx="1"/><rect x="14" y="4" width="6" height="6" rx="1"/><rect x="4" y="14" width="6" height="6" rx="1"/><rect x="14" y="14" width="6" height="6" rx="1"/></symbol>
      <symbol id="i-code" viewBox="0 0 24 24"><path d="m8.5 8.5-4 3.5 4 3.5M15.5 8.5l4 3.5-4 3.5M13.5 5.5l-3 13"/></symbol>
      <symbol id="i-chev" viewBox="0 0 24 24"><path d="m7 9.5 5 5 5-5"/></symbol>
      <symbol id="i-panel" viewBox="0 0 24 24"><rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M9.5 4.5v15"/></symbol>
      <symbol id="i-lock" viewBox="0 0 24 24"><rect x="6" y="10" width="12" height="10" rx="2"/><path d="M8.5 10V7.5a3.5 3.5 0 0 1 7 0V10"/></symbol>
      <symbol id="i-share" viewBox="0 0 24 24"><path d="M12 15V4M8 8l4-4 4 4M5 14v5h14v-5"/></symbol>
      <symbol id="i-copy" viewBox="0 0 24 24"><rect x="8" y="8" width="11" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h2"/></symbol>
      <symbol id="i-thumb-up" viewBox="0 0 24 24"><path d="M7 10v10H4V10h3Zm0 0 4-7c1.8 0 2.8 1.2 2.3 3L12.7 10H18a2 2 0 0 1 1.9 2.6l-2 6A2.2 2.2 0 0 1 15.8 20H7"/></symbol>
      <symbol id="i-thumb-down" viewBox="0 0 24 24"><path d="M17 14V4h3v10h-3Zm0 0-4 7c-1.8 0-2.8-1.2-2.3-3l.6-4H6a2 2 0 0 1-1.9-2.6l2-6A2.2 2.2 0 0 1 8.2 4H17"/></symbol>
      <symbol id="i-refresh" viewBox="0 0 24 24"><path d="M19 8a8 8 0 1 0 1 6M19 3v5h-5"/></symbol>
      <symbol id="i-menu" viewBox="0 0 24 24"><path d="M4 7h16M4 12h16M4 17h16"/></symbol>
      <symbol id="i-file" viewBox="0 0 24 24"><path d="M7 3.5h7l3 3V20.5H7z"/><path d="M14 3.5v3h3M9.5 12h5M9.5 15.5h5"/></symbol>
      <symbol id="i-voice" viewBox="0 0 24 24"><path d="M5 10v4M9 7v10M13 4v16M17 8v8M21 11v2"/></symbol>
      <symbol id="i-arrow" viewBox="0 0 24 24"><path d="M5 12h14M14 7l5 5-5 5"/></symbol>
      <symbol id="i-check" viewBox="0 0 24 24"><path d="m5 12.5 4.5 4.5L19 7.5"/></symbol>
    </svg>`;
  document.body.insertAdjacentHTML('afterbegin', sprite);

  // One faithful Claude web mockup shared by the homepage directions.
  const claudeMockup = `
    <div class="claude-frame" aria-label="Claude 网页版界面示意">
      <div class="browser-bar" aria-hidden="true">
        <span class="browser-dots"><i></i><i></i><i></i></span>
        <span class="address"><svg class="ico"><use href="#i-lock"/></svg>claude.ai</span>
        <span class="browser-actions"><svg class="ico"><use href="#i-share"/></svg><svg class="ico"><use href="#i-plus"/></svg></span>
      </div>
      <div class="claude-ui">
        <aside class="claude-sidebar" aria-label="Claude 侧栏示意">
          <div class="claude-brand-row"><span class="claude-wordmark">Claude</span><span class="side-icon-btn" aria-hidden="true"><svg class="ico"><use href="#i-panel"/></svg></span></div>
          <div class="side-primary" aria-hidden="true">
            <div class="side-item new"><svg class="ico"><use href="#i-plus"/></svg>New chat</div>
            <div class="side-item"><svg class="ico"><use href="#i-search"/></svg>Search</div>
            <div class="side-item"><svg class="ico"><use href="#i-sliders"/></svg>Customize</div>
          </div>
          <div class="side-divider" aria-hidden="true"></div>
          <div class="side-group" aria-hidden="true">
            <div class="side-item"><svg class="ico"><use href="#i-chat"/></svg>Chats</div>
            <div class="side-item"><svg class="ico"><use href="#i-folder"/></svg>Projects</div>
            <div class="side-item"><svg class="ico"><use href="#i-grid"/></svg>Artifacts</div>
            <div class="side-item"><svg class="ico"><use href="#i-code"/></svg>Code</div>
          </div>
          <div class="side-label">Recents</div>
          <div class="recents" role="tablist" aria-label="Claude 最近对话" data-tabs="assistant">
            <button class="recent-tab" type="button" role="tab" id="tab-time" aria-controls="panel-time" aria-selected="true" data-scenario="time" data-title="下周课表查询"><span class="recent-title">下周课表查询</span><span class="recent-more" aria-hidden="true">⋯</span></button>
            <button class="recent-tab" type="button" role="tab" id="tab-ddl" aria-controls="panel-ddl" aria-selected="false" data-scenario="ddl" data-title="待办与截止日" tabindex="-1"><span class="recent-title">待办与截止日</span><span class="recent-more" aria-hidden="true">⋯</span></button>
            <button class="recent-tab" type="button" role="tab" id="tab-file" aria-controls="panel-file" aria-selected="false" data-scenario="file" data-title="第 3 周课件" tabindex="-1"><span class="recent-title">第 3 周课件</span><span class="recent-more" aria-hidden="true">⋯</span></button>
          </div>
          <div class="side-account" aria-hidden="true"><span class="account-avatar">C</span><span>校园工作区</span><svg class="ico chev"><use href="#i-chev"/></svg></div>
        </aside>
        <div class="claude-main">
          <div class="conv-topbar">
            <span class="mobile-menu" aria-hidden="true"><svg class="ico"><use href="#i-menu"/></svg></span>
            <span class="conv-title">下周课表查询</span>
            <svg class="ico" aria-hidden="true"><use href="#i-chev"/></svg>
            <span class="conv-spacer"></span>
            <span class="conv-share" aria-hidden="true"><svg class="ico"><use href="#i-share"/></svg>Share</span>
          </div>
          <div class="conv-scroll">
            <article class="claude-turn" id="panel-time" role="tabpanel" aria-labelledby="tab-time" data-panel="time">
              <div class="claude-inner">
                <div class="user-msg">我下周有哪些课？</div>
                <div class="claude-reply">
                  <div class="tool-use"><svg class="claude-star star-mini" viewBox="0 0 24 24" aria-hidden="true"><use href="#i-star"/></svg><span>使用 CityU-Tronclass-MCP</span><span class="tool-chip">get_my_timetable</span><span class="tool-ok" aria-hidden="true">✓</span></div>
                  <p>这是下周的课表：</p>
                  <table class="md-table">
                    <thead><tr><th>星期</th><th>时间</th><th>课程</th><th class="room-head">教室</th></tr></thead>
                    <tbody>
                      <tr><td>周一</td><td class="num">10:00–11:40</td><td class="em">微观经济学</td><td class="muted room">L209</td></tr>
                      <tr><td>周二</td><td class="num">14:00–15:40</td><td class="em">商业统计学</td><td class="muted room">G302</td></tr>
                      <tr><td>周四</td><td class="num">09:00–10:40</td><td class="em">市场营销原理</td><td class="muted room">N105</td></tr>
                    </tbody>
                  </table>
                  <div class="reply-actions" aria-hidden="true"><svg class="ico"><use href="#i-copy"/></svg><svg class="ico"><use href="#i-thumb-up"/></svg><svg class="ico"><use href="#i-thumb-down"/></svg><svg class="ico"><use href="#i-refresh"/></svg></div>
                </div>
              </div>
            </article>
            <article class="claude-turn" id="panel-ddl" role="tabpanel" aria-labelledby="tab-ddl" data-panel="ddl" hidden>
              <div class="claude-inner">
                <div class="user-msg">最近有哪些作业要交？</div>
                <div class="claude-reply">
                  <div class="tool-use"><svg class="claude-star star-mini" viewBox="0 0 24 24" aria-hidden="true"><use href="#i-star"/></svg><span>使用 CityU-Tronclass-MCP</span><span class="tool-chip">list_todos</span><span class="tool-ok" aria-hidden="true">✓</span></div>
                  <p>最近 14 天有 2 项未完成的待办：</p>
                  <table class="md-table">
                    <thead><tr><th>截止</th><th>课程 / 作业</th><th>时间</th></tr></thead>
                    <tbody>
                      <tr><td>12月18日</td><td class="em">商业统计学 · 小组报告</td><td class="num">23:59</td></tr>
                      <tr><td>12月21日</td><td class="em">微观经济学 · 课后习题</td><td class="num">17:00</td></tr>
                    </tbody>
                  </table>
                  <div class="reply-actions" aria-hidden="true"><svg class="ico"><use href="#i-copy"/></svg><svg class="ico"><use href="#i-thumb-up"/></svg><svg class="ico"><use href="#i-thumb-down"/></svg><svg class="ico"><use href="#i-refresh"/></svg></div>
                </div>
              </div>
            </article>
            <article class="claude-turn" id="panel-file" role="tabpanel" aria-labelledby="tab-file" data-panel="file" hidden>
              <div class="claude-inner">
                <div class="user-msg">把第 3 周的 PPT 下载到工作区。</div>
                <div class="claude-reply">
                  <div class="tool-use"><svg class="claude-star star-mini" viewBox="0 0 24 24" aria-hidden="true"><use href="#i-star"/></svg><span>使用 CityU-Tronclass-MCP</span><span class="tool-chip">get_course_file_download_link</span><span class="tool-ok" aria-hidden="true">✓</span></div>
                  <p>老师允许下载这份课件。我已建立一个短时链接，Agent 可以自行领取：</p>
                  <div class="md-file"><svg class="ico" aria-hidden="true"><use href="#i-file"/></svg><span>Week 3 — 市场细分与定位.pptx</span><small>120 秒 · 一次性 · 单一文件</small></div>
                  <p>领取时会再次检查 <code>allow_download</code>，不需要把学校 Cookie 交给 Agent。</p>
                  <div class="reply-actions" aria-hidden="true"><svg class="ico"><use href="#i-copy"/></svg><svg class="ico"><use href="#i-thumb-up"/></svg><svg class="ico"><use href="#i-thumb-down"/></svg><svg class="ico"><use href="#i-refresh"/></svg></div>
                </div>
              </div>
            </article>
          </div>
          <div class="claude-composer-wrap" aria-hidden="true">
            <div class="claude-composer">
              <div class="composer-placeholder">Reply...</div>
              <div class="composer-bottom"><div class="composer-left"><span class="composer-plus"><svg class="ico"><use href="#i-plus"/></svg></span></div><div class="composer-right"><span class="model-select">Sonnet 4.6 <svg class="ico"><use href="#i-chev"/></svg></span><span class="voice-icon"><svg class="ico"><use href="#i-voice"/></svg></span></div></div>
            </div>
            <div class="composer-disclaimer">Claude is AI and can make mistakes. Please double-check responses.</div>
          </div>
        </div>
      </div>
    </div>`;
  $$('[data-claude-embed]').forEach((el) => { el.innerHTML = claudeMockup; });

  const header = $('[data-header]');
  const syncHeader = () => header?.classList.toggle('is-scrolled', window.scrollY > 8);
  window.addEventListener('scroll', syncHeader, { passive: true });
  syncHeader();

  const toast = $('.toast');
  let toastTimer;
  const showToast = (message) => {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add('is-visible');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove('is-visible'), 2000);
  };

  const reveals = $$('[data-reveal]');
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches || !('IntersectionObserver' in window)) {
    reveals.forEach((el) => el.classList.add('is-visible'));
  } else {
    const observer = new IntersectionObserver((entries, instance) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add('is-visible');
        instance.unobserve(entry.target);
      });
    }, { threshold: 0.09, rootMargin: '0px 0px -4% 0px' });
    reveals.forEach((el) => observer.observe(el));
  }

  const tabsRoot = $('[data-tabs="assistant"]');
  if (tabsRoot) {
    const tabs = $$('[data-scenario]', tabsRoot);
    const panels = $$('[data-panel]');
    const conversationTitle = $('.conv-title');
    const select = (value) => {
      tabs.forEach((tab) => {
        const active = tab.dataset.scenario === value;
        tab.setAttribute('aria-selected', String(active));
        tab.tabIndex = active ? 0 : -1;
        if (active && conversationTitle && tab.dataset.title) {
          conversationTitle.textContent = tab.dataset.title;
        }
      });
      panels.forEach((panel) => {
        panel.hidden = panel.dataset.panel !== value;
      });
    };
    tabs.forEach((tab, index) => {
      tab.addEventListener('click', () => select(tab.dataset.scenario));
      tab.addEventListener('keydown', (event) => {
        if (!['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        let next = index;
        if (event.key === 'ArrowDown' || event.key === 'ArrowRight') next = (index + 1) % tabs.length;
        if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length;
        if (event.key === 'Home') next = 0;
        if (event.key === 'End') next = tabs.length - 1;
        tabs[next].focus();
        select(tabs[next].dataset.scenario);
      });
    });
    select(tabs.find((tab) => tab.getAttribute('aria-selected') === 'true')?.dataset.scenario || tabs[0].dataset.scenario);
  }

  // Copy prompt buttons.
  $$('[data-copy], [data-copy-text]').forEach((button) => {
    const label = $('[data-copy-label]', button) || button;
    const defaultLabel = label.textContent;
    let timer;
    button.addEventListener('click', async () => {
      const source = button.dataset.copy ? document.getElementById(button.dataset.copy) : null;
      const sourceValue = source && 'value' in source ? source.value : source?.textContent;
      const text = (button.dataset.copyText ?? sourceValue ?? '').trim();
      if (!text) return;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(text);
        } else {
          const area = document.createElement('textarea');
          area.value = text;
          area.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
          document.body.appendChild(area);
          area.select();
          const ok = document.execCommand('copy');
          area.remove();
          if (!ok) throw new Error('copy failed');
        }
        label.textContent = '已复制';
        button.classList.add('is-copied');
        showToast(button.dataset.toast || '已复制到剪贴板');
        clearTimeout(timer);
        timer = setTimeout(() => {
          label.textContent = defaultLabel;
          button.classList.remove('is-copied');
        }, 1700);
      } catch {
        showToast('未能自动复制，请手动选取文字');
      }
    });
  });

  $$('[data-single-details]').forEach((group) => {
    const items = $$('details', group);
    items.forEach((item) => {
      item.addEventListener('toggle', () => {
        if (!item.open) return;
        items.forEach((other) => { if (other !== item) other.open = false; });
      });
    });
  });

  // Install composer: editable prompt + optional client-specific command.
  const agentSelect = $('[data-agent-select]');
  const promptArea = $('#install-prompt');
  if (agentSelect && promptArea) {
    const commands = {
      generic: 'cityu-tronclass-mcp connect <我的客户端名称>（支持该参数的客户端可加 --apply）',
      codex: 'cityu-tronclass-mcp connect codex --apply',
      'claude-desktop': 'cityu-tronclass-mcp connect claude-desktop --apply',
      cursor: 'cityu-tronclass-mcp connect cursor --apply',
      'cherry-studio': 'cityu-tronclass-mcp connect cherry-studio',
    };
    const composePrompt = (client) => [
      '请依项目 README 安装并接入 CityU-Tronclass-MCP：https://github.com/lychee61670-max/CityU-Tronclass-MCP',
      `创建 Python >= 3.11 虚拟环境，执行 pip install -e .，再以 ${commands[client] || commands.generic} 写入当前客户端的 MCP 配置，并保留既有配置。`,
      '先以 cityu-tronclass-mcp calendar list 验证公开查询是否正常；登录由我本人在本机执行 cityu-tronclass-mcp login-browser 完成，请勿向我索要学号、密码或 Cookie。',
    ].join('\n');
    const resizePrompt = () => {
      promptArea.style.height = 'auto';
      promptArea.style.height = `${Math.max(104, promptArea.scrollHeight + 2)}px`;
    };
    agentSelect.addEventListener('change', () => {
      promptArea.value = composePrompt(agentSelect.value);
      resizePrompt();
    });
    promptArea.addEventListener('input', resizePrompt);
    promptArea.value = composePrompt(agentSelect.value);
    resizePrompt();
    requestAnimationFrame(resizePrompt);
    window.addEventListener('resize', resizePrompt, { passive: true });
    if (document.fonts?.ready) document.fonts.ready.then(resizePrompt);
  }

  $$('[data-year]').forEach((el) => { el.textContent = String(new Date().getFullYear()); });
})();
