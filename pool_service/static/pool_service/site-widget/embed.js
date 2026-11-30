(() => {
    'use strict';
    const script = document.currentScript;
    const widget = script && (script.dataset.rovikWidget || new URL(script.src).searchParams.get('widget'));
    if (!widget || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(widget) || !window.crypto || !window.fetch) return;
    const endpoint = new URL('/api/communications/website/widget/' + widget + '/', script.src).href;
    const stylesheet = new URL('widget.css', script.src).href;
    async function mount() {
        if (document.getElementById('rovik-website-widget')) return;
        const response = await fetch(endpoint, {credentials: 'omit', referrerPolicy: 'origin', cache: 'no-store'});
        if (!response.ok) return;
        const config = await response.json();
        if (!config.html || document.getElementById('rovik-website-widget')) return;
        const host = document.createElement('div');
        host.id = 'rovik-website-widget';
        const shadow = host.attachShadow({mode: 'open'});
        // Only the Service2 template supplies markup; all configurable text is HTML-escaped on the server.
        shadow.innerHTML = config.html;
        const root = shadow.getElementById('rovik-chat');
        const css = document.createElement('link');
        css.rel = 'stylesheet';
        css.href = stylesheet;
        css.addEventListener('load', () => start(root, config.page_context), {once: true});
        shadow.prepend(css);
        document.body.append(host);
    }
    function start(root, pageContext) {
        const invitation = root.querySelector('[data-chat-invitation]');
        const options = root.querySelector('[data-chat-options]');
        const siteOption = root.querySelector('[data-chat-site]');
        const launcher = root.querySelector('[data-chat-launcher]');
        const panel = root.querySelector('[data-chat-panel]');
        const log = root.querySelector('[data-chat-log]');
        const draft = root.querySelector('[data-chat-draft]');
        const contactForm = root.querySelector('[data-chat-contact]');
        const contactLabel = root.querySelector('[data-chat-contact-label]');
        const contactInput = root.querySelector('[data-chat-contact-input]');
        const contactNext = root.querySelector('[data-chat-contact-next]');
        const contactError = root.querySelector('[data-chat-contact-error]');
        const sendForm = root.querySelector('[data-chat-send]');
        const submit = root.querySelector('[data-chat-submit]');
        const status = root.querySelector('[data-chat-status]');
        const storageKey = 'rovik:widget:' + widget + ':tab';
        const activeChatKey = 'rovik:widget:' + widget + ':active';
        const lifetime = 12 * 60 * 60 * 1000;
        const waitingTime = 5000;
        const state = readState();

        let sending = false;
        let polling = false;
        let pollTimer = 0;
        let replyWaiting = false;

        function randomKey() {
            const bytes = new Uint8Array(16);
            window.crypto.getRandomValues(bytes);
            return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
        }

        function currentPagePath() {
            if (!pageContext) return undefined;
            const page = new URL(window.location.href);
            if (/^#!?\//.test(page.hash)) return undefined;
            let pathname;
            try { pathname = decodeURIComponent(page.pathname); } catch { return undefined; }
            if (new RegExp(pageContext.private_path).test(pathname.toLowerCase())) return undefined;
            const query = new URLSearchParams();
            for (const [name, pattern] of Object.entries(pageContext.query)) {
                const values = page.searchParams.getAll(name);
                if (!values.length) continue;
                if (values.length !== 1 || !new RegExp('^(?:' + pattern + ')$').test(values[0])) return undefined;
                query.set(name, values[0]);
            }
            const search = query.toString();
            if (!search && new RegExp(pageContext.index_path).test(pathname.toLowerCase())) {
                const tracking = new RegExp(pageContext.tracking_param);
                if (Array.from(page.searchParams.keys()).some(name => !tracking.test(name))) return undefined;
            }
            const path = page.pathname + (search ? '?' + search : '');
            return page.origin.length + path.length <= pageContext.max_length ? path : undefined;
        }

        function normalizePhone(value) {
            const phone = value.replace(/[\s().-]/g, '');
            if (!/^\+?[0-9]{10,15}$/.test(phone)) return '';
            if (/^[78][0-9]{10}$/.test(phone)) return '+7' + phone.slice(1);
            return /^[0-9]{10}$/.test(phone) ? '+7' + phone : phone;
        }

        function isCurrentChat(chat) {
            return Boolean(chat && /^[a-f0-9]{32}$/.test(chat.key) && Number.isFinite(chat.arrivedAt)
                && chat.arrivedAt <= Date.now() && Date.now() - chat.arrivedAt < lifetime);
        }

        function readActiveChat() {
            try {
                const active = JSON.parse(window.localStorage.getItem(activeChatKey));
                if (isCurrentChat(active) && typeof active.session === 'string') return active;
                if (active) window.localStorage.removeItem(activeChatKey);
            } catch {
                // The current tab can work without restoring a chat across tabs.
            }
            return null;
        }

        function readState() {
            const active = readActiveChat();
            try {
                const saved = JSON.parse(window.sessionStorage.getItem(storageKey));
                if (isCurrentChat(saved) && Array.isArray(saved.messages)
                    && (!active || saved.started || saved.pending || saved.name || saved.phone)) {
                    if (typeof saved.phone === 'string') saved.phone = normalizePhone(saved.phone);
                    return saved;
                }
            } catch {
                // Browsers can disable per-tab storage.
            }

            return {
                key: active ? active.key : randomKey(),
                session: active ? active.session : null,
                arrivedAt: active ? active.arrivedAt : window.performance.timeOrigin || Date.now(),
                invited: Boolean(active),
                name: '',
                phone: '',
                started: Boolean(active),
                pending: null,
                recentReplyIds: [],
                messages: [],
            };
        }

        function rememberActiveChat() {
            if (!state.started || !isCurrentChat(state)) return;
            try {
                // Keep only the opaque reply key here. Contact details and messages stay in this tab.
                window.localStorage.setItem(activeChatKey, JSON.stringify({key: state.key, session: state.session, arrivedAt: state.arrivedAt}));
            } catch {
                // Browsers can disable local storage.
            }
        }

        function remember() {
            try {
                window.sessionStorage.setItem(storageKey, JSON.stringify(state));
            } catch {
                // The current page keeps working without persistent storage.
            }
        }

        async function transport(action, payload, download = false) {
            const controller = new AbortController();
            const timeout = window.setTimeout(() => controller.abort(), 12000);
            try {
                const response = await window.fetch(endpoint, {
                    method: 'POST',
                    credentials: 'omit',
                    referrerPolicy: 'origin',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({action, session: state.session, ...payload}),
                    signal: controller.signal,
                });
                if (!response.ok) throw new Error(String(response.status));
                if (download) return await response.blob();
                return await response.json();
            } finally {
                window.clearTimeout(timeout);
            }
        }

        async function request(action, payload = {}, download = false) {
            if (!state.session) {
                if (action !== 'send') throw new Error('403');
                const grant = await transport('start', {});
                if (!grant.session) throw new Error('Invalid session');
                state.session = grant.session;
                remember();
            }
            return transport(action, payload, download);
        }

        function hideInvitation(rememberDismissal) {
            invitation.hidden = true;
            if (rememberDismissal) {
                state.invited = true;
                remember();
            }
        }

        function openOptions() {
            if (!root.querySelector('[data-chat-max]')) { openChat(); return; }
            hideInvitation(true);
            options.hidden = false;
            launcher.setAttribute('aria-expanded', 'true');
            launcher.setAttribute('aria-label', 'Закрыть выбор способа связи');
            siteOption.focus();
        }

        function setReplyWaiting(waiting) {
            replyWaiting = waiting;
            if (waiting) launcher.setAttribute('data-chat-reply-waiting', '');
            else launcher.removeAttribute('data-chat-reply-waiting');
            if (panel.hidden && options.hidden) {
                launcher.setAttribute('aria-label', waiting ? 'Открыть чат: есть ответ консультанта' : 'Открыть чат консультанта');
            }
        }

        function openChat() {
            hideInvitation(true);
            options.hidden = true;
            panel.hidden = false;
            launcher.setAttribute('aria-expanded', 'true');
            launcher.setAttribute('aria-label', 'Свернуть чат консультанта');
            if (!draft.disabled) draft.focus();
            schedulePoll(0);
            log.scrollTop = log.scrollHeight;
        }

        function closeChat() {
            options.hidden = true;
            panel.hidden = true;
            launcher.setAttribute('aria-expanded', 'false');
            setReplyWaiting(replyWaiting);
            schedulePoll(15000);
            launcher.focus();
        }

        function askForContact(focus = false) {
            if (state.started || (state.name && state.phone)) return;
            const telephone = Boolean(state.name);
            contactForm.hidden = false;
            contactLabel.textContent = telephone ? 'На какой номер можно вам позвонить?' : 'Как вас зовут?';
            contactInput.type = telephone ? 'tel' : 'text';
            contactInput.inputMode = telephone ? 'tel' : 'text';
            contactInput.placeholder = telephone ? '+7 (___) ___-__-__' : 'Ваше имя';
            contactInput.maxLength = telephone ? 30 : 80;
            contactNext.textContent = telephone ? 'Готово' : 'Далее';
            if (focus) contactInput.focus();
        }

        function handleContact(event) {
            event.preventDefault();
            const value = contactInput.value.trim();
            contactError.hidden = true;
            contactInput.removeAttribute('aria-invalid');

            if (!state.name && value) {
                state.name = value;
                remember();
                contactInput.value = '';
                askForContact(true);
                return;
            }
            const phone = state.name ? normalizePhone(value) : '';
            if (phone) {
                state.phone = phone;
                remember();
                contactInput.value = '';
                contactForm.hidden = true;
                draft.focus();
                return;
            }

            contactError.textContent = state.name ? 'Введите номер телефона, например +7 900 000-00-00.' : 'Введите ваше имя.';
            contactError.hidden = false;
            contactInput.setAttribute('aria-invalid', 'true');
            contactInput.focus();
        }

        function syncComposer() {
            draft.disabled = Boolean(state.pending);
            submit.disabled = sending;
            submit.textContent = sending ? 'Отправляем…' : state.pending ? 'Повторить' : 'Отправить';
            if (state.pending) draft.value = state.pending.body;
        }

        function appendMessage(message) {
            const bubble = document.createElement('div');
            bubble.className = 'rovik-chat-bubble' + (message.from === 'visitor' ? ' rovik-chat-bubble-out' : '');
            if (message.body) {
                const text = document.createElement('p');
                text.textContent = message.body;
                bubble.append(text);
            }
            for (const file of message.attachments || []) {
                const download = document.createElement('button');
                download.type = 'button';
                download.className = 'rovik-chat-file';
                download.textContent = file.name;
                download.addEventListener('click', async () => {
                    download.disabled = true;
                    try {
                        const content = await request('attachment', {attachment_id: file.id}, true);
                        const url = URL.createObjectURL(content);
                        const link = document.createElement('a');
                        link.href = url;
                        link.download = file.name;
                        link.click();
                        window.setTimeout(() => URL.revokeObjectURL(url), 30000);
                    } catch {
                        status.textContent = 'Не удалось скачать файл. Попробуйте ещё раз.';
                    } finally {
                        download.disabled = false;
                    }
                });
                bubble.append(download);
            }
            log.append(bubble);
            log.scrollTop = log.scrollHeight;
        }

        function addMessage(message) {
            state.messages.push(message);
            if (state.messages.length > 100) {
                state.messages.shift();
                log.children[1].remove();
            }
            appendMessage(message);
        }

        async function send(event) {
            event.preventDefault();
            if (sending) return;
            if (!state.pending) {
                const body = draft.value.trim();
                if (!body) return;
                if (!state.started && (!state.name || !state.phone)) {
                    askForContact(true);
                    return;
                }
                state.pending = {message_id: randomKey(), body, page_path: currentPagePath()};
                remember();
            }

            const pending = state.pending;
            sending = true;
            status.textContent = '';
            syncComposer();
            try {
                await request('send', {...pending, name: state.name, phone: state.phone});
                addMessage({from: 'visitor', body: pending.body});
                state.started = true;
                state.pending = null;
                draft.value = '';
                remember();
                rememberActiveChat();
                schedulePoll(0);
            } catch (error) {
                if (error.message === '403') {
                    status.textContent = 'Чат больше недоступен. Обновите страницу, чтобы начать новый разговор.';
                } else if (error.message === '409') {
                    state.pending = null;
                    state.name = '';
                    state.phone = '';
                    remember();
                    status.textContent = 'Контакт или сообщение изменились. Проверьте текст перед отправкой.';
                } else if (error.message === '400') {
                    state.pending = null;
                    remember();
                    status.textContent = 'Проверьте имя, телефон и текст сообщения.';
                } else {
                    status.textContent = 'Не удалось подтвердить отправку. Нажмите «Повторить».';
                }
            } finally {
                sending = false;
                syncComposer();
                if (!draft.disabled && !panel.hidden) draft.focus();
            }
        }

        function schedulePoll(delay) {
            window.clearTimeout(pollTimer);
            if (state.started && !document.hidden && !polling && (!panel.hidden || !replyWaiting)) {
                pollTimer = window.setTimeout(poll, delay);
            }
        }

        async function poll() {
            if (polling || document.hidden) return;
            polling = true;
            let delay = panel.hidden ? 30000 : 12000;
            try {
                const {messages} = await request('poll');
                if (!Array.isArray(messages)) return;
                if (panel.hidden || document.hidden) {
                    setReplyWaiting(messages.length > 0);
                    return;
                }
                setReplyWaiting(false);
                if (messages.length === 0) return;

                const seen = new Set(state.recentReplyIds);
                for (const reply of messages) {
                    if (!seen.has(reply.id)) {
                        addMessage({from: 'manager', body: reply.body, attachments: reply.attachments});
                        seen.add(reply.id);
                    }
                }
                state.recentReplyIds = Array.from(seen).slice(-256);
                remember();
                await request('ack', {message_ids: messages.map(reply => reply.id)});
                delay = 6000;
            } catch {
                delay = 20000;
            } finally {
                polling = false;
                schedulePoll(delay);
            }
        }

        launcher.addEventListener('click', () => {
            if (!panel.hidden || !options.hidden) closeChat();
            else if (state.started || state.pending) openChat();
            else openOptions();
        });
        root.querySelector('[data-chat-open]').addEventListener('click', openOptions);
        root.querySelector('[data-chat-options-close]').addEventListener('click', closeChat);
        siteOption.addEventListener('click', openChat);
        root.querySelector('[data-chat-dismiss]').addEventListener('click', () => {
            hideInvitation(true);
            launcher.focus();
        });
        root.querySelector('[data-chat-collapse]').addEventListener('click', closeChat);
        for (const section of [options, panel]) {
            section.addEventListener('keydown', event => {
                if (event.key === 'Escape') closeChat();
            });
        }
        draft.addEventListener('input', () => {
            if (draft.value.trim()) askForContact();
        });
        contactForm.addEventListener('submit', handleContact);
        sendForm.addEventListener('submit', send);
        document.addEventListener('visibilitychange', () => schedulePoll(0));

        state.messages.forEach(appendMessage);
        syncComposer();
        remember();
        rememberActiveChat();
        root.hidden = false;
        schedulePoll(0);

        if (!state.invited) {
            window.setTimeout(() => {
                if (!state.invited && panel.hidden) {
                    invitation.hidden = false;
                    state.invited = true;
                    remember();
                }
            }, Math.max(0, state.arrivedAt + waitingTime - Date.now()));
        }
    }
    const launch = () => mount().catch(() => {});
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', launch, {once: true});
    else launch();
})();
