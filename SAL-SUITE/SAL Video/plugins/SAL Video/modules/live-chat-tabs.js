window.createLiveChatTabs = function(list, room, base, query = '') {
  const parent = list.parentElement;
  const tabs = document.createElement('nav');
  tabs.setAttribute('aria-label', 'Chat wechseln');
  tabs.className = 'sal-live-tabs';
  const frame = document.createElement('iframe');
  frame.title = 'Privater Live-Chat';
  frame.hidden = true;
  frame.style.cssText = 'width:100%;height: min(52vh,440px);border:0';
  list.before(tabs, frame);
  const css = document.createElement('style');
  css.textContent = '.sal-live-tabs{display:flex;gap:.3rem;overflow:auto;padding:.3rem 0}.sal-live-tabs button{white-space:nowrap}.sal-live-tabs [aria-pressed=true]{border-bottom:3px solid #e72c68!important}.sal-live-tabs .unread{animation:sal-private-pulse 1s ease-in-out infinite alternate}.sal-live-tabs .unread:before{content:"● ";color:#f34275}@keyframes sal-private-pulse{to{box-shadow:inset 0 0 0 2px #f34275}}@media(prefers-reduced-motion:reduce){.sal-live-tabs .unread{animation:none}}.sal-private-active [data-live-chat-list],.sal-private-active [data-live-chat-form],.sal-private-active #guest-chat-list,.sal-private-active #guest-chat-form{display:none!important}';
  parent.append(css);
  const entries = new Map();
  let active = '';
  function add(peer, name) {
    if(entries.has(peer)) return entries.get(peer);
    const button=document.createElement('button');
    button.type='button';button.textContent=name;button.setAttribute('aria-pressed',String(peer===active));
    button.onclick=()=>select(peer,name);
    tabs.append(button);
    const entry={button,latest:0};
    entries.set(peer,entry);return entry;
  }
  function markRead(peer,entry) {
    entry.button.classList.remove('unread');
    try {sessionStorage.setItem('sal-live-read:'+room+':'+peer,String(entry.latest));} catch {}
  }
  function select(peer,name) {
    const entry=add(peer,name);
    if(active!==peer) {
      frame.hidden=!peer;
      frame.src=peer ? base+'/live/'+room+'/private/'+encodeURIComponent(peer)+'?'+new URLSearchParams(query) : 'about:blank';
    }
    active=peer;
    parent.classList.toggle('sal-private-active',Boolean(peer));
    const form=list.closest('[data-live-chat]')?.querySelector('[data-live-chat-form]');
    if(form) form.style.setProperty('display',peer?'none':'flex','important');
    for(const [key,value] of entries) value.button.setAttribute('aria-pressed',String(key===peer));
    markRead(peer,entry);
  }
  add('','Allgemein');
  return {select,update(inbox) {
    for(const row of inbox || []) {
      const entry=add(row.peer,row.name);
      entry.button.textContent=row.name;entry.latest=row.latest;
      if(active===row.peer && !document.hidden) markRead(row.peer,entry);
      else {
        let read=0;try {read=Number(sessionStorage.getItem('sal-live-read:'+room+':'+row.peer));} catch {}
        entry.button.classList.toggle('unread',row.latest>read);
      }
    }
  }};
};
