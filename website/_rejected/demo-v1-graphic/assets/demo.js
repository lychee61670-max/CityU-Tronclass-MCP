(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // Reading progress
  const progress = $('.scroll-progress > span');
  let progressQueued = false;
  const updateProgress = () => {
    if (!progress) return;
    const max = document.documentElement.scrollHeight - window.innerHeight;
    progress.style.transform = `scaleX(${max > 0 ? Math.min(1, window.scrollY / max) : 0})`;
    progressQueued = false;
  };
  window.addEventListener('scroll', () => {
    if (!progressQueued) {
      progressQueued = true;
      requestAnimationFrame(updateProgress);
    }
  }, { passive: true });
  updateProgress();

  // Reveal on scroll
  const revealItems = $$('[data-reveal]');
  if (!reduceMotion && 'IntersectionObserver' in window) {
    const revealObserver = new IntersectionObserver((entries, observer) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add('is-visible');
        observer.unobserve(entry.target);
      });
    }, { threshold: 0.12, rootMargin: '0px 0px -6% 0px' });
    revealItems.forEach((item) => revealObserver.observe(item));
  } else {
    revealItems.forEach((item) => item.classList.add('is-visible'));
  }

  // Active section in navigation
  const navLinks = $$('[data-nav-link]');
  if (navLinks.length && 'IntersectionObserver' in window) {
    const linkById = new Map(navLinks.map((link) => [link.getAttribute('href')?.slice(1), link]));
    const sectionObserver = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        navLinks.forEach((link) => link.removeAttribute('aria-current'));
        const active = linkById.get(entry.target.id);
        if (active) active.setAttribute('aria-current', 'location');
      });
    }, { rootMargin: '-32% 0px -58% 0px', threshold: 0 });
    $$('main section[id]').forEach((section) => sectionObserver.observe(section));
  }

  // Scenario tabs
  $$('[data-tabs]').forEach((group) => {
    const name = group.dataset.tabs;
    const tabs = $$('[data-scenario]', group);
    const panels = $$(`[data-scenario-panel="${name}"]`);
    const activate = (value) => {
      tabs.forEach((tab) => {
        const selected = tab.dataset.scenario === value;
        tab.setAttribute('aria-selected', String(selected));
        tab.tabIndex = selected ? 0 : -1;
      });
      panels.forEach((panel) => {
        panel.hidden = panel.dataset.scenarioId !== value;
      });
    };
    tabs.forEach((tab, index) => {
      tab.addEventListener('click', () => activate(tab.dataset.scenario));
      tab.addEventListener('keydown', (event) => {
        if (!['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        let next = index;
        if (event.key === 'ArrowDown' || event.key === 'ArrowRight') next = (index + 1) % tabs.length;
        if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length;
        if (event.key === 'Home') next = 0;
        if (event.key === 'End') next = tabs.length - 1;
        tabs[next].focus();
        activate(tabs[next].dataset.scenario);
      });
    });
    const initial = tabs.find((tab) => tab.getAttribute('aria-selected') === 'true') || tabs[0];
    if (initial) activate(initial.dataset.scenario);
  });

  // Accordion-style FAQ
  $$('[data-single-details]').forEach((group) => {
    const items = $$('details', group);
    items.forEach((item) => {
      item.addEventListener('toggle', () => {
        if (!item.open) return;
        items.forEach((other) => {
          if (other !== item) other.open = false;
        });
      });
    });
  });

  // Copy buttons
  const originalLabels = new WeakMap();
  const toast = $('.toast[data-toast]');
  let toastTimer;
  const showToast = (message) => {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add('is-visible');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove('is-visible'), 2200);
  };
  const fallbackCopy = (text) => {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    textarea.style.pointerEvents = 'none';
    document.body.appendChild(textarea);
    textarea.select();
    const ok = document.execCommand('copy');
    textarea.remove();
    if (!ok) throw new Error('Copy command failed');
  };
  const copyText = async (text) => {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    fallbackCopy(text);
  };
  document.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-copy-source], [data-copy-text]');
    if (!button) return;
    const source = button.dataset.copySource ? document.getElementById(button.dataset.copySource) : null;
    const text = button.dataset.copyText ?? source?.textContent?.trim() ?? '';
    if (!text) return;
    const label = $('[data-copy-label]', button) || button;
    if (!originalLabels.has(label)) originalLabels.set(label, label.textContent);
    try {
      await copyText(text);
      label.textContent = button.dataset.copiedLabel || '已複製';
      button.classList.add('is-copied');
      showToast(button.dataset.toast || '已複製到剪貼簿');
      setTimeout(() => {
        label.textContent = originalLabels.get(label);
        button.classList.remove('is-copied');
      }, 1800);
    } catch {
      showToast('未能自動複製，請手動選取文字');
    }
  });

  $$('[data-year]').forEach((node) => {
    node.textContent = String(new Date().getFullYear());
  });
})();
