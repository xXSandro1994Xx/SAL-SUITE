(() => {
    'use strict';
    const dialog = document.createElement('dialog');
    dialog.setAttribute('aria-label', 'Datei aus der Mediathek auswählen');
    dialog.style.cssText = 'width:min(600px,90vw);max-height:80vh;border:1px solid #cbd5e1;border-radius:12px;padding:24px;color:#17233a;box-shadow:0 18px 56px #0f172a55';
    dialog.innerHTML = '<h2>Mediathek</h2><p data-path></p><button type="button" data-back>← Zurück</button> <button type="button" data-close>Schließen</button><p data-status role="status"></p><div data-items style="display:grid;gap:8px;max-height:45vh;overflow:auto"></div>';
    document.body.appendChild(dialog);
    const list = dialog.querySelector('[data-items]');
    const status = dialog.querySelector('[data-status]');
    const back = dialog.querySelector('[data-back]');
    let target = null;
    let parentId = null;
    let requestId = 0;

    function accepts(name, type) {
        const rules = (target.accept || '').toLowerCase().split(',').map(x => x.trim()).filter(Boolean);
        if (!rules.length) return true;
        return rules.some(rule => rule.startsWith('.') ? name.toLowerCase().endsWith(rule)
            : rule.endsWith('/*') ? type.startsWith(rule.slice(0, -1)) : type === rule);
    }

    async function openFolder(id = null) {
        const current = ++requestId;
        status.textContent = 'Dateien werden geladen …';
        list.replaceChildren();
        try {
            const response = await fetch('/cloud/media-picker/items' + (id === null ? '' : '?folder_id=' + encodeURIComponent(id)), {credentials:'same-origin'});
            if (!response.ok) throw new Error('Der Ordner konnte nicht geladen werden.');
            const data = await response.json();
            if (current !== requestId) return;
            dialog.querySelector('[data-path]').textContent = data.folder;
            parentId = data.parent_id;
            back.hidden = data.at_root;
            status.textContent = data.items.length ? 'Ordner oder Datei auswählen:' : 'Dieser Ordner ist leer.';
            for (const item of data.items) {
                const button = document.createElement('button');
                button.type = 'button';
                button.textContent = (item.is_folder ? '📁 ' : '📄 ') + item.name;
                button.style.cssText = 'text-align:left;padding:10px;border:1px solid #cbd5e1;border-radius:7px;background:#f8fafc;color:#17233a;cursor:pointer';
                button.addEventListener('click', () => item.is_folder ? openFolder(item.id) : selectFile(item));
                list.appendChild(button);
            }
        } catch (error) { if (current === requestId) status.textContent = error.message; }
    }

    async function selectFile(item) {
        status.textContent = 'Datei wird übernommen …';
        try {
            if (target.dataset.cloudReference) {
                if (!/\.(jpe?g|png|webp)$/i.test(item.name)) throw new Error('Bitte ein JPG-, PNG- oder WebP-Bild auswählen.');
                let reference = target.parentNode.querySelector('input[data-cloud-reference-value]');
                if (!reference) {
                    reference = document.createElement('input');
                    reference.type = 'hidden';
                    reference.name = target.dataset.cloudReference;
                    reference.dataset.cloudReferenceValue = '1';
                    target.insertAdjacentElement('afterend', reference);
                }
                target.value = '';
                reference.value = String(item.id);
                let note = target.parentNode.querySelector('[data-cloud-reference-label]');
                if (!note) {
                    note = document.createElement('span');
                    note.dataset.cloudReferenceLabel = '1';
                    target.insertAdjacentElement('afterend', note);
                }
                note.textContent = 'Mediathek: ' + item.name;
                dialog.close();
                return;
            }
            const response = await fetch('/cloud/download/' + encodeURIComponent(item.id), {credentials:'same-origin'});
            if (!response.ok || response.redirected) throw new Error('Die Datei ist nicht mehr verfügbar.');
            const blob = await response.blob();
            if (!accepts(item.name, blob.type.toLowerCase())) throw new Error('Dieser Dateityp ist für dieses Feld nicht zugelassen.');
            const files = new DataTransfer();
            if (target.multiple) for (const file of target.files) files.items.add(file);
            files.items.add(new File([blob], item.name, {type: blob.type}));
            target.files = files.files;
            target.dispatchEvent(new Event('change', {bubbles:true}));
            dialog.close();
        } catch (error) { status.textContent = error.message || 'Die Datei konnte nicht übernommen werden.'; }
    }
    back.addEventListener('click', () => openFolder(parentId));
    dialog.querySelector('[data-close]').addEventListener('click', () => dialog.close());
    function addButtons(root) {
        const fields = [];
        if (root.matches && root.matches('input[type="file"]')) fields.push(root);
        if (root.querySelectorAll) fields.push(...root.querySelectorAll('input[type="file"]'));
        for (const field of fields) {
            if (field.dataset.cloudPicker || field.closest('#cloud-upload-dialog') || field.closest('dialog[id^="cloud-"]')) continue;
            field.dataset.cloudPicker = '1';
            field.addEventListener('change', () => {
                if (!field.files.length) return;
                const reference = field.parentNode.querySelector('input[data-cloud-reference-value]');
                const label = field.parentNode.querySelector('[data-cloud-reference-label]');
                if (reference) reference.remove();
                if (label) label.remove();
            });
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = field.dataset.cloudReference ? 'Aus Mediathek verknüpfen' : 'Aus Mediathek kopieren';
            button.style.cssText = 'margin:5px;padding:6px 10px;border:1px solid #94a3b8;border-radius:6px;background:#f8fafc;color:#17233a;cursor:pointer';
            button.addEventListener('click', () => { target = field; dialog.showModal(); openFolder(); });
            field.insertAdjacentElement('afterend', button);
        }
    }
    addButtons(document);
    new MutationObserver(changes => changes.forEach(change => change.addedNodes.forEach(node => {
        if (node.nodeType === Node.ELEMENT_NODE) addButtons(node);
    }))).observe(document.body, {childList:true, subtree:true});
})();
