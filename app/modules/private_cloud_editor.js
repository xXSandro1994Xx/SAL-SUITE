(() => {
  const dialog=document.getElementById('private-md'),form=document.getElementById('private-md-form');
  if(!dialog||!form)return;
  const editor=form.elements.namedItem('content'), message=form.querySelector('[role=status]');
  let url='', history=[], position=-1, applying=false;
  dialog.style.width='min(1100px,96vw)';dialog.style.maxHeight='92vh';dialog.style.overflow='auto';
  const style=document.createElement('style');style.textContent='.md-tools{display:flex;flex-wrap:wrap;gap:4px;padding:8px;background:#f1f5f9;border:1px solid #cbd5e1;border-radius:8px 8px 0 0}.md-tools button{min-width:34px;padding:6px 9px;background:#fff;color:#1e293b;border:1px solid #cbd5e1;border-radius:5px;cursor:pointer}.md-tools button:hover{background:#dbeafe}.md-editor{font:14px/1.6 ui-monospace,Consolas,monospace;border-radius:0 0 8px 8px}.md-preview{min-height:350px;border:1px solid #cbd5e1;border-top:0;padding:18px;overflow-wrap:anywhere;background:#fff;color:#1e293b}.md-preview pre{white-space:pre-wrap;background:#f1f5f9;padding:10px;border-radius:5px}.md-preview table{border-collapse:collapse}.md-preview th,.md-preview td{border:1px solid #cbd5e1;padding:6px}';dialog.prepend(style);
  const toolbar=document.createElement('div');toolbar.className='md-tools';toolbar.setAttribute('role','toolbar');toolbar.setAttribute('aria-label','Markdown formatieren');
  const preview=document.createElement('div');preview.className='md-preview';preview.hidden=true;editor.classList.add('md-editor');editor.before(toolbar);editor.after(preview);
  function record(){if(applying)return;const value=editor.value;if(history[position]===value)return;history=history.slice(0,position+1);history.push(value);if(history.length>100)history.shift();position=history.length-1;}
  function restore(step){const next=position+step;if(next<0||next>=history.length)return;position=next;applying=true;editor.value=history[position];applying=false;editor.focus();}
  editor.addEventListener('input',record);
  function replace(before,after='',placeholder='Text'){
    const start=editor.selectionStart,end=editor.selectionEnd,selected=editor.value.slice(start,end)||placeholder;
    editor.setRangeText(before+selected+after,start,end,'select');editor.focus();editor.setSelectionRange(start+before.length,start+before.length+selected.length);record();
  }
  function lines(prefix){
    const start=editor.selectionStart,end=editor.selectionEnd,from=editor.value.lastIndexOf('\n',Math.max(0,start-1))+1;
    const selected=editor.value.slice(from,end)||'Text',replacement=selected.split('\n').map(line=>prefix+line).join('\n');
    editor.setRangeText(replacement,from,end,'select');editor.focus();record();
  }
  function button(label,title,action){const b=document.createElement('button');b.type='button';b.textContent=label;b.title=title;b.setAttribute('aria-label',title);b.onclick=action;toolbar.append(b);}
  button('↶','Rückgängig',()=>restore(-1));button('↷','Wiederholen',()=>restore(1));
  button('H1','Überschrift',()=>lines('# '));button('H2','Unterüberschrift',()=>lines('## '));
  button('B','Fett',()=>replace('**','**'));button('I','Kursiv',()=>replace('*','*'));button('S','Durchgestrichen',()=>replace('~~','~~'));
  button('•','Aufzählung',()=>lines('- '));button('1.','Nummerierte Liste',()=>lines('1. '));button('☑','Aufgabenliste',()=>lines('- [ ] '));button('❝','Zitat',()=>lines('> '));
  button('</>','Code',()=>replace('`','`','Code'));button('{ }','Codeblock',()=>replace('```\n','\n```','Code'));
  button('🔗','Link einfügen',()=>{const target=prompt('Linkadresse (https:// …):','https://');if(!target)return;try{const u=new URL(target);if(!['http:','https:'].includes(u.protocol))throw new Error();replace('[',']('+u.href+')','Linktext');}catch{message.textContent='Bitte eine gültige HTTP- oder HTTPS-Adresse eingeben.';}});
  button('▦','Tabelle einfügen',()=>{const text='| Spalte 1 | Spalte 2 |\n| --- | --- |\n| Inhalt | Inhalt |';editor.setRangeText(text,editor.selectionStart,editor.selectionEnd,'end');editor.focus();record();});
  button('―','Trennlinie einfügen',()=>{editor.setRangeText('\n\n---\n\n',editor.selectionStart,editor.selectionEnd,'end');editor.focus();record();});
  const previewButton=document.createElement('button');previewButton.type='button';previewButton.textContent='Vorschau';previewButton.setAttribute('aria-pressed','false');toolbar.append(previewButton);
  function inline(target,text){
    const pattern=/(\*\*[^*]+\*\*|~~[^~]+~~|\*[^*]+\*|`[^`]+`)/g;let last=0;for(const match of text.matchAll(pattern)){target.append(document.createTextNode(text.slice(last,match.index)));const token=match[0],tag=token.startsWith('**')?'strong':token.startsWith('~~')?'del':token.startsWith('`')?'code':'em',node=document.createElement(tag);node.textContent=token.slice(tag==='strong'||tag==='del'?2:1,tag==='strong'||tag==='del'?-2:-1);target.append(node);last=match.index+token.length;}target.append(document.createTextNode(text.slice(last)));
  }
  function renderPreview(){
    preview.replaceChildren();let list=null,code=null;
    for(const line of editor.value.split('\n')){
      if(line.startsWith('```')){if(code){code=null;}else{code=document.createElement('pre');preview.append(code);}list=null;continue;}
      if(code){code.textContent+=line+'\n';continue;}
      const heading=line.match(/^(#{1,6})\s+(.*)$/),bullet=line.match(/^\s*[-*]\s+(.*)$/),numbered=line.match(/^\s*\d+\.\s+(.*)$/),quote=line.match(/^>\s?(.*)$/);
      if(bullet||numbered){const tag=bullet?'ul':'ol';if(!list||list.tagName.toLowerCase()!==tag){list=document.createElement(tag);preview.append(list);}const item=document.createElement('li');inline(item,(bullet||numbered)[1]);list.append(item);continue;}
      list=null;if(/^\s*---\s*$/.test(line)){preview.append(document.createElement('hr'));continue;}
      const element=document.createElement(heading?'h'+heading[1].length:quote?'blockquote':'p');inline(element,heading?heading[2]:quote?quote[1]:line||' ');preview.append(element);
    }
  }
  previewButton.onclick=()=>{const showing=preview.hidden;if(showing)renderPreview();preview.hidden=!showing;editor.hidden=showing;previewButton.textContent=showing?'Bearbeiten':'Vorschau';previewButton.setAttribute('aria-pressed',String(showing));};
  document.querySelectorAll('a[href^="/agency/private-cloud/markdown/"]').forEach(link=>link.addEventListener('click',async event=>{
    event.preventDefault();url=link.getAttribute('href');message.textContent='Lädt …';preview.hidden=true;editor.hidden=false;previewButton.textContent='Vorschau';previewButton.setAttribute('aria-pressed','false');dialog.showModal();
    try{const response=await fetch(url,{credentials:'same-origin'});if(!response.ok)throw new Error('Datei konnte nicht geladen werden.');const data=await response.json();dialog.querySelector('h2').textContent=data.name;editor.value=data.content;history=[editor.value];position=0;message.textContent='';}catch(error){message.textContent=error.message;}
  }));
  form.addEventListener('submit',async event=>{event.preventDefault();message.textContent='Speichert …';try{const response=await fetch(url,{method:'POST',credentials:'same-origin',body:new FormData(form)});if(!response.ok)throw new Error('Speichern fehlgeschlagen.');message.textContent='Gespeichert.';}catch(error){message.textContent=error.message;}});
})();
