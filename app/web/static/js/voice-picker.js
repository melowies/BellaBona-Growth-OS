// Standalone helper. Keep browser voice objects outside Alpine's reactive state.
(function (g) {
  const clean = tag => String(tag || '').replace(/_/g,'-').toLowerCase();
  function candidates(voices, lang) {
    if (!['en','de'].includes(lang)) return [];
    const order = lang==='en'?['en-gb','en-us','en-au','en-ca']:['de-de','de-at','de-ch'];
    function score(v) {
      const i = order.indexOf(clean(v.lang));
      return (i<0?5:i) + (/natural|neural|premium|enhanced/i.test(v.name)?0:10);
    }
    return voices.filter(v=>clean(v.lang).split('-')[0]===lang)
      .sort((a,b)=>score(a)-score(b)||a.name.localeCompare(b.name));
  }
  function create(synth=g.speechSynthesis, Utterance=g.SpeechSynthesisUtterance) {
    let finish=null;
    const picked=new Map();
    const available=lang=>candidates(synth?.getVoices?.()||[],lang);
    const id=v=>JSON.stringify([v.voiceURI,v.name,clean(v.lang)]);
    function current(lang) {
      const list=available(lang);
      return picked.has(lang)?list.find(v=>id(v)===picked.get(lang)):list[0];
    }
    function stop() { if(finish){finish('cancelled'); synth.cancel();} }
    function select(lang,key) {
      if(!available(lang).some(v=>id(v)===key)) return false;
      stop(); picked.set(lang,key); return true;
    }
    function speak(lang,text) {
      stop();
      const voice=current(lang);
      if(!voice || !Utterance) return Promise.resolve('unavailable');
      return new Promise(resolve=>{
        const u=new Utterance(text);
        u.voice=voice; u.lang=voice.lang; u.rate=0.96;
        const done=result=>{
          if(finish!==done)return;
          clearTimeout(timer); finish=null; u.onend=u.onerror=null; resolve(result);
        };
        finish=done;
        const timer=setTimeout(()=>{done('timeout');synth.cancel();},5000+text.length*130);
        u.onend=()=>done('ok');u.onerror=()=>done('error');
        try { synth.speak(u); } catch {done('error');}
      });
    }
    function watch(refresh) {
      synth?.addEventListener?.('voiceschanged',refresh);
      refresh();
      return ()=>{synth?.removeEventListener?.('voiceschanged',refresh);stop();};
    }
    return {available,current,id,select,speak,stop,watch};
  }
  g.DemoVoices={create,candidates};
})(globalThis);
