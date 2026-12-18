(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  const header = $('[data-header]');
  const syncHeader = () => header?.classList.toggle('is-scrolled', window.scrollY > 8);
  window.addEventListener('scroll', syncHeader, { passive: true });
  syncHeader();

  // A single, calm entrance animation for large blocks.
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
    }, { threshold: 0.1, rootMargin: '0px 0px -5% 0px' });
    reveals.forEach((el) => observer.observe(el));
  }

  // Assistant panel inside the hero product window.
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

  // Copy install prompt.
  const copyButton = $('[data-copy]');
  if (copyButton) {
    const label = $('[data-copy-label]', copyButton);
    const defaultLabel = label.textContent;
    let timer;
    copyButton.addEventListener('click', async () => {
      const source = document.getElementById(copyButton.dataset.copy);
      const text = source?.textContent?.trim() || '';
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
        label.textContent = '已複製';
        copyButton.classList.add('is-copied');
        clearTimeout(timer);
        timer = setTimeout(() => {
          label.textContent = defaultLabel;
          copyButton.classList.remove('is-copied');
        }, 1800);
      } catch {
        label.textContent = '請手動複製';
        clearTimeout(timer);
        timer = setTimeout(() => {
          label.textContent = defaultLabel;
        }, 1800);
      }
    });
  }

  $$('[data-year]').forEach((el) => {
    el.textContent = String(new Date().getFullYear());
  });
})();
