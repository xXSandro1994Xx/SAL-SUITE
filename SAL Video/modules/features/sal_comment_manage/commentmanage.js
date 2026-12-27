(() => {
  if (window.__salCommentManageLoaded) return;
  window.__salCommentManageLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  async function saveEdit(commentId, newBody, articleEl) {
    const res = await fetch(`${prefix}/api/comment-manage/${encodeURIComponent(articleEl.dataset.cmVideo)}/${commentId}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ body: newBody }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      alert(data.detail || 'Kommentar konnte nicht gespeichert werden.');
      return false;
    }
    const p = articleEl.querySelector(':scope > .comment-body > p');
    if (p) {
      p.removeAttribute('data-sal-re-formatted');
      articleEl.dataset.cmBody = data.body ?? newBody;
      p.textContent = data.body ?? newBody;
    }
    return true;
  }

  async function deleteComment(commentId, articleEl) {
    if (!confirm('Diesen Kommentar wirklich löschen?')) return;
    const res = await fetch(`${prefix}/api/comment-manage/${encodeURIComponent(articleEl.dataset.cmVideo)}/${commentId}`, {
      method: 'DELETE',
      credentials: 'same-origin',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      alert(data.detail || 'Kommentar konnte nicht gelöscht werden.');
      return;
    }
    const removed = 1 + articleEl.querySelectorAll('article.watch-comment').length;
    articleEl.remove();
    const count = document.getElementById('comment-count');
    if (count) count.textContent = Math.max(0, Number(count.textContent) - removed);
    const empty = document.getElementById('no-comments');
    if (empty) empty.hidden = !!document.querySelector('#comment-list article.watch-comment');
  }

  function openInlineEditor(commentId, articleEl) {
    const bodyDiv = articleEl.querySelector(':scope > .comment-body');
    const p = bodyDiv ? bodyDiv.querySelector(':scope > p') : null;
    if (!bodyDiv || !p || bodyDiv.querySelector('[data-cm-edit-box]')) return;

    const oldText = articleEl.dataset.cmBody ?? p.textContent ?? '';
    p.hidden = true;

    const box = document.createElement('div');
    box.className = 'sal-cm-edit-box';
    box.setAttribute('data-cm-edit-box', '1');
    box.innerHTML = `
      <textarea maxlength="3000" required></textarea>
      <div class="sal-cm-edit-bar">
        <button type="button" class="sal-cm-btn" data-cm-save>💾 Speichern</button>
        <button type="button" class="sal-cm-btn" data-cm-cancel>Abbrechen</button>
      </div>
    `;
    const ta = box.querySelector('textarea');
    ta.value = oldText;

    const cleanup = () => {
      box.remove();
      p.hidden = false;
    };

    box.querySelector('[data-cm-cancel]').addEventListener('click', cleanup);
    box.querySelector('[data-cm-save]').addEventListener('click', async () => {
      const val = ta.value.trim();
      if (!val) return;
      const ok = await saveEdit(commentId, val, articleEl);
      if (ok) cleanup();
    });

    bodyDiv.insertBefore(box, p.nextSibling);
    ta.focus();
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('button[data-cm-action]');
    if (!button) return;
    const article = button.closest('article[data-cm-video]');
    if (!article) return;
    const id = Number(article.id.slice('comment-'.length));
    if (button.dataset.cmAction === 'edit') openInlineEditor(id, article);
    if (button.dataset.cmAction === 'delete') deleteComment(id, article);
  });
})();
