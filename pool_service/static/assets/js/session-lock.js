/* Unlock in place: the page and its pending editor state must survive a 423. */
(() => {
  const dialog = document.getElementById('session-lock-dialog');
  if (!dialog) return;
  const nativeFetch = window.fetch.bind(window);
  const pinForm = dialog.querySelector('[data-session-pin-form]');
  const passkey = dialog.querySelector('[data-session-passkey]');
  const error = dialog.querySelector('[data-session-lock-error]');
  let pending = null, resolveUnlock, submitting = false, locking = null;
  const inFlight = new Set();
  const next = () => location.pathname + location.search;
  const csrf = () => {
    const cookie = document.cookie.split('; ').find(value => value.startsWith('csrftoken='));
    return cookie ? decodeURIComponent(cookie.slice('csrftoken='.length)) : document.querySelector('[name=csrfmiddlewaretoken]')?.value || '';
  };

  function unlock() {
    if (!pending) {
      pending = new Promise(resolve => { resolveUnlock = resolve; });
      error.textContent = '';
      dialog.querySelector('[data-session-login]').hidden = true;
      dialog.querySelector('[data-session-resume]').hidden = true;
      // Committing a price field can open its own confirmation dialog on blur.
      // Complete that first, then put the PIN above every editor dialog.
      document.activeElement?.blur();
      dialog.showModal(); // Native top layer also covers open calculator dialogs.
    }
    return pending;
  }
  function complete() {
    const resolve = resolveUnlock;
    pending = null;
    pinForm?.reset();
    dialog.close();
    resolve?.();
    window.dispatchEvent(new Event('rovik:session-unlocked'));
  }
  async function submit(action) {
    if (submitting) return;
    submitting = true;
    error.textContent = '';
    const buttons = [...dialog.querySelectorAll('button')];
    buttons.forEach(button => { button.disabled = true; });
    try {
      // A server-side 423 may have opened the PIN while an idle lock is in flight.
      if (locking) await locking;
      const data = await action();
      if (String(data.user_id) !== dialog.dataset.userId) throw new Error('Войдите под исходной учётной записью, чтобы продолжить работу с этим расчётом.');
      complete();
    }
    catch (exception) {
      error.textContent = exception.message || 'Не удалось разблокировать. Повторите попытку.';
      dialog.querySelector('[data-session-login]').hidden = false;
      dialog.querySelector('[data-session-resume]').hidden = false;
    }
    finally { submitting = false; buttons.forEach(button => { button.disabled = false; }); }
  }
  dialog.addEventListener('cancel', event => event.preventDefault());
  pinForm?.addEventListener('submit', event => {
    event.preventDefault();
    const body = new URLSearchParams({pin: pinForm.elements.pin.value, next: next()});
    submit(async () => {
      const response = await nativeFetch(dialog.dataset.unlockUrl, {
        method: 'POST', credentials: 'same-origin', body,
        headers: {'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest'},
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data?.ok) {
        pinForm.elements.pin.value = '';
        pinForm.elements.pin.focus();
        throw new Error(data?.error || 'Не удалось разблокировать. Проверьте соединение и повторите попытку.');
      }
      return data;
    });
  });
  dialog.querySelector('[data-session-resume]').addEventListener('click', () => submit(async () => {
    const response = await nativeFetch(dialog.dataset.unlockUrl, {credentials: 'same-origin', headers: {'X-Requested-With': 'XMLHttpRequest'}});
    const data = await response.json().catch(() => null);
    if (!response.ok || !data?.ok) throw new Error('Войдите в другой вкладке под той же учётной записью или введите PIN.');
    return data;
  }));
  passkey?.addEventListener('click', () => submit(() => window.RovikWebAuthn.authenticate({next: next()})));

  // Aborting a catalog/search request must not cancel the shared PIN prompt.
  function waitForUnlock(signal) {
    const waiting = unlock();
    if (!signal) return waiting;
    signal.throwIfAborted();
    return new Promise((resolve, reject) => {
      const abort = () => reject(signal.reason || new DOMException('Aborted', 'AbortError'));
      signal.addEventListener('abort', abort, {once: true});
      waiting.then(resolve, reject).finally(() => signal.removeEventListener('abort', abort));
    });
  }
  async function request(url, options = {}) {
    if (locking) await locking;
    if (pending) await waitForUnlock(options.signal);
    const send = async () => {
      const headers = new Headers(options.headers);
      if (headers.has('X-CSRFToken')) headers.set('X-CSRFToken', csrf());
      const response = nativeFetch(url, {...options, headers});
      inFlight.add(response);
      try { return await response; } finally { inFlight.delete(response); }
    };
    const response = await send();
    if (response.status !== 423) return response;
    const data = await response.clone().json().catch(() => null);
    if (!data?.locked) return response;
    await waitForUnlock(options.signal);
    options.signal?.throwIfAborted();
    // Only the middleware's explicit rejection is retried, never an unknown write result.
    return send();
  }
  async function lock() {
    if (locking || pending) return;
    locking = (async () => {
      // Finish earlier calculator responses before changing the shared session.
      // New requests wait above, including the save following a recalculation.
      await Promise.allSettled([...inFlight]);
      const response = await nativeFetch(dialog.dataset.lockUrl, {
        method: 'POST', credentials: 'same-origin',
        headers: {'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest'},
        body: new URLSearchParams({next: next(), automatic: '1'}),
      });
      const data = await response.json();
      if (data.locked) unlock();
    })();
    try { await locking; } finally { locking = null; }
  }
  window.RovikSession = {fetch: request, lock, unlock, get locked() { return Boolean(pending); }};
})();
