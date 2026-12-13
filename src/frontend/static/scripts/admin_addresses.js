// Left column: the add form, search and the list of addresses of the open folder
const Addresses = (() => {
    const form = document.getElementById('add-form');
    const addressInput = document.getElementById('add-address');
    const noteInput = document.getElementById('add-note');
    const folderSelect = document.getElementById('add-folder');
    const searchInput = document.getElementById('address-search');
    const list = document.getElementById('address-list');
    const placeholder = document.getElementById('address-placeholder');
    const total = document.getElementById('address-total');
    const tabCount = document.getElementById('tab-address-count');

    const column = document.querySelector('.col-addresses');
    const fileButton = document.getElementById('add-file');
    const fileInput = document.getElementById('add-file-input');

    const EMAIL_RE = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g;
    // a list of addresses is small; this keeps a wrong file from being read whole
    const MAX_FILE_SIZE = 5 * 1024 * 1024;

    let search = '';
    let renderedFolder; // the folder whose loaded list is on screen

    function init() {
        addressInput.placeholder = `name@${Panel.domains[0] || 'domain'}`;

        form.addEventListener('submit', onAdd);
        initFiles();
        // note and folder stay open while something is typed in
        addressInput.addEventListener('input', () => {
            form.classList.toggle('filled', addressInput.value !== '');
        });
        searchInput.addEventListener('input', () => {
            search = searchInput.value.trim().toLowerCase();
            render({ animate: false });
        });
    }

    function render({ animate = true } = {}) {
        syncFolderSelect();

        const inFolder = Panel.visibleAddresses();
        const shown = search
            ? inFolder.filter(entry => entry.address.includes(search) || (entry.note || '').toLowerCase().includes(search))
            : inFolder;

        // only single changes animate, not the first batch or another folder's whole list
        const animateRows = animate && renderedFolder === Panel.activeFolder;
        UI.reconcile(list, shown, entry => entry.address, entry => buildRow(entry, animateRows), updateRow, { animate: animateRows });
        if (Panel.emails !== null) renderedFolder = Panel.activeFolder;

        total.textContent = String(inFolder.length);
        tabCount.textContent = String(inFolder.length);
        Outlook.renderButton(inFolder);

        placeholder.hidden = shown.length > 0;
        if (Panel.folders.length === 0 && !Panel.me.is_owner) {
            placeholder.textContent = 'Вам пока не выдали папки. Попросите об этом владельца.';
        } else if (search) {
            placeholder.textContent = 'Ничего не найдено.';
        } else if (Panel.activeFolder) {
            placeholder.textContent = 'В папке пока нет адресов. Добавьте адрес выше: новый или уже существующий, он переедет сюда.';
        } else {
            placeholder.textContent = 'Список пуст. Добавьте адрес, и письма на него будут появляться справа.';
        }
    }

    // ---------- addresses from a file ----------

    // A text file dropped on the column, or picked with the button next to "+",
    // adds every address in it to the folder new addresses go to
    function initFiles() {
        fileButton.addEventListener('click', () => fileInput.click());
        fileInput.addEventListener('change', () => {
            addFromFiles([...fileInput.files]);
            fileInput.value = '';
        });

        const overlay = UI.el('div', 'drop-overlay');
        column.append(overlay);

        const carriesFiles = event => [...(event.dataTransfer?.types || [])].includes('Files');
        // dragenter and dragleave also fire for every child the file passes over
        let depth = 0;

        column.addEventListener('dragenter', event => {
            if (!carriesFiles(event)) return;
            event.preventDefault();
            depth += 1;
            const folder = targetFolder();
            overlay.textContent = `Отпустите файл: адреса из него добавятся ${folder ? `в папку «${Panel.folderName(folder)}»` : 'в список без папки'}`;
            column.classList.add('dropping');
        });
        column.addEventListener('dragover', event => {
            if (!carriesFiles(event)) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = 'copy';
        });
        column.addEventListener('dragleave', () => {
            depth = Math.max(0, depth - 1);
            if (depth === 0) column.classList.remove('dropping');
        });
        column.addEventListener('drop', event => {
            if (!carriesFiles(event)) return;
            event.preventDefault();
            depth = 0;
            column.classList.remove('dropping');
            addFromFiles([...event.dataTransfer.files]);
        });

        // a file dropped elsewhere on the page shouldn't open in the browser instead
        window.addEventListener('dragover', event => {
            if (carriesFiles(event)) event.preventDefault();
        });
        window.addEventListener('drop', event => {
            if (carriesFiles(event)) event.preventDefault();
        });
    }

    // where new addresses go: the open folder, or the one chosen in the form
    function targetFolder() {
        return Panel.activeFolder || folderSelect.value || null;
    }

    async function addFromFiles(files) {
        if (files.length === 0) return;
        if (files.some(file => file.size > MAX_FILE_SIZE)) {
            UI.toast('Файл слишком большой для списка адресов', 'error');
            return;
        }

        let texts;
        try {
            texts = await Promise.all(files.map(file => file.text()));
        } catch {
            UI.toast('Не удалось прочитать файл', 'error');
            return;
        }

        const addresses = [...new Set(texts.join('\n').match(EMAIL_RE)?.map(address => address.toLowerCase()) || [])];
        const name = files.length === 1 ? files[0].name : `${files.length} файла`;
        if (addresses.length === 0) {
            UI.toast(`${name}: адресов не найдено`, 'error');
            return;
        }

        const folder = targetFolder();
        try {
            const result = await Panel.api('POST', '/admin/api/addresses/bulk', { addresses, folder });
            UI.toast(`${name}: ${describeResult(result)}`, result.added || result.moved ? 'ok' : '');
            await Panel.refresh();
        } catch (e) {
            UI.toast(e.message, 'error');
        }
    }

    // "добавлено 150, уже были 56, пропущено 2 (не наши домены)"
    function describeResult({ added, moved, present, skipped }) {
        const reasons = { domain: 'не наши домены', invalid: 'с ошибкой', elsewhere: 'в чужих папках' };
        const skippedTotal = Object.values(skipped).reduce((sum, count) => sum + count, 0);

        const parts = [`добавлено ${added}`];
        if (moved) parts.push(`перенесено из других папок ${moved}`);
        if (present) parts.push(`уже были ${present}`);
        if (skippedTotal) {
            const why = Object.entries(skipped).map(([reason, count]) => `${reasons[reason] || reason}: ${count}`).join(', ');
            parts.push(`пропущено ${skippedTotal} (${why})`);
        }
        return parts.join(', ');
    }

    // inside a folder new addresses go there; in "all addresses" the folder is chosen here
    function syncFolderSelect() {
        const options = Panel.me.is_owner ? [{ id: '', name: 'Без папки' }, ...Panel.folders] : Panel.folders;
        const signature = JSON.stringify(options);

        if (folderSelect.dataset.signature !== signature) {
            const selected = folderSelect.value;
            folderSelect.dataset.signature = signature;
            folderSelect.replaceChildren(...options.map(folder => new Option(folder.name, folder.id)));
            if (options.some(folder => folder.id === selected)) folderSelect.value = selected;
        }

        folderSelect.hidden = !!Panel.activeFolder || options.length <= 1;
        if (Panel.activeFolder) folderSelect.value = Panel.activeFolder;
    }

    function buildRow(entry, animate) {
        const row = UI.el('li', `addr${animate ? ' enter' : ''}`);

        const main = UI.el('button', 'addr-main');
        main.type = 'button';
        main.title = 'Показать письма только на этот адрес';
        main.append(UI.el('span', 'addr-address', entry.address));
        main.addEventListener('click', () => {
            const current = row.dataset.key;
            Panel.setAddressFilter(Panel.activeAddress === current ? null : current);
            if (Panel.activeAddress) Panel.setTab('feed');
        });

        const count = UI.el('span', 'addr-count');
        count.title = 'Писем на адрес';

        const copyBtn = UI.iconButton('copy', 'Скопировать адрес', () => UI.copy(row.dataset.key, copyBtn));
        const moreBtn = UI.iconButton('more', 'Действия', () => openMenu(row.dataset.key, moreBtn, row));
        const actions = UI.el('div', 'addr-actions');
        actions.append(copyBtn, moreBtn);

        row.append(main, count, actions);
        menuOnRightClick(row, () => row.dataset.key);
        updateRow(row, entry);
        return row;
    }

    function updateRow(row, entry) {
        row.classList.toggle('active', entry.address === Panel.activeAddress);
        // addresses fed by an Outlook mailbox stand out in blue
        row.classList.toggle('has-outlook', !!entry.outlook);

        // the line under the address: an Outlook badge and the note, either can be missing
        const main = row.querySelector('.addr-main');
        let meta = main.querySelector('.addr-meta');
        if (!entry.note && !entry.outlook) {
            if (meta) meta.remove();
        } else {
            if (!meta) {
                meta = UI.el('span', 'addr-meta');
                main.append(meta);
            }
            meta.replaceChildren(...[entry.outlook && outlookBadge(entry.outlook, entry.address), entry.note && UI.el('span', 'addr-note', entry.note)].filter(Boolean));
        }

        const count = row.querySelector('.addr-count');
        count.textContent = String(entry.count);
        count.classList.toggle('zero', entry.count === 0);
    }

    // "Outlook" in the colour of the mailbox's state; its tooltip, and a click on it,
    // tell the details
    function outlookBadge(link, address) {
        const labels = { ok: 'Outlook', error: 'Outlook · сбой', reconnect: 'Outlook · переподключите' };
        const titles = { ok: 'Ящик Outlook работает', error: 'Сбой ящика Outlook', reconnect: 'Ящик Outlook нужно переподключить' };
        const badge = UI.el('span', `addr-badge ${link.status}`);
        badge.append(UI.icon('mail'), document.createTextNode(labels[link.status] || 'Outlook'));

        const lines = outlookDetails(link, address);
        badge.title = lines.join('\n');
        badge.addEventListener('click', event => {
            // not the row's own click, which shows the address's emails
            event.stopPropagation();
            UI.dialog({ title: titles[link.status] || 'Ящик Outlook', text: lines.join(' '), confirmText: 'Понятно', hideCancel: true });
        });
        return badge;
    }

    function outlookDetails(link, address) {
        const lines = [link.mailbox === address
            ? 'Подключённый ящик Outlook: сайт сам забирает из него новые письма.'
            : `Ящик Outlook ${link.mailbox}: сайт сам забирает из него новые письма и кладёт сюда.`];
        if (link.status === 'error') {
            lines.push(`Сбой: ${link.error}.`);
            if (link.failing_since) lines.push(`Не удаётся проверить с ${UI.formatTime(link.failing_since)}.`);
            lines.push('Письма за это время не потеряются: сайт заберёт их, как только Microsoft ответит.');
        } else if (link.error) {
            // reconnect, or a short failure that passes by itself
            lines.push(link.status === 'ok' ? `Последняя проверка не удалась: ${link.error}.` : `${link.error}.`);
        }
        if (link.last_check) lines.push(`Последняя удачная проверка: ${UI.formatTime(Math.floor(link.last_check))}.`);
        return lines;
    }

    // stops fetching a twin's Outlook mailbox; the address stays
    async function unlinkOutlook(entry) {
        const confirmed = await UI.dialog({
            title: 'Отвязать ящик Outlook?',
            text: `Письма из ${entry.outlook.mailbox} перестанут приходить на ${entry.address}. Сам адрес останется в списке, а ящик можно подключить снова.`,
            confirmText: 'Отвязать',
            danger: true,
        });
        if (!confirmed) return;

        try {
            await Panel.api('DELETE', `/admin/api/outlook/${encodeURIComponent(entry.address)}`);
            await Panel.refresh();
        } catch (e) {
            UI.toast(e.message, 'error');
        }
    }

    // A right click on this element opens the address menu at the pointer
    function menuOnRightClick(node, getAddress) {
        node.addEventListener('contextmenu', event => {
            event.preventDefault();
            openMenu(getAddress(), { x: event.clientX, y: event.clientY }, node);
        });
    }

    // the menu of an address, at a button or a point; node stays marked while it's open
    function openMenu(address, anchor, node) {
        const entry = Panel.addressIndex.get(address);
        if (!entry) return;

        const items = [
            { title: entry.address },
            { label: 'Скопировать адрес', icon: 'copy', onClick: () => UI.copy(entry.address) },
            { label: entry.note ? 'Изменить заметку' : 'Добавить заметку', icon: 'edit', onClick: () => editNote(entry) },
        ];

        const ownMailbox = entry.outlook && entry.outlook.mailbox === entry.address;
        if (entry.outlook && Panel.outlook) {
            if (entry.outlook.error) items.push({ caption: entry.outlook.error });
            items.push({
                label: 'Переподключить Outlook',
                icon: 'refresh',
                onClick: () => Outlook.connect({ mailbox: entry.outlook.mailbox, target: entry.address, folder: entry.folder }),
            });
            if (!ownMailbox) items.push({ label: 'Отвязать Outlook', icon: 'x', onClick: () => unlinkOutlook(entry) });
        }

        const targets = Panel.me.is_owner ? [...Panel.folders, { id: null, name: 'Без папки' }] : Panel.folders;
        if (targets.length > 1) {
            items.push({ separator: true }, { caption: 'Переместить в папку' });
            targets.forEach(folder => {
                items.push({
                    label: folder.name,
                    icon: folder.id === (entry.folder || null) ? 'check' : 'folder',
                    disabled: folder.id === (entry.folder || null),
                    onClick: () => move(entry, folder.id),
                });
            });
        }

        // an address with a mailbox is the owner's to remove
        if (!entry.outlook || Panel.outlook) {
            items.push({ separator: true }, {
                label: ownMailbox ? 'Отключить ящик' : 'Убрать из списка',
                icon: 'trash',
                danger: true,
                onClick: () => remove(entry),
            });
        }
        UI.menu(anchor, items, () => node.classList.remove('menu-open'));
        node.classList.add('menu-open');
    }

    // add an address from the form; one that is already listed moves into the folder
    async function onAdd(event) {
        event.preventDefault();

        try {
            const result = await Panel.api('POST', '/admin/api/addresses', {
                address: addressInput.value,
                note: noteInput.value,
                folder: Panel.activeFolder || folderSelect.value || null,
            });
            addressInput.value = '';
            noteInput.value = '';
            form.classList.remove('filled');
            addressInput.focus();
            if (result.message) UI.toast(result.message, 'ok');
            await Panel.refresh();
        } catch (e) {
            UI.toast(e.message, 'error');
        }
    }

    async function editNote(entry) {
        const note = await UI.dialog({
            title: 'Заметка к адресу',
            text: entry.address,
            input: { value: entry.note || '', placeholder: 'Например, Fansly #5', maxLength: 100 },
            confirmText: 'Сохранить',
        });
        if (note === null || note.trim() === (entry.note || '')) return;

        try {
            await Panel.api('PATCH', `/admin/api/addresses/${encodeURIComponent(entry.address)}`, { note });
            await Panel.refresh();
        } catch (e) {
            UI.toast(e.message, 'error');
        }
    }

    async function move(entry, folder) {
        try {
            await Panel.api('PATCH', `/admin/api/addresses/${encodeURIComponent(entry.address)}`, { folder });
            await Panel.refresh();
        } catch (e) {
            UI.toast(e.message, 'error');
        }
    }

    async function remove(entry) {
        const ownMailbox = entry.outlook && entry.outlook.mailbox === entry.address;
        const confirmed = await UI.dialog(ownMailbox ? {
            title: 'Отключить ящик Outlook?',
            text: `${entry.address}. Сайт перестанет забирать из него письма и уберёт его из списка. Сам ящик и письма в нём не изменятся, подключить его можно снова.`,
            confirmText: 'Отключить',
            danger: true,
        } : {
            title: 'Убрать адрес из списка?',
            text: `${entry.address}. Коды с него перестанут приходить, а письма снова будут видны на публичной странице любому, кто знает адрес.`
                + (entry.outlook ? ` Ящик Outlook ${entry.outlook.mailbox} будет отвязан.` : ''),
            confirmText: 'Убрать',
            danger: true,
        });
        if (!confirmed) return;

        try {
            await Panel.api('DELETE', `/admin/api/addresses/${encodeURIComponent(entry.address)}`);
            await Panel.refresh();
        } catch (e) {
            UI.toast(e.message, 'error');
        }
    }

    return { init, render, menuOnRightClick };
})();
