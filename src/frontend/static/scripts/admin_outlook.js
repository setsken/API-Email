// Outlook drawer (owner only): connecting Outlook mailboxes, one or a whole list.
// The site fetches the mail of a connected mailbox itself and files it under the
// mailbox's twin, the address its forwarding rule used to send to
const Outlook = (() => {
    const button = document.getElementById('outlook-connect');
    const countNode = document.getElementById('outlook-count');
    const failingNode = document.getElementById('outlook-failing');
    const withdrawnNode = document.getElementById('outlook-withdrawn');

    // The list being connected lives in this tab only (sessionStorage), passwords
    // included: they are never sent to the site, only copied before each sign-in.
    // {items: [{mailbox, target, password}], done, skipped: [{..., error}], error}
    const QUEUE_KEY = 'maildrop.outlookQueue';
    const EMAIL_RE = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g;
    const HAS_EMAIL = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/;
    // checkbox columns of a table come out as these
    const CHECKBOX = /^(true|false|да|нет|✓|✔|✗)$/i;
    const SHOWN_PROBLEMS = 8;

    let body = null;
    let listText = '';

    function init() {
        button.hidden = !Panel.outlook;
        if (!Panel.outlook) return;
        button.addEventListener('click', open);
        handleReturn();
    }

    // The numbers on the button, for the addresses on screen: mailboxes connected
    // (blue), failing (yellow) and to be connected again (red)
    function renderButton(entries) {
        if (!Panel.outlook) return;

        const linked = entries.filter(entry => entry.outlook);
        const failing = linked.filter(entry => entry.outlook.status === 'error').length;
        const withdrawn = linked.filter(entry => entry.outlook.status === 'reconnect').length;
        [[countNode, linked.length], [failingNode, failing], [withdrawnNode, withdrawn]].forEach(([node, value]) => {
            node.textContent = String(value);
            node.hidden = value === 0;
        });

        button.title = linked.length
            ? `Подключено ящиков Outlook: ${linked.length}` + (failing ? `, со сбоем: ${failing}` : '')
                + (withdrawn ? `, нужно переподключить: ${withdrawn}` : '') + '. Нажмите, чтобы подключить ещё'
            : 'Подключить ящики Outlook: сайт будет сам забирать из них новые письма';
    }

    function loadQueue() {
        try {
            return JSON.parse(sessionStorage.getItem(QUEUE_KEY)) || null;
        } catch {
            return null;
        }
    }

    function saveQueue(queue) {
        try {
            if (queue) {
                sessionStorage.setItem(QUEUE_KEY, JSON.stringify(queue));
            } else {
                sessionStorage.removeItem(QUEUE_KEY);
            }
        } catch {
            UI.toast('Браузер не даёт сохранить список в этой вкладке', 'error');
        }
    }

    // The sign-in came back with ?outlook=mailbox (&outlook_target=twin), or with
    // ?outlook_error=text&outlook_mailbox=mailbox. A list in progress moves on
    function handleReturn() {
        const params = new URLSearchParams(location.search);
        const connected = params.get('outlook');
        const error = params.get('outlook_error');
        const queue = loadQueue();

        if (connected || error) {
            history.replaceState(null, '', location.pathname + location.hash);
        }

        if (queue) {
            const current = queue.items[0];
            if (connected && current && current.mailbox === connected) {
                queue.items.shift();
                queue.done += 1;
                queue.error = null;
                UI.toast(`Подключён ${connected}`, 'ok');
            } else if (error && current && current.mailbox === params.get('outlook_mailbox')) {
                queue.error = error;
            }
            saveQueue(queue);
            open();
            return;
        }

        if (connected) {
            const target = params.get('outlook_target');
            UI.toast(target
                ? `Ящик ${connected} подключён: его письма будут приходить на ${target}`
                : `Ящик ${connected} подключён. Новые письма из него появятся здесь в течение 20 секунд`, 'ok');
        } else if (error) {
            UI.dialog({ title: 'Outlook не подключён', text: error, confirmText: 'Понятно', hideCancel: true });
        }
    }

    function open() {
        body = Drawer.open('Outlook', button, () => {
            body = null;
        });
        render();
    }

    function render() {
        if (!body) return;

        const nodes = [UI.el('p', 'drawer-intro', 'Сайт сам забирает новые письма из подключённых ящиков Outlook каждые 20 секунд и кладёт их под адрес-двойник, как раньше при пересылке. В каждый ящик нужно войти один раз.')];

        if (!Panel.outlook.configured) {
            nodes.push(UI.el('p', 'drawer-intro warn', 'Подключение не настроено: задайте на сервере OUTLOOK_CLIENT_ID и OUTLOOK_CLIENT_SECRET (README, раздел «Outlook mailboxes»).'));
            body.replaceChildren(...nodes);
            return;
        }

        const queue = loadQueue();
        if (queue) {
            nodes.push(queueCard(queue));
        } else {
            nodes.push(listForm(), singleCard());
        }
        body.replaceChildren(...nodes);
    }

    // ---------- a list of mailboxes ----------

    // The password in a line. A row copied from a table (cells split by tabs) may hold
    // other columns too, another site's password for one: the password is its last
    // cell that is neither an address, nor empty, nor a checkbox. Otherwise it's
    // what is left around the addresses: "box@outlook.com:password"
    function passwordOf(line, emails) {
        if (line.includes('\t')) {
            const cells = line.split('\t').map(cell => cell.trim()).filter(cell => cell && !HAS_EMAIL.test(cell) && !CHECKBOX.test(cell));
            return cells.length ? cells[cells.length - 1] : '';
        }

        let rest = line;
        emails.forEach(email => {
            rest = rest.replace(email, ' ');
        });
        return rest.replace(/^[\s:;,|]+|[\s:;,|]+$/g, '');
    }

    // Each line: the Outlook mailbox, its password and maybe its twin, in any order
    // and with any separators. Lines without a twin find it in the panel
    function parse(text) {
        const domains = new Set(Panel.domains);
        const ownDomain = email => domains.has(email.split('@')[1]);
        // twinsOnly: lines that hold only our own addresses, with no Outlook mailbox
        const result = { ready: [], done: [], problems: [], twinsOnly: 0, empty: true };
        const seen = new Set();

        text.split(/\r?\n/).forEach(line => {
            if (line.trim()) result.empty = false;
            const found = line.match(EMAIL_RE) || [];
            const mailbox = found.map(e => e.toLowerCase()).find(e => !ownDomain(e));
            if (!mailbox && found.length) result.twinsOnly += 1;
            if (!mailbox || seen.has(mailbox)) return;
            seen.add(mailbox);

            const given = found.map(e => e.toLowerCase()).find(ownDomain);
            const password = passwordOf(line, found);

            const target = given || findTwin(mailbox);
            const entry = target && Panel.addressIndex.get(target);
            if (!entry) {
                result.problems.push({ mailbox, reason: given ? `${given} нет в списке адресов` : 'двойник не найден, допишите его в строку' });
            } else if (entry.outlook && entry.outlook.mailbox !== mailbox) {
                result.problems.push({ mailbox, reason: `к ${target} уже подключён ${entry.outlook.mailbox}` });
            } else if (entry.outlook && entry.outlook.status === 'ok') {
                result.done.push({ mailbox, target });
            } else {
                result.ready.push({ mailbox, target, password });
            }
        });
        return result;
    }

    // The twin of a mailbox: the address whose note names the mailbox, or the one
    // with the same name before @ (in the open folder, if there are several)
    function findTwin(mailbox) {
        const domains = new Set(Panel.domains);
        const candidates = Panel.addresses.filter(entry => domains.has(entry.address.split('@')[1]));

        const byNote = candidates.filter(entry => (entry.note || '').toLowerCase().includes(mailbox));
        if (byNote.length === 1) return byNote[0].address;

        const name = mailbox.split('@')[0];
        let byName = candidates.filter(entry => entry.address.split('@')[0] === name);
        if (byName.length > 1 && Panel.activeFolder) byName = byName.filter(entry => entry.folder === Panel.activeFolder);
        return byName.length === 1 ? byName[0].address : null;
    }

    function listForm() {
        const form = UI.el('div', 'card-form');
        form.append(UI.el('div', 'section-title', 'Список ящиков'));
        form.append(UI.el('div', 'field-label', 'По строке на ящик: адрес Outlook и пароль от него, например box@outlook.com:пароль. Можно вставить строки прямо из таблицы: паролем станет последний заполненный столбец, так что пароль Outlook должен быть правее остальных. Двойника панель найдёт по имени до @.'));

        const area = UI.el('textarea', 'form-control mono outlook-list');
        area.rows = 7;
        area.spellcheck = false;
        area.placeholder = 'name1@outlook.com:пароль\nname2@hotmail.com:пароль name2@driftcore.one';
        area.setAttribute('aria-label', 'Список ящиков Outlook');
        area.value = listText;
        form.append(area);

        const summary = UI.el('div', 'outlook-summary');
        form.append(summary);

        const showSummary = () => {
            listText = area.value;
            const result = parse(listText);
            const nodes = [];

            if (result.ready.length || result.done.length || result.problems.length) {
                nodes.push(UI.el('div', 'outlook-count ok', `Готово к подключению: ${result.ready.length}`));
                if (result.ready.length) nodes.push(passwordHint(result.ready[0]));
                if (result.done.length) nodes.push(UI.el('div', 'outlook-count', `Уже подключены: ${result.done.length}`));
                if (result.problems.length) {
                    nodes.push(UI.el('div', 'outlook-count warn', `Не получится подключить: ${result.problems.length}`));
                    nodes.push(problemList(result.problems));
                }
            } else if (result.twinsOnly) {
                nodes.push(UI.el('div', 'outlook-count warn', `В строках только наши адреса (${result.twinsOnly}), а ящиков Outlook нет`));
                nodes.push(UI.el('div', 'drawer-meta', 'Нужны сами ящики Outlook с паролями, например name@outlook.com:пароль, или строки из таблицы, где есть адрес Outlook и пароль. Двойника панель подберёт сама по имени до @.'));
            } else if (!result.empty) {
                nodes.push(UI.el('div', 'outlook-count warn', 'В тексте не найдено ни одного адреса'));
            }

            const start = UI.textButton(`Начать подключение (${result.ready.length})`, 'btn-primary', () => begin(result.ready));
            start.disabled = result.ready.length === 0;
            nodes.push(start);
            nodes.push(UI.el('div', 'drawer-meta', 'Пароли не отправляются на сайт: они остаются только в этой вкладке, пока идёт подключение, и нужны, чтобы скопировать пароль перед входом.'));
            summary.replaceChildren(...nodes);
        };
        area.addEventListener('input', showSummary);
        showSummary();
        return form;
    }

    // Shows which password the first line gives, without showing it, so that a
    // wrong column (another site's password) is noticed before signing in
    function passwordHint(item) {
        const text = item.password
            ? `Проверьте пароль первой строки: ${item.mailbox} → ${item.target}, пароль из ${item.password.length} символов, начинается на «${item.password.slice(0, 2)}».`
            : `В первой строке пароля нет (${item.mailbox}): его нужно будет ввести на странице Microsoft вручную.`;
        return UI.el('div', 'drawer-meta outlook-check', text);
    }

    function problemList(problems) {
        const list = UI.el('ul', 'outlook-problems');
        problems.slice(0, SHOWN_PROBLEMS).forEach(problem => {
            const row = UI.el('li');
            row.append(UI.el('span', 'mono', problem.mailbox), document.createTextNode(` — ${problem.reason || problem.error}`));
            list.append(row);
        });
        if (problems.length > SHOWN_PROBLEMS) list.append(UI.el('li', 'drawer-meta', `и ещё ${problems.length - SHOWN_PROBLEMS}`));
        return list;
    }

    function begin(items) {
        listText = '';
        saveQueue({ items, done: 0, skipped: [], error: null });
        // the click counts as the gesture the clipboard needs
        signIn(items[0]);
    }

    function queueCard(queue) {
        const card = UI.el('div', 'card');
        const total = queue.done + queue.items.length + queue.skipped.length;
        const current = queue.items[0];

        card.append(UI.el('div', 'card-title', current ? 'Подключение списка' : 'Список подключён'));
        card.append(UI.el('div', 'field-label', `Подключено ${queue.done} из ${total}` + (queue.skipped.length ? `, пропущено ${queue.skipped.length}` : '')));

        const bar = UI.el('div', 'outlook-progress');
        const fill = UI.el('div', 'outlook-progress-fill');
        fill.style.width = `${total ? Math.round(queue.done / total * 100) : 0}%`;
        bar.append(fill);
        card.append(bar);

        if (current) {
            const pair = UI.el('div', 'outlook-pair');
            pair.append(UI.el('span', 'mono', current.mailbox), UI.el('span', 'outlook-arrow', '→'), UI.el('span', 'mono muted', current.target));
            card.append(UI.el('div', 'field-label', 'Следующий ящик'), pair);

            if (queue.error) card.append(UI.el('div', 'drawer-intro warn', queue.error));
            card.append(UI.el('div', 'drawer-meta', current.password
                ? 'Пароль скопируется при нажатии. На странице Microsoft вставьте его (Ctrl+V), войдите и нажмите «Принять». Потом вы вернётесь сюда, к следующему ящику.'
                : 'Пароля в строке нет: введите его на странице Microsoft, затем нажмите «Принять».'));
            card.append(UI.el('div', 'drawer-meta', `Если Microsoft предложит прислать код, нажмите «Используйте свой пароль». Или впишите ${current.target} и отправьте код: он придёт сюда, на этот адрес, и в Telegram.`));

            const actions = UI.el('div', 'card-actions');
            actions.append(
                UI.textButton(queue.error ? 'Войти ещё раз' : 'Войти в ящик', 'btn-primary', () => signIn(current)),
                UI.textButton('Пропустить', 'btn-secondary', () => skip(queue)),
            );
            card.append(actions);
        }

        if (queue.skipped.length) {
            card.append(UI.el('div', 'section-title', 'Пропущены'), problemList(queue.skipped));
        }

        const footer = UI.el('div', 'card-actions');
        if (queue.skipped.length) {
            footer.append(UI.textButton('Вернуть пропущенные в очередь', 'btn-secondary btn-small', () => {
                queue.items.push(...queue.skipped.map(({ mailbox, target, password }) => ({ mailbox, target, password })));
                queue.skipped = [];
                saveQueue(queue);
                render();
            }));
        }
        footer.append(UI.textButton(current ? 'Остановить' : 'Закрыть список', 'btn-secondary btn-small', () => stop(queue)));
        card.append(footer);
        return card;
    }

    function skip(queue) {
        const current = queue.items.shift();
        queue.skipped.push({ ...current, error: queue.error || 'пропущен' });
        queue.error = null;
        saveQueue(queue);
        render();
    }

    async function stop(queue) {
        if (queue.items.length) {
            const confirmed = await UI.dialog({
                title: 'Остановить подключение?',
                text: `Осталось ${queue.items.length}. Уже подключённые ящики продолжат работать, а пароли из этой вкладки сотрутся.`,
                confirmText: 'Остановить',
                danger: true,
            });
            if (!confirmed) return;
        }
        saveQueue(null);
        render();
    }

    async function signIn(item) {
        if (item.password && navigator.clipboard) {
            try {
                await navigator.clipboard.writeText(item.password);
            } catch {
                // the password is typed in by hand then
            }
        }
        connect({ mailbox: item.mailbox, target: item.target, folder: Panel.addressIndex.get(item.target)?.folder });
    }

    // ---------- one mailbox ----------

    function singleCard() {
        const card = UI.el('div', 'card');
        card.append(UI.el('div', 'card-title', 'Один ящик без двойника'));
        card.append(UI.el('div', 'drawer-meta', 'Ящик появится в списке под своим адресом Outlook, в открытой папке.'));
        const actions = UI.el('div', 'card-actions');
        actions.append(UI.textButton('Подключить ящик', 'btn-secondary', () => connect({ folder: Panel.activeFolder })));
        card.append(actions);
        return card;
    }

    // Goes to the Microsoft sign-in, which comes back to the panel. With a mailbox,
    // Microsoft signs in that mailbox and the site accepts no other; with a target,
    // the mailbox delivers to that twin
    function connect({ mailbox, target, folder } = {}) {
        if (!Panel.outlook.configured) {
            open();
            return;
        }
        const params = new URLSearchParams();
        if (mailbox) params.set('address', mailbox);
        if (target && target !== mailbox) params.set('target', target);
        if (folder) params.set('folder', folder);
        location.href = `/admin/outlook/connect?${params}`;
    }

    return { init, connect, renderButton };
})();
