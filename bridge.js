'use strict';

// MCP Apps speaks JSON-RPC to the containing host. Standalone pages use HTTP.
window.SessionInspectorBridge = (() => {
  if(document.documentElement.dataset.transport !== 'mcp') return null;

  const events = new EventTarget();
  const pending = new Map();
  const previous = typeof resumeInspector==='object' ? resumeInspector : null;
  let nextId = previous?.nextId || 0, origin = previous?.origin ?? null;
  let handshake, connected = false, closed = false, canOpenFile = false;
  let binding = previous?.binding || null, entryStatus = 'connecting', hostTheme = previous?.hostTheme || null;
  let maxHeight = previous?.maxHeight ?? null, reportedHeight = null;
  function send(message) {
    window.parent.postMessage({jsonrpc:'2.0',...message}, origin && origin !== 'null' ? origin : '*');
  }
  function rpc(method,params) {
    if(closed || window.parent===window) return Promise.reject(Error('The app host is unavailable'));
    const id = ++nextId;
    return new Promise((resolve,reject) => {
      const timer = setTimeout(() => {pending.delete(id);reject(Error('App host timed out'));},15000);
      pending.set(id,{resolve,reject,timer});
      send({id,method,params});
    });
  }
  function reportSize() {
    if(!connected || closed)return;
    const natural = Math.max(568,document.body.scrollHeight);
    const height = maxHeight > 0 ? Math.min(natural,maxHeight) : natural;
    if(height===reportedHeight)return;
    reportedHeight=height;
    send({method:'ui/notifications/size-changed',params:{height}});
  }
  function updateContext(context) {
    if(!context)return;
    if(['dark','light'].includes(context.theme) && hostTheme!==context.theme) {
      hostTheme=context.theme;
      events.dispatchEvent(new Event('theme'));
    }
    if(context.containerDimensions) {
      maxHeight=context.containerDimensions.height ?? context.containerDimensions.maxHeight ?? null;
      reportSize();
    }
  }
  function stop() {
    if(closed)return;
    closed=true;observer.disconnect();window.removeEventListener('message',onMessage);
    for (const {timer,reject} of pending.values()) {clearTimeout(timer);reject(Error('The app was closed'));}
    pending.clear();
    events.dispatchEvent(new Event('stop'));
  }
  function onMessage(event) {
    if(closed || event.source!==window.parent || (origin!==null && event.origin!==origin))return;
    const message=event.data;
    if(!message || message.jsonrpc!=='2.0')return;
    if(!message.method) {
      const call=pending.get(message.id);
      if(!call || (!message.error && !Object.hasOwn(message,'result')))return;
      if(origin===null)origin=event.origin;
      pending.delete(message.id);clearTimeout(call.timer);
      if(message.error)call.reject(Error('The app host declined the request'));
      else call.resolve(message.result);
      return;
    }
    if(message.method==='ping') {send({id:message.id,result:{}});return;}
    if(message.method==='ui/resource-teardown') {send({id:message.id,result:{}});stop();return;}
    if(message.method==='ui/notifications/host-context-changed') {updateContext(message.params);return;}
    if(message.method==='ui/notifications/tool-cancelled') {entryStatus='unbound';events.dispatchEvent(new Event('binding'));return;}
    if(message.method==='ui/notifications/tool-result') {
      const meta=message.params?._meta;
      if(binding || !['ready','waiting','unbound'].includes(meta?.status))return;
      entryStatus=meta.status;
      if(typeof meta.binding==='string' && meta.binding)binding=meta.binding;
      events.dispatchEvent(new Event('binding'));
    } else if(Object.hasOwn(message,'id')) {
      send({id:message.id,error:{code:-32601,message:'Method not supported'}});
    }
  }
  window.addEventListener('message',onMessage);
  const observer=new ResizeObserver(reportSize);
  observer.observe(document.body);
  function initialize() {
    if(!handshake)handshake=rpc('ui/initialize',{
      appInfo:{name:'Session inspector',version:document.documentElement.dataset.version},appCapabilities:{},protocolVersion:'2026-01-26'
    }).then(result => {
      connected=true;
      canOpenFile=result.hostCapabilities?.experimental?.['openai/files']!=null;
      send({method:'ui/notifications/initialized',params:{}});
      updateContext(result.hostContext);reportSize();
    }).catch(error => {handshake=null;throw error;});
    return handshake;
  }
  async function call(name,args) {
    const response=await rpc('tools/call',{name,arguments:args});
    if(response?.isError || !response?._meta?.status)throw Error('Inspector service unavailable');
    return response._meta;
  }
  const snapshot = args => call('session_snapshot',{binding,...args});
  async function unpack(first,next) {
    const chunks=[];
    let page=first,offset=0;
    for(;;) {
      if(closed || page.status!==first.status || page.revision!==first.revision ||
        page.version!==first.version || !page.data)throw Error('Incomplete inspector transfer');
      chunks.push(Uint8Array.from(atob(page.data),c=>c.charCodeAt(0)));
      if(page.nextOffset==null)break;
      offset+=page.data.length;
      if(page.nextOffset!==offset)throw Error('Invalid inspector transfer');
      page=await next({revision:first.revision,offset});
    }
    return new Response(new Blob(chunks).stream().pipeThrough(new DecompressionStream('gzip')));
  }
  async function read(knownRevision) {
    await initialize();
    if(!binding)return {status:entryStatus};
    const result=await snapshot(knownRevision ? {knownRevision} : {});
    if(result.status==='chunk') {
      const body=await unpack(result,snapshot);
      return {status:'snapshot',revision:result.revision,snapshot:await body.json()};
    }
    if(result.status==='expired' || result.status==='unbound') {binding=null;entryStatus=result.status;}
    return result;
  }
  async function fetchSource(fileId) {
    const first = await snapshot({revision:'source:'+fileId,offset:0});
    if(first.status!=='chunk')return first;
    return (await unpack(first,snapshot)).json();
  }
  // The host keeps one source transfer per view. A rapid change of diff selectors
  // must not replace a transfer while its remaining chunks are still in flight.
  let sourceQueue=Promise.resolve();
  function readSource(id) {
    const request=sourceQueue.then(()=>fetchSource(id));
    sourceQueue=request.catch(()=>{});
    return request;
  }
  async function openFile(id) {
    if(!canOpenFile || !binding)throw Error('File opening is unavailable');
    const file=await snapshot({revision:'file:'+id,offset:0});
    if(file.status!=='ok' || typeof file.path!=='string' || !file.path)
      throw Error('File unavailable');
    const result=await rpc('openai/files/open',{path:file.path});
    if(result?.isError)throw Error('File opening failed');
  }
  async function reload(route) {
    await initialize();
    const first=await call('reload_inspector',binding?{binding}:{});
    if(first.status==='unbound' || first.status==='expired')
      throw Error('Reopen Session inspector from this chat to reconnect.');
    if(first.status!=='reloaded') {
      if(first.reason==='unavailable')throw Error('Could not find an enabled Session inspector installation. Check Plugins and retry.');
      throw Error('Could not restart the installed inspector. Try reloading again.');
    }
    const target=first.binding || binding;
    const resource=await unpack(first,page=>call('reload_inspector',{binding:target,...page}));
    const bytes=await resource.arrayBuffer();
    if(crypto.subtle) {
      const hash=await crypto.subtle.digest('SHA-256',bytes);
      const hex=Array.from(new Uint8Array(hash),n=>n.toString(16).padStart(2,'0')).join('');
      if(hex!==first.revision)throw Error('The panel changed during reload. Retry.');
    }
    const source=new TextDecoder().decode(bytes);
    const page=new DOMParser().parseFromString(source,'text/html');
    if(!target || !first.version || page.documentElement.dataset.transport!=='mcp' || page.documentElement.dataset.version!==first.version)
      throw Error('The panel and MCP versions differ. Reload again.');
    if(closed)throw Error('The app was closed');
    const root=document.getElementById('inspector-root'), current=document.getElementById('inspector-code');
    const nextRoot=page.getElementById('inspector-root'), code=page.getElementById('inspector-code');
    const styles='style[data-inspector-style]';
    const nextStyles=Array.from(page.querySelectorAll(styles),s=>document.importNode(s,true));
    if(!root || !current?.mountInspector || !nextRoot || !code || !nextStyles.length)
      throw Error('Reopen the inspector tab to load this release.');
    // Let the host's CSP evaluate the installed script before disturbing the current panel.
    // Keep its Document, event handlers and sandbox lifecycle intact across the remount.
    const staged=document.createElement('script');
    staged.dataset.stage='';staged.nonce=current.nonce;staged.textContent=code.textContent;
    document.head.append(staged);
    if(typeof staged.mountInspector!=='function') {
      staged.remove();throw Error('Codex could not load the installed panel. Reopen this tab.');
    }
    const nextRootNode=document.importNode(nextRoot,true);
    const oldStyles=Array.from(document.querySelectorAll(styles));
    const oldVersion=document.documentElement.dataset.version;
    const resume={binding:target,nextId,origin,maxHeight,hostTheme,route};
    stop();
    root.replaceWith(nextRootNode);current.replaceWith(staged);staged.id='inspector-code';
    for(const style of oldStyles)style.remove();
    document.head.append(...nextStyles);
    document.documentElement.dataset.version=first.version;
    try { staged.mountInspector(resume); }
    catch {
      window.SessionInspectorBridge?.dispose();
      nextRootNode.replaceWith(root.cloneNode(true));staged.replaceWith(current);
      for(const style of nextStyles)style.remove();
      document.head.append(...oldStyles);
      document.documentElement.dataset.version=oldVersion;
      current.mountInspector({...resume,restoreError:'The new panel could not start. Previous interface restored.'});
    }
  }
  return {events,read,readSource,openFile,get canOpenFile(){return canOpenFile;},
    reload,dispose:stop,reopened:!!previous,route:previous?.route,restoreError:previous?.restoreError,
    get theme(){return hostTheme;},get closed(){return closed;}};
})();
