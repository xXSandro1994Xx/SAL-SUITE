"use strict";
window.setupHomeStudio=function(panel,prefix,canTake,createMixer){
  panel.innerHTML='<label>Home-PBX-Adresse<input type="url" autocomplete="off" placeholder="https://homepbx:8443"></label><label>Studio-Schlüssel<input type="password" autocomplete="off"></label><button type="button" data-connect>Verbinden</button><p role="status"></p><section hidden><h3></h3><div data-calls></div><button hidden type="button" data-release>Zurück in die Warteschlange</button><h4>Wartemusik</h4><p data-tracks></p><label>Musiktitel ergänzen<input type="file" accept=".wav,.mp3"></label><button type="button" data-upload>Hochladen</button></section>';
  const get=selector=>panel.querySelector(selector);
  const address=get('[type=url]'),key=get('[type=password]'),connect=get('[data-connect]'),state=get('[role=status]'),section=get('section'),hold=get('[data-release]');
  let ua=null,session=null,mixer=null,pending=0,timer=0,base='',token='',generation=0,polling=false;
  async function request(path,data){
    const res=await fetch(base+'/studio-api/'+path,{method:data?'POST':'GET',body:data,credentials:'omit',cache:'no-store',redirect:'error',headers:{Authorization:'Bearer '+token}});
    const result=await res.json();
    if(!res.ok)throw Error(result.detail||'PBX-Anfrage fehlgeschlagen.');
    return result;
  }
  function release(){
    clearTimeout(pending);pending=0;
    if(session&&!session.isEnded())session.terminate();
  }
  function disconnect(){
    generation++;release();clearInterval(timer);ua?.stop();ua=null;token='';section.hidden=true;
    address.disabled=key.disabled=false;connect.textContent='Verbinden';state.textContent='Nicht verbunden.';
  }
  async function poll(){
    if(polling)return;polling=true;
    const run=generation;
    try{
      const data=await request('queue');
      if(run!==generation)return;
      get('h3').textContent=data.name;get('[data-tracks]').textContent=data.tracks.join(' · ')||'Standard-Wartemusik';
      const calls=get('[data-calls]');calls.replaceChildren();
      for(const call of data.calls){
        const button=document.createElement('button');button.type='button';button.textContent=(call.caller||'Unbekannt')+' · Ins Live holen';
        button.disabled=!!session||!!pending||!ua?.isRegistered()||!canTake();
        button.onclick=async()=>{
          if(session||pending||!canTake())return;
          pending=setTimeout(()=>{pending=0;state.textContent='Keine Zustellung durch die PBX.'},22000);
          button.disabled=true;
          try{await request('take',new URLSearchParams({channel:call.channel}))}
          catch(e){clearTimeout(pending);pending=0;state.textContent=e.message}
        };
        calls.append(button);
      }
      if(!data.calls.length)calls.textContent='Keine wartenden Anrufer.';
    }catch(e){if(run===generation)state.textContent=e.message}finally{polling=false}
  }
  function receive(s){
    if(session||!pending||!canTake()||s.direction!=='incoming'){s.terminate();return}
    clearTimeout(pending);pending=0;session=s;
    function cleanup(){
      if(session!==s)return;session=null;mixer?.close();mixer=null;hold.hidden=true;
      state.textContent='Studio-Leitung frei.';if(ua)poll();
    }
    s.on('failed',cleanup);s.on('ended',cleanup);
    try{
      mixer=createMixer();
      s.on('peerconnection',({peerconnection})=>peerconnection.addEventListener('track',e=>{
        if(e.track.kind==='audio'&&session===s)mixer.receive(e.track);
      }));
      s.on('confirmed',()=>{state.textContent='Anrufer im Browser-Stream.';hold.hidden=false});
      s.answer({mediaStream:mixer.outgoing,mediaConstraints:{audio:true,video:false},pcConfig:{iceServers:[]}});
    }catch(e){s.terminate();cleanup();state.textContent=e.message}
  }
  connect.onclick=async()=>{
    if(ua){disconnect();return}
    const run=++generation;connect.disabled=true;
    try{
      const url=new URL(address.value);
      if(url.protocol!=='https:'||url.username||url.password||url.search||url.hash||url.pathname!=='/')throw Error('HTTPS-Adresse der Home-PBX ohne Pfad eingeben.');
      base=url.origin;token=key.value.trim();if(!token)throw Error('Studio-Schlüssel eingeben.');
      const account=await request('session');
      if(!window.JsSIP)await new Promise((ok,fail)=>{
        const script=document.createElement('script');script.src=prefix+'/studio-sip.js';script.onload=ok;script.onerror=()=>fail(Error('Telefonbibliothek fehlt. SAL Videos neu bauen.'));document.head.append(script);
      });
      if(run!==generation)return;
      const link=new JsSIP.WebSocketInterface('wss://'+url.host+'/ws');
      ua=new JsSIP.UA({sockets:[link],uri:'sip:'+account.extension+'@'+url.hostname,password:account.password,session_timers:false});
      ua.on('newRTCSession',({session:s})=>receive(s));
      for(const [event,msg] of Object.entries({registered:'API und Telefon verbunden.',registrationFailed:'API erreichbar, SIP-Anmeldung fehlgeschlagen.',disconnected:'Telefonverbindung unterbrochen.'})){
        ua.on(event,()=>{if(run===generation)state.textContent=msg});
      }
      ua.start();key.value='';key.disabled=address.disabled=true;section.hidden=false;connect.textContent='Trennen';
      state.textContent='API verbunden. Telefon meldet sich an …';await poll();if(run===generation)timer=setInterval(poll,3000);
    }catch(e){if(run===generation){disconnect();state.textContent=e.message}}finally{connect.disabled=false}
  };
  hold.onclick=release;
  get('[data-upload]').onclick=async e=>{
    const button=e.currentTarget,input=get('[type=file]'),file=input.files[0];if(!file){state.textContent='WAV oder MP3 auswählen.';return}
    const data=new FormData();data.append('file',file);button.disabled=true;
    try{await request('music',data);input.value='';state.textContent='Wartemusik ergänzt.';await poll()}catch(err){state.textContent=err.message}finally{button.disabled=false}
  };
  window.addEventListener('pagehide',disconnect);
  return {release,disconnect,busy:()=>Boolean(session||pending)};
};
