'use strict';

const ActivityExplorer = (() => {
  // Keep the original URL values for time and frequency, including saved group links.
  const sorts = {
    time:{label:'Time', desc:'newest', asc:'oldest'},
    frequency:{label:'Frequency', desc:'most', asc:'least'},
    input:{label:'Input tokens', desc:'input', asc:'input-asc'},
    output:{label:'Output tokens', desc:'output', asc:'output-asc'},
    total:{label:'Total tokens', desc:'total', asc:'total-asc'},
  };
  function sortField(order) {
    return Object.keys(sorts).find(key=>sorts[key].desc===order || sorts[key].asc===order);
  }
  const sizes = [10,25,50,100,'all'];
  const prefs = {sort:'newest', group:null, occurrenceSort:'newest', size:25, returnToActivity:false};
  const blankPage = () => ({page:1, top:0, key:null, offset:0, focus:null});
  const pages = {list:blankPage(), occurrences:blankPage()};
  const pageMemory = () => state.session && selection().mode==='occurrences' ? pages.occurrences : pages.list;
  function resetPages() { pages.list=blankPage(); pages.occurrences=blankPage(); }
  function sizeValue(value) { return sizes.find(size=>String(size)===String(value)) ?? 25; }

  const collator = new Intl.Collator('en', {numeric:true});
  let previousSession, ledger, resultKey, result;

  function groupKey(event) { return event.kind + ':' + event.name; }
  function isFrequency() { return sortField(prefs.sort)==='frequency'; }
  function emptyUsage() { return {input:0, output:0, requests:0}; }

  function requestKey(r) { return r.usageKey ?? r.index; }
  function hasTokenCount(value) { return Number.isInteger(value) && value >= 0; }
  function tokenValue(tokens,field) {
    if (field==='total') {
      return hasTokenCount(tokens?.input) && hasTokenCount(tokens?.output) ? tokens.input+tokens.output : null;
    }
    return hasTokenCount(tokens?.[field]) ? tokens[field] : null;
  }
  function orderedEvents(rows,order) {
    const field=sortField(order);
    if (field==='time') return order==='oldest' ? rows.slice().reverse() : rows;
    const direction=order===sorts[field].asc ? 1 : -1;
    // Both source lists are newest first. Stable ties keep that order, even for missing values.
    return rows.slice().sort((a,b)=>{
      const left=tokenValue(a.e.payloadTokens,field), right=tokenValue(b.e.payloadTokens,field);
      if (left==null || right==null) return Number(left==null)-Number(right==null);
      return direction*(left-right);
    });
  }
  function newPayload() { return {input:0, output:0, knownInput:0, knownOutput:0}; }
  function addPayload(total,e) {
    for (const [direction,known] of [['input','knownInput'],['output','knownOutput']]) {
      const n = e.payloadTokens?.[direction];
      if (hasTokenCount(n)) { total[direction]+=n; total[known]++; }
    }
  }
  function trackRequest(usage,seen,r) {
    const key=requestKey(r);
    if (r.accountingReset || seen.has(key)) return;
    seen.add(key);
    usage.requests++;
    usage.input+=r.input;
    usage.output+=r.output;
  }

  function buildLedger() {
    if (previousSession === state.session) return;
    previousSession = state.session;
    resultKey = null;
    const groups = new Map(), types = new Set(), timeline = [], recorded = new Set();
    for (const r of state.session.steps) {
      for (const e of r.events) {
        if (recorded.has(e.id)) continue;
        recorded.add(e.id);
        const key = groupKey(e);
        const row = {e, request:r, key:e.id, timestamp:Date.parse(e.time) || 0};
        timeline.push(row);
        types.add(e.kind);
        if (!groups.has(key)) groups.set(key,{key, kind:e.kind, name:e.name, rows:[], usage:emptyUsage(), seen:new Set(), payload:newPayload()});
        const group = groups.get(key);
        group.rows.push(row);
        trackRequest(group.usage,group.seen,r);
        addPayload(group.payload,e);
      }
    }
    const newest = (a,b) => b.timestamp-a.timestamp || (b.e.line || 0)-(a.e.line || 0) || b.request.index-a.request.index;
    timeline.sort(newest);
    for (const group of groups.values()) group.rows.sort(newest);
    ledger = {timeline, groups, types};
  }

  function scopedUsage(rows) {
    const seen = new Set(), usage = emptyUsage();
    for (const row of rows) trackRequest(usage,seen,row.request);
    return usage;
  }

  function selection() {
    buildLedger();
    const cacheKey = JSON.stringify([state.filter, prefs.sort, prefs.group, prefs.occurrenceSort]);
    if (resultKey === cacheKey) return result;
    resultKey = cacheKey;
    const group = isFrequency() && prefs.group ? ledger.groups.get(prefs.group) : null;
    if (group && (state.filter === 'all' || group.kind === state.filter)) {
      const rows = orderedEvents(group.rows,prefs.occurrenceSort);
      result = {mode:'occurrences', group, rows, usage:group.usage};
      return result;
    }
    const included = e => state.filter === 'all' || e.kind === state.filter;
    const filtered = ledger.timeline.filter(row => included(row.e));
    const usage = scopedUsage(filtered);
    if (!isFrequency()) {
      result = {mode:'events', rows:orderedEvents(filtered,prefs.sort), usage};
    } else {
      const direction = prefs.sort === 'most' ? -1 : 1;
      const rows = Array.from(ledger.groups.values()).filter(included);
      rows.sort((a,b) => direction*(a.rows.length-b.rows.length) || collator.compare(a.name,b.name) || collator.compare(a.kind,b.kind));
      result = {mode:'frequency', rows, usage};
    }
    return result;
  }

  function readUrl(params, memo) {
    const order = params.get('sort') || memo?.activitySort;
    prefs.sort = sortField(order) ? order : 'newest';
    const filter = params.get('type') || state.filter;
    state.filter = Object.hasOwn(labels,filter) ? filter : 'all';
    prefs.group = isFrequency() ? params.get('group') || memo?.activityGroup || null : null;
    const occurrence=params.get('order') || memo?.occurrenceSort;
    const field=sortField(occurrence);
    prefs.occurrenceSort = field && field!=='frequency' ? occurrence : 'newest';
    prefs.size = sizeValue(params.get('rows') || memo?.activitySize);
    resetPages();
    for (const slot of ['list','occurrences']) {
      const previous=memo?.activityPages?.[slot];
      if(previous && Number.isSafeInteger(previous.page) && previous.page>0) Object.assign(pages[slot],previous);
    }
    const requestedPage=Number(params.get('page'));
    if(Number.isSafeInteger(requestedPage) && requestedPage>0 && requestedPage!==pageMemory().page) {
      Object.assign(pageMemory(),blankPage(),{page:requestedPage});
    }

    prefs.returnToActivity = Boolean(state.eventId && (params.get('from') === 'activity' || memo?.activityOrigin));
    if (prefs.returnToActivity) state.from = 'activity';
  }

  function writeUrl(url, memo) {
    Object.assign(memo,{activitySort:prefs.sort, activityGroup:prefs.group, occurrenceSort:prefs.occurrenceSort,
      activitySize:prefs.size, activityPages:pages, activityOrigin:prefs.returnToActivity});
    const visible = state.view === 'activity' || prefs.returnToActivity;
    const values = {
      sort: visible && prefs.sort !== 'newest' ? prefs.sort : null,
      type: visible && state.filter !== 'all' ? state.filter : null,
      group: visible && isFrequency() ? prefs.group : null,
      order: visible && prefs.group && prefs.occurrenceSort !== 'newest' ? prefs.occurrenceSort : null,
      from: prefs.returnToActivity ? 'activity' : null,
      rows: visible && prefs.size!==25 ? String(prefs.size) : null,
      page: visible && pageMemory().page>1 ? String(pageMemory().page) : null,
    };
    for (const [k,v] of Object.entries(values)) {
      if (v) url.searchParams.set(k,v);
      else url.searchParams.delete(k);
    }
  }

  function rememberOrigin(view,eventId) {
    const returning = view==='activity' && prefs.returnToActivity;
    if(state.view==='activity') {
      capture();
      if(eventId) pageMemory().focus=eventId;
      saveUrl();
    }
    prefs.returnToActivity = Boolean(view === 'request' && eventId && state.view === 'activity');
    return returning;
  }

  function option(value,label,selectedValue) {
    return `<option value="${html(value)}"${value===selectedValue?' selected':''}>${html(label)}</option>`;
  }

  function tokenStrip(usage,group) {
    const count = usage.requests;
    return `<section class="activity-io" id="activity-io" aria-label="Measured model input and output" data-input-tokens="${usage.input}" data-output-tokens="${usage.output}" data-request-count="${count}">
      <div class="activity-scope"><b>Step I/O</b><span>${number(count)} unique step${count===1?'':'s'}</span></div>
      <dl class="activity-counts"><div><dt>Input tokens</dt><dd>${number(usage.input)}</dd></div><div><dt>Output tokens</dt><dd>${number(usage.output)}</dd></div></dl>
      <p>Steps with matching events. Groups can overlap.</p>
      ${group && isTool(group.kind,group.payload)?expandedPayload(group.payload,group.rows.length):''}</section>`;
  }

  function sortControls(occurrences) {
    const order=occurrences ? prefs.occurrenceSort : prefs.sort;
    const field=sortField(order), ascending=order===sorts[field].asc;
    const label=ascending ? 'Ascending. Sort descending' : 'Descending. Sort ascending';
    const choices=Object.keys(sorts).filter(key=>!occurrences || key!=='frequency');
    return `<span class="select-control"><select id="activity-sort" aria-label="Sort ${occurrences?'occurrences':'activity'} by">${choices.map(key=>option(key,sorts[key].label,field)).join('')}</select></span>
      <button type="button" class="icon" id="activity-direction" aria-label="${label}" title="${label}">
        <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
          <path d="${ascending?'M8 14V2m-5 5 5-5 5 5':'M8 2v12m-5-5 5 5 5-5'}"/></svg></button>`;
  }

  function panel() {
    const {mode,group,usage} = selection();
    const choices = ['all',...Object.keys(labels).filter(k=>ledger.types.has(k))];
    const filter = `<span class="select-control"><select id="event-filter" aria-label="Filter by event type">${choices.map(k=>option(k,k==='all'?'All types':labels[k],state.filter)).join('')}</select></span>`;
    const header = mode === 'occurrences' ?
      `<div class="activity-toolbar"><button class="link" id="back-to-groups">‹ Groups</button>${sortControls(true)}</div>
       <div class="activity-group-title"><h2 title="${html(group.name)}">${html(group.name)}</h2><p>${html(labels[group.kind] || group.kind)} · ${number(group.rows.length)} occurrence${group.rows.length===1?'':'s'}</p></div>` :
      `<div class="activity-toolbar"><h2>Activity</h2>${filter}${sortControls(false)}</div>`;
    const field=sortField(group ? prefs.occurrenceSort : prefs.sort);
    return `<section class="panel list-panel activity-panel" data-canvas-part="activity" data-activity-mode="${mode}" data-activity-sort="${field}">
      <div class="activity-head">${header}</div>${tokenStrip(usage,group)}
      <div id="event-list" class="list-viewport" role="region" aria-label="Activity rows on this page" tabindex="0"></div>
      <div class="pagination activity-pagination"><label class="activity-page-size" for="activity-page-size">Rows
        <span class="select-control"><select id="activity-page-size" aria-label="Rows per page">${sizes.map(n=>option(n,n==='all'?'All':n,prefs.size)).join('')}</select></span></label>
        <span class="page-info" id="page-info"></span><div class="page-controls">
      <button id="previous-page" data-page="-1" aria-label="Previous page">‹ Prev</button><button id="next-page" data-page="1" aria-label="Next page">Next ›</button></div></div></section>`;
  }

  function isTool(kind,tally) {
    return ['command','mcp','tool','skill'].includes(kind) || tally.knownInput>0 || tally.knownOutput>0;
  }
  function estimate(n,known,full=false) { return known ? (full?number(n):short(n)) : '—'; }
  function expandedPayload(tally,count) {
    const cells = [['Arguments','input','knownInput'],['Results','output','knownOutput']];
    return `<div class="activity-payload" data-payload-summary><b>Tool I/O estimate</b><div>${cells.map(([label,field,known])=>
      `<span>${label} <strong>${estimate(tally[field],tally[known],true)}</strong> <small>(${tally[known]}/${count})</small></span>`).join('')}</div>
      <p>Observed text tokens · events with estimates in parentheses</p></div>`;
  }
  function ioLabel(tally,total) {
    const sum=total===undefined ? '' : `<span>sum <strong>${short(total)}</strong></span>`;
    return `<span class="activity-row-io" aria-hidden="true"><span>in <strong>${estimate(tally.input,tally.knownInput)}</strong></span><span>out <strong>${estimate(tally.output,tally.knownOutput)}</strong></span>${sum}</span>`;
  }
  function rowButton(item,mode,field) {
    const group = mode === 'frequency';
    const e = group ? item : item.e;
    const kind = e.kind, title = group ? item.name : mode === 'occurrences' ? 'Step '+stepLabel(item.request) : e.name;
    const input = group ? item.usage.input : item.request.input;
    const output = group ? item.usage.output : item.request.output;
    const tally = group ? item.payload : newPayload();
    if (!group) addPayload(tally,e);
    const count = group ? `×${number(item.rows.length)}` : mode === 'events' ? stepLabel(item.request) : labels[kind] || kind;
    const detail = group ? (labels[kind] || kind) + ' · '+item.usage.requests+(item.usage.requests===1?' step':' steps') : clock(e.time);
    const attrs = group ? `data-group="${html(item.key)}" data-occurrences="${item.rows.length}"` : `data-event="${html(e.id)}" data-request="${item.request.index}"`;
    const access = group ? `${e.name}, ${item.rows.length} occurrences. Open occurrences.` : `${e.name}, step ${stepLabel(item.request)}. Open event details.`;
    const countScope=group?item.rows.length:1;
    const hasIo=isTool(kind,tally) || field==='input' || field==='output' || field==='total';
    const total=field==='total' ? tokenValue(e.payloadTokens,'total') : undefined;
    const totalAccess=field==='total' ? ` Estimated total tokens: ${number(total)}.` : '';
    const tokenAccess=hasIo?` Estimated tool argument tokens: ${estimate(tally.input,tally.knownInput,true)} (${tally.knownInput} of ${countScope} observed). Estimated result tokens: ${estimate(tally.output,tally.knownOutput,true)} (${tally.knownOutput} of ${countScope} observed).${totalAccess}`:'';

    return `<button class="event activity-event" data-kind="${html(kind)}" ${attrs} data-input-tokens="${input}" data-output-tokens="${output}" aria-label="${html(access+tokenAccess)}"><span class="marker">${icon(kind)}</span>
      <span class="event-copy"><span class="activity-row-title"><b class="event-name" title="${html(title)}">${html(title)}</b><span class="activity-quantity">${html(count)}</span></span>
      <span class="activity-row-meta"><span class="event-meta">${html(detail)}</span>${hasIo?ioLabel(tally,total):''}</span></span><span class="event-arrow" aria-hidden="true">›</span></button>`;
  }

  function rowKey(button) { return button?.dataset.group || button?.dataset.event || null; }
  function rowSelector(key) { return '[data-event="'+CSS.escape(key)+'"],[data-group="'+CSS.escape(key)+'"]'; }

  function capture() {
    const list=main.querySelector('.activity-panel #event-list');
    if(!list || !list.dataset.slot) return;
    const memory=pages[list.dataset.slot], page=Number(list.dataset.page);
    if(memory.page!==page) return;
    memory.top=list.scrollTop;
    const first=list.firstElementChild;
    const height=first?.classList.contains('activity-event') ? first.getBoundingClientRect().height : 0;
    const row=height?list.children[Math.floor(memory.top/height)]:null;
    memory.key=(memory.top>0 || page>1)?rowKey(row):null;
    memory.offset=height?memory.top%height:0;
    const focused=rowKey(document.activeElement);
    if(focused && list.contains(document.activeElement))memory.focus=focused;
  }

  function restoreFocus() {
    const key=pageMemory().focus;
    const button=key && $('#event-list')?.querySelector(rowSelector(key));
    if(button)button.focus({preventScroll:true});
    return Boolean(button);
  }

  function redraw() {
    const list=$('#event-list');
    if(!list) return;
    const {mode,rows}=selection();
    const slot=mode==='occurrences'?'occurrences':'list', memory=pages[slot];
    const length=prefs.size==='all'?Math.max(1,rows.length):prefs.size;
    const totalPages=Math.max(1,Math.ceil(rows.length/length));
    let page=Math.max(1,Math.min(memory.page,totalPages));
    const keyIndex=memory.key ? rows.findIndex(row=>row.key===memory.key) : -1;
    if(keyIndex>=0)page=Math.floor(keyIndex/length)+1;
    const movedPage=memory.page!==page;
    memory.page=page;
    const start=(page-1)*length, stop=Math.min(rows.length,start+length);
    if(list.activityRows!==rows || list.dataset.page!==String(page) || list.dataset.size!==String(prefs.size)) {
      const field=sortField(mode==='occurrences' ? prefs.occurrenceSort : prefs.sort);
      list.innerHTML=rows.slice(start,stop).map(row=>rowButton(row,mode,field)).join('') || '<p class="empty">No matching activity.</p>';
      list.activityRows=rows;
      list.dataset.slot=slot;
      list.dataset.page=page;
      list.dataset.size=prefs.size;
      const anchor=keyIndex>=start && keyIndex<stop ? list.children[keyIndex-start] : null;
      list.scrollTop=anchor ? (keyIndex-start)*anchor.getBoundingClientRect().height+memory.offset : memory.top;
      if(!list.hasAttribute('data-scroll-bound')) {
        list.addEventListener('scroll',capture,{passive:true});
        list.dataset.scrollBound='true';
      }
    }
    const noun=mode==='frequency'?'groups':'events';
    $('#page-info').textContent=rows.length?`${number(start+1)}–${number(stop)} of ${number(rows.length)} ${noun}`:`0 ${noun}`;
    $('#previous-page').disabled=page===1;
    $('#next-page').disabled=page===totalPages;
    if(movedPage && state.view==='activity')saveUrl();
  }

  function page(step) {
    const {rows}=selection(), memory=pageMemory();
    const total=prefs.size==='all'?1:Math.max(1,Math.ceil(rows.length/prefs.size));
    const target=Math.max(1,Math.min(total,memory.page+step));
    if(target===memory.page)return;
    Object.assign(memory,blankPage(),{page:target});
    saveUrl(); redraw();
  }
  function repaint(focusSelector, push=false) {
    saveUrl(push); render();
    main.querySelector(focusSelector)?.focus({preventScroll:true});
  }
  function changeSort(field) {
    const occurrences=selection().mode==='occurrences';
    const key=occurrences?'occurrenceSort':'sort';
    const current=sortField(prefs[key]);
    let ascending=prefs[key]===sorts[current].asc;
    if (!field) ascending=!ascending;
    const next=field || current;
    if(!Object.hasOwn(sorts,next) || (occurrences && next==='frequency'))return;
    prefs[key]=ascending ? sorts[next].asc : sorts[next].desc;
    if(occurrences)pages.occurrences=blankPage();
    else {prefs.group=null; resetPages();}
  }
  function onClick(button) {
    if (state.view !== 'activity') return false;
    if (button.dataset.group) {
      capture(); pages.list.focus=button.dataset.group; saveUrl();
      prefs.group=button.dataset.group; prefs.occurrenceSort='newest'; pages.occurrences=blankPage();
      repaint('#back-to-groups',true);
    } else if (button.id === 'back-to-groups') {
      capture(); saveUrl();
      const previous=prefs.group; prefs.group=null;
      repaint('[data-group="'+CSS.escape(previous)+'"]',true);
    } else if (button.id === 'activity-direction') {
      changeSort(); repaint('#activity-direction');
    } else return false;
    return true;
  }
  function onChange(control) {
    if (state.view !== 'activity') return;
    if (control.id === 'event-filter') {
      state.filter=control.value; prefs.group=null; resetPages();
    } else if (control.id === 'activity-sort') {
      changeSort(control.value);
    } else if (control.id === 'activity-page-size') {
      prefs.size=sizeValue(control.value); resetPages();
    } else return;
    repaint('#'+control.id);
  }

  function evidenceBack() { return prefs.returnToActivity; }
  function labelEvidenceBack() {
    if(!prefs.returnToActivity)return;
    const button=$('#close-evidence');
    if(button)button.textContent=prefs.group?'‹ Occurrences':'‹ Activity';
  }
  function eventCount() { buildLedger(); return ledger.timeline.length; }
  return {readUrl,writeUrl,rememberOrigin,capture,restoreFocus,eventCount,panel,redraw,page,onClick,onChange,evidenceBack,labelEvidenceBack};
})();
