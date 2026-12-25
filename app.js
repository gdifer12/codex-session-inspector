'use strict';

const $ = selector => document.querySelector(selector);
const main = $('#main');
const hosted = document.documentElement.dataset.transport==='mcp';
const appHost = window.SessionInspectorBridge;
const lifetime = new AbortController();
const duringMount = {signal:lifetime.signal};
// Keep view and drill-down state inside the native tab's opaque iframe.
let localNavigation = hosted, localAddress = appHost?.route?.address || 'https://session-inspector.invalid/', localMemo = appHost?.route?.memo || null;
const routeUrl = () => new URL(localNavigation ? localAddress : location.href);
const routeMemo = () => localNavigation ? localMemo : history.state;
function writeRoute(url,memo,push=false) {
  if(!localNavigation) {
    try {
      if(push && url.href!==location.href)history.pushState(memo,'',url);
      else history.replaceState(memo,'',url);
      return;
    } catch {localNavigation=true;}
  }
  localAddress=url.href;localMemo=structuredClone(memo);
}
const themeKey = 'session-inspector.theme-mode';
let themeMode = 'codex';
let hostTheme = 'system';
let hostPalettes = null;
let appearanceKey = '';
const paletteRoles = ['surface','surfaceUnder','panel','elevated','control','text','secondaryText','tertiaryText','border','borderStrong','accent','accentText','buttonSecondary','buttonSecondaryHover','skill','success','danger'];
const themeModes = ['codex', 'light', 'dark'];
let heldArrow = null;
let plotGesture = null;
let lastPlotTap = null;
const systemTheme = matchMedia('(prefers-color-scheme: dark)');
const wide = matchMedia('(min-width: 740px)');
const numbers = new Intl.NumberFormat('en-US');
const compact = new Intl.NumberFormat('en-US', {notation: 'compact', maximumFractionDigits: 1});
const labels = {mcp:'MCP', skill:'Skill read', command:'Command', tool:'Tool', compaction:'Compaction', agent:'Agent', message:'Message', context:'Context'};
const icons = {
  pin:'<path d="m12 2 6 6-2 1-3.5 3.5-.5 3.5-8-8 3.5-.5L11 4zM8 12l-5 5"/>',
  first:'<path d="m10 5-5 5 5 5m6-10-5 5 5 5"/>',
  last:'<path d="m10 5 5 5-5 5M4 5l5 5-5 5"/>',
  mcp:'<path d="M8 3v4m4-4v4M6 7h8v2a4 4 0 0 1-4 4v3"/>',
  skill:'<path d="M3 3.5h5.3L10 5l1.7-1.5H17v11h-5.3L10 16l-1.7-1.5H3zM10 5v10"/>',
  command:'<path d="m3 5 5 5-5 5m7-1h6"/>',
  agent:'<circle cx="7" cy="7" r="3"/><path d="M2 16c.4-3 2-4.5 5-4.5s4.6 1.5 5 4.5m.5-12a2.8 2.8 0 0 1 0 5.3M14 12q3 .3 3.5 3.5"/>',
  compaction:'<path d="m2 5 4 4m0-4v4H2m16 6-4-4m0 4v-4h4"/>',
  other:'<circle cx="10" cy="10" r="5"/><path d="M10 7v3l2 1"/>',
  light:'<circle cx="10" cy="10" r="3.3"/><path d="M10 1v2m0 14v2M1 10h2m14 0h2M3.5 3.5 5 5m10 10 1.5 1.5m0-13L15 5M5 15l-1.5 1.5"/>',
  dark:'<path d="M15.9 12.6A7.3 7.3 0 0 1 7.4 4a7 7 0 1 0 8.5 8.6z"/>',
};
const state = {
  session:null, signature:'', selected:null, view:'overview', eventId:null, from:'overview',
  range:'all', baseline:null, filter:'all', activityAnchor:null,
};
const number = value => Number.isFinite(value) ? numbers.format(value) : '—';
const short = value => Number.isFinite(value) ? compact.format(value).toLowerCase() : '—';
const change = value => value == null ? '—' : (value > 0 ? '+' : '') + number(value);
const html = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const clock = value => {
  const d = new Date(value);
  return value && Number.isFinite(d.getTime()) ? d.toLocaleTimeString('en-GB',{hour:'2-digit',minute:'2-digit',second:'2-digit'}) : '—';
};
const icon = kind => `<svg aria-hidden="true" viewBox="0 0 20 20">${icons[kind] || icons.other}</svg>`;
// URLs and evidence use rollout IDs. Both chart tracks use consecutive steps.
let stepsBySource = new Map(), positions = new Map(), eventOwners = new Map(), callRecords = new Map();
const replySteps = new Map();
const comparisonStarts = [];
function followsCompaction(previous, step) {
  // The marker can belong to the compactor's own request or the first input after it.
  return previous?.compositionStatus==='compaction-input-unknown' ||
    (step.compositionStatus!=='compaction-input-unknown' && events(step).some(e=>e.kind==='compaction'));
}
function indexSteps(data) {
  stepsBySource = new Map(); positions = new Map(); eventOwners = new Map(); callRecords = new Map();
  replySteps.clear();
  comparisonStarts.length=0;
  let reply=null, previous=null, replyNumber=0;
  data.steps.forEach((step,i) => {
    positions.set(step.index,i+1);
    // One assistant reply can span many model calls. A follow-up inside the
    // same turn changes the input without starting a new reply.
    if(!step.accountingReset) {
      if(!previous || followsCompaction(previous,step))comparisonStarts.push(step);
      const start=step.replyStart || (previous?.turnId && step.turnId && step.turnId!==previous.turnId);
      if(start || (!reply && step.turnId)) {
        reply={number:++replyNumber,first:step,count:0};
      }
      if(reply) {
        reply.last=step;
        replySteps.set(step.index,{reply,ordinal:++reply.count,start:!!start});
      }
      previous=step;
    }
    stepsBySource.set(step.index,step);
    for (const id of step.sourceIndices || []) stepsBySource.set(id,step);
    const byId = new Map();
    for (const event of step.events) {
      eventOwners.set(event.id,step);
      byId.set(event.id,event);
    }
    for (const call of step.calls || []) {
      callRecords.set(call.id,{call,step,events:(call.eventIds || []).map(id=>byId.get(id)).filter(Boolean)});
    }
  });
  for (const [source,canonical] of Object.entries(data.stepAliases || {})) {
    const step = stepsBySource.get(Number(canonical));
    if(step) stepsBySource.set(Number(source),step);
  }
}
function stepLabel(step) {
  if(!step)return '—';
  return step.endIndex > step.index ? `#${step.index}–${step.endIndex}` : `#${step.index}`;
}
const request = index => stepsBySource.get(Number(index));
const position = step => positions.get(step.index);
const stepAt = ordinal => state.session?.steps[ordinal - 1];
const stepValue = step => `Step ${stepLabel(step)}, ${step.accountingReset ? 'counter reset' : number(step.input)+' input tokens'}`;
const selected = () => request(state.selected);
const events = r => r?.events || [];
const canonicalEvent = id => state.session?.eventAliases?.[id] ?? id;
const eventKind = e => labels[e.kind] || 'Event';
const last = () => state.session.steps.at(-1);
const latestMeasured = () => request(state.session.composition?.request) || state.session.steps.findLast(r => !r.accountingReset) || last();

function readThemeMode() {
  try {
    const stored = localStorage.getItem(themeKey);
    themeMode = themeModes.includes(stored) ? stored : 'codex';
  } catch { /* Keep the current preference in memory. */ }
}
function applyTheme() {
  const preference = themeMode === 'codex' ? appHost?.theme || hostTheme : themeMode;
  const theme = preference === 'system' ? (systemTheme.matches ? 'dark' : 'light') : preference;
  const root = document.documentElement;
  root.dataset.theme = theme;
  const palette = hostPalettes?.[theme];
  for (const role of paletteRoles) {
    const color = palette?.[role];
    if (typeof color === 'string' && /^#[a-f\d]{6}(?:[a-f\d]{2})?$/i.test(color)) root.style.setProperty('--codex-'+role, color);
    else root.style.removeProperty('--codex-'+role);
  }
  const picker = $('#theme-toggle');
  picker.value = themeMode;
  picker.title = themeMode === 'codex' ? `Following Codex · ${theme}` : `Panel theme · ${theme}`;
  $('#theme-icon').innerHTML = icon(theme);
  document.querySelector('meta[name=theme-color]').content = getComputedStyle(root).getPropertyValue('--bg').trim();
}
readThemeMode();
if(appHost?.reopened && themeModes.includes(appHost.route?.theme))themeMode=appHost.route.theme;
applyTheme();
appHost?.events.addEventListener('theme',applyTheme);
$('#theme-toggle').addEventListener('change', e => {
  themeMode = e.target.value;
  try { localStorage.setItem(themeKey, themeMode); } catch { /* Per-tab fallback. */ }
  applyTheme();
});
systemTheme.addEventListener('change', applyTheme);
window.addEventListener('storage', e => { if (e.key === themeKey || e.key === null) { readThemeMode(); applyTheme(); } },duringMount);

function interestingRequest() {
  const rises = state.session.steps.filter(r => r.delta > 0).sort((a,b) => b.delta-a.delta);
  return rises.find(r => ['skill','mcp'].every(k => events(r).some(e => e.kind === k))) || rises[0] || last();
}
function readUrl() {
  const p = routeUrl().searchParams, memo = routeMemo();
  state.baseline = p.has('pin') ? request(p.get('pin'))?.index ?? null : null;
  state.range = (p.get('range') || memo?.chartRange) === 'near' ? 'near' : 'all';
  state.view = ['activity','request'].includes(p.get('view')) ? p.get('view') : 'overview';
  const eventId = canonicalEvent(p.get('event'));
  const owner = state.view === 'request' && eventOwners.get(eventId);
  const step = owner || request(p.get('request')) || (state.view === 'overview' ? last() : interestingRequest());
  state.selected = step?.index;
  state.eventId = owner ? eventId : null;
  state.from = memo?.from === 'activity' ? 'activity' : 'overview';
  state.filter = memo?.filter || 'all';
  state.activityAnchor = memo?.activityAnchor || null;
  ActivityExplorer.readUrl(p, memo);
  if((owner || request(p.get('request'))) && (p.get('request') !== String(state.selected) || (owner && p.get('event') !== eventId))) replaceSelectionInUrl();
}
function replaceSelectionInUrl() {
  const url = routeUrl();
  url.searchParams.set('request',state.selected);
  if(state.eventId) url.searchParams.set('event',state.eventId);
  writeRoute(url,routeMemo());
}
function saveUrl(push=false) {
  const url = routeUrl();
  if (state.selected) url.searchParams.set('request',state.selected);
  url.searchParams.set('view',state.view);
  if(state.eventId) url.searchParams.set('event',state.eventId); else url.searchParams.delete('event');
  if(state.baseline!=null)url.searchParams.set('pin',state.baseline); else url.searchParams.delete('pin');
  if(state.range==='near')url.searchParams.set('range','near'); else url.searchParams.delete('range');
  const memo = {from:state.from, filter:state.filter, chartRange:state.range, activityAnchor:state.activityAnchor};
  ActivityExplorer.writeUrl(url, memo);
  writeRoute(url,memo,push);
}
function navigate(view,index=state.selected,eventId=null) {
  eventId = canonicalEvent(eventId);
  const step = eventOwners.get(eventId) || request(index);
  if(index != null && !step) return;
  cancelPlot();
  const returningToActivity=ActivityExplorer.rememberOrigin(view,eventId);
  if(state.view !== 'request' && view === 'request') state.from = state.view;
  state.selected = step?.index; state.view = view; state.eventId = eventId;
  saveUrl(true); render();
  if(!returningToActivity || !ActivityExplorer.restoreFocus())main.focus({preventScroll:true});
}
function focusToken() {
  const element = document.activeElement;
  if(!element || !main.contains(element)) return null;
  if(element.id) return '#'+CSS.escape(element.id);
  for(const name of ['data-event','data-group','data-open','data-step','data-view','data-range','data-page','data-meter-mode']) {
    if(element.hasAttribute(name)) return `[${name}="${CSS.escape(element.getAttribute(name))}"]`;
  }
  return null;
}
function priorMeasurement(r) {
  let i = position(r) - 1, prior = stepAt(i);
  while (prior?.accountingReset) prior = stepAt(--i);
  return prior;
}
function pairText(r) {
  const prior = priorMeasurement(r);
  return prior ? `${stepLabel(prior)} → ${stepLabel(r)}` : stepLabel(r);
}
function summary(r) {
  const prior = priorMeasurement(r);
  if (r.accountingReset) return `<div class="summary-line"><div><strong class="delta" data-trend="flat">Counter reset</strong><span class="delta-unit">No input measurement</span></div><div class="interval"><strong>${stepLabel(r)}</strong>${clock(r.time)}</div></div>`;
  const delta = prior ? r.input - prior.input : null;
  const trend = !prior ? 'first' : delta === 0 ? 'flat' : delta > 0 ? 'up' : 'down';
  const value = !prior ? 'First input' : delta === 0 ? 'No change' : change(delta);
  const caption = prior ? `Input vs. ${stepLabel(prior)}` : 'Start of recorded history';
  return `<div class="summary-line"><div><strong class="delta" data-trend="${trend}">${value}</strong><span class="delta-unit">${caption}</span></div>
    <div class="interval"><strong>${prior ? number(prior.input) + ' → ' : ''}${number(r.input)} input</strong><span>${pairText(r)} · ${clock(r.time)}</span>
      <span class="output-key" title="${number(r.output)} output tokens at ${stepLabel(r)}"><i aria-hidden="true"></i>Output <b>${number(r.output)}</b></span></div></div>`;
}
const categories = {
  skills: ['Skills', 'skill'], mcp: ['MCP', 'mcp-share'], tools: ['Tools', 'tools'],
  messages: ['Messages', 'messages'], other: ['Instructions', 'other-share'],
  reasoning: ['Reasoning', 'reasoning'], images: ['Images', 'images'], agents: ['Agents', 'agents'],
  unattributed: ['Unknown', 'unattributed'],
  cached: ['Cached', 'cache'], fresh: ['New', 'fresh'],
};
const typeKinds = ['skills','mcp','tools','messages','other','reasoning','images','agents','unattributed'];
const legendLimit = 6;
const modelPalette = ['accent','skill','messages','tools','mcp-share','other-share'];
const modelColors = new Map();
function modelColor(model) {
  if (!model) return 'var(--unattributed)';
  if (!modelColors.has(model)) {
    const n = modelColors.size;
    modelColors.set(model, n < modelPalette.length ? `var(--${modelPalette[n]})` : `hsl(${Math.round(n * 137.5) % 360} 45% 56%)`);
  }
  return modelColors.get(model);
}
let meterMode = 'cache';
const replyDisplayKey = 'session-inspector.show-replies';
let showReplies = appHost?.route?.showReplies ?? true;
let inspectedCompositionStep = null;
let compositionTrigger = null;
try {
  const saved = localStorage.getItem('session-inspector.meter');
  if (['type','model'].includes(saved)) meterMode = saved;
  if(appHost?.route?.showReplies==null)showReplies=localStorage.getItem(replyDisplayKey)!=='false';
} catch { /* Per-tab fallback. */ }
function breakdown(r) {
  const c = state.session.composition;
  if (!c || request(c.request) !== r || c.total !== r.input || !Array.isArray(c.parts)) return null;
  return c;
}
function typeStatus(r) {
  return r.compositionStatus || breakdown(r)?.status;
}
function scaledTypes(r) {
  return meterMode==='type' && typeStatus(r)==='scaled';
}
function typeValues(r) {
  if (Array.isArray(r.inputParts) && Array.isArray(state.session.compositionKinds)) {
    return typeKinds.map(kind => r.inputParts[state.session.compositionKinds.indexOf(kind)] ?? 0);
  }
  const parts = breakdown(r)?.parts;
  return typeKinds.map(kind => parts?.find(p => p.kind === kind)?.tokens ?? (kind === 'unattributed' ? r.input : 0));
}
function seriesValues(r) {
  if (meterMode === 'model') return [r.input];
  if (meterMode === 'cache') {
    const cached = Math.min(r.input, Math.max(0, r.cached));
    return [cached, r.input - cached];
  }
  return typeValues(r);
}
function seriesLabels(r) {
  if (meterMode === 'model') return [{label:r.model || 'Unknown model',color:modelColor(r.model)}];
  return (meterMode === 'type' ? typeKinds : ['cached','fresh']).map(kind => ({label:categories[kind][0],color:`var(--${categories[kind][1]})`}));
}
function meterSwitch(label) {
  const buttons=['cache','type','model'].map(mode=>`<button data-meter-mode="${mode}" aria-label="By ${mode}" aria-pressed="${mode===meterMode}"><span class="switch-prefix">By </span>${mode}</button>`).join('');
  return `<div class="capacity-switch" role="group" aria-label="${label}">${buttons}</div>`;
}
function meterSeries(r) {
  if(!r || r.accountingReset || !Number.isFinite(r.input))return [];
  if(meterMode==='type' && !['estimated','scaled'].includes(typeStatus(r)))
    return [{label:'Unknown',color:'var(--unattributed)',value:r.input}];
  if(meterMode==='cache' && !Number.isFinite(r.cached))
    return [{label:'Cache split unknown',color:'var(--unattributed)',value:r.input}];
  const values=seriesValues(r);
  return seriesLabels(r).map((series,i)=>({...series,value:values[i],estimated:meterMode==='type'}))
    .filter(s=>meterMode!=='type' || s.value>0);
}
function meterBar(r,cap,series,scale=cap,label='') {
  const known=Number.isFinite(cap) && cap>0;
  const reference=!known && scale>0;
  const description=[label,number(r.input)+(known?' of '+number(cap)+' tokens':' tokens. Window size unavailable'),
    reference?'Shared scale '+number(scale)+' tokens':'',scaledTypes(r)?'Type estimates scaled to measured input':'',
    ...series.map(s=>s.label+' '+(s.estimated?'≈':'')+number(s.value))].filter(Boolean).join(' · ');
  const width=known && scale>cap ? ` style="width:${100*cap/scale}%"`:'';
  const extent=known?cap:scale;
  const used=extent>0 && r.input>0?Math.min(1,r.input/extent):0;
  const segments=series.filter(s=>s.value>0 && used>0).map(s=>
    `<span title="${html(s.label)} · ${s.estimated?'≈':''}${number(s.value)} tokens" style="--swatch:${s.color};width:${100*used*s.value/r.input}%"></span>`).join('');
  return `<div class="meter" role="img" aria-label="${html(description)}" data-state="${known?'measured':reference?'reference':'unavailable'}"${width}>${segments}</div>`;
}
function sessionUncachedInput() {
  let total = 0;
  for (const step of state.session.steps) {
    if (step.accountingReset) continue;
    if (!Number.isFinite(step.input) || !Number.isFinite(step.cached)) return null;
    total += Math.max(0, step.input - step.cached);
  }
  return total;
}
// Keep the chart's category order, even when the six largest shares change.
function compactLegend(series, id) {
  if(meterMode!=='type' || series.length<=legendLimit)return {items:series,more:''};
  const largest=new Set([...series].sort((a,b)=>b.value-a.value).slice(0,legendLimit));
  const hidden=series.filter(s=>!largest.has(s)).map(s=>s.label).join(', ');
  const more=`<button id="${id}" class="legend-more" aria-haspopup="dialog" aria-controls="composition-dialog"
    title="${html(hidden)} · Open input breakdown" aria-label="More categories including ${html(hidden)}. Open input breakdown">More ›</button>`;
  return {items:series.filter(s=>largest.has(s)),more};
}
function seriesLegend(r, series = meterSeries(r), id='plot-more') {
  if (meterMode === 'type' && !['estimated','scaled'].includes(typeStatus(r))) {
    return `<span class="unknown-series" style="--swatch:var(--unattributed)"><i aria-hidden="true"></i>Unknown ${short(r.input)} · Type breakdown unavailable</span>`;
  }
  const {items,more}=compactLegend(series,id);
  const legend = items.map(({label,color,value,estimated}) => {
    const tip = `${label} · ${number(value)}${estimated ? ' estimated' : ''} tokens`;
    return `<span style="--swatch:${color}" title="${html(tip)}"><i aria-hidden="true"></i><span class="series-label">${html(label)}</span> ${estimated ? '≈' : ''}${short(value)}</span>`;
  }).join('');
  return scaledTypes(r) ? legend+'<span title="Type estimates scaled to measured input. Unknown cannot be calculated.">Scaled to fit</span>' : legend+more;
}
function paintCapacity() {
  const panel = main.querySelector('.capacity-panel');
  if (!panel) return;
  const r = latestMeasured(), cap = r.window ?? state.session.window;
  panel.dataset.capacityMode = meterMode;
  for (const b of panel.querySelectorAll('[data-meter-mode]')) b.setAttribute('aria-pressed', String(b.dataset.meterMode === meterMode));
  const series = meterSeries(r);
  panel.querySelector('.meter').outerHTML = meterBar(r,cap,series);
  const legend = meterMode === 'cache' && series.length === 2
    ? [series[0], {...series[1], label:'New (session)', value:sessionUncachedInput()}]
    : series;
  panel.querySelector('.meter-legend').innerHTML = seriesLegend(r,legend,'capacity-more');
  const note = panel.querySelector('#capacity-note');
  note.hidden = meterMode === 'cache';
  if (meterMode === 'model') note.textContent = 'Session usage by model ›';
  else if (scaledTypes(r)) note.textContent = 'Why scaled?';
  else note.textContent = typeStatus(r) === 'estimated' ? 'Estimates · How counted' : 'Limited breakdown · Details';
  panel.querySelector('.cache-note').hidden = meterMode !== 'cache';
}
function capacity() {
  const r = latestMeasured(), cap = r.window ?? state.session.window;
  return `<section class="panel capacity-panel" data-canvas-part="context" data-capacity-mode="${meterMode}"><div class="section-head"><h2>Context window</h2>
    ${meterSwitch('Breakdown for context window and input history')}</div>
    <div class="metric-line"><strong class="window-value">${cap > 0 ? Math.round(r.input / cap * 100) : '—'}<small>%</small></strong><span class="window-num" title="${number(r.input)} / ${number(cap)} tokens">${short(r.input)} / ${short(cap)} tokens</span></div>
    <div class="meter" role="img"></div><div class="meter-legend"></div>
    <div class="meter-details"><span class="cache-note">Measured input</span><button id="capacity-note" aria-haspopup="dialog" hidden></button><button class="capacity-source" data-open="${r.index}">Latest ${stepLabel(r)} ›</button></div></section>`;
}
const toolPercent = new Intl.NumberFormat('en-US',{style:'percent',maximumFractionDigits:1});
function compositionRow(label,amount,children='',path='') {
  const cells = `<span class="part-name">${label}</span><span class="part-amount">${amount}</span>`;
  if (!children) return `<div class="part-row">${cells}</div>`;
  return `<details data-part-path="${html(path)}"><summary class="part-row">${cells}</summary>${children}</details>`;
}
function definitionRows(nodes,path=[]) {
  if (!Array.isArray(nodes) || !nodes.length) return '';
  const seen = new Map();
  const rows = nodes.map(node => {
    const name = node.name, occurrence = seen.get(name) || 0;
    seen.set(name,occurrence+1);
    const key = [...path,name,occurrence];
    return `<li>${compositionRow(`<bdi>${html(name)}</bdi>`,`≈ ${number(node.tokens)}`,
      definitionRows(node.children,key),JSON.stringify(key))}</li>`;
  });
  return `<ul class="definition-list">${rows.join('')}</ul>`;
}
function toolDetails(tools,scaled) {
  const total = tools.definitions + tools.calls + tools.results;
  const catalog = state.session.definitionCatalogs?.[tools.catalog];
  const rows = [['Definitions',tools.definitions],['Calls',tools.calls],['Results',tools.results]].map(([label,tokens]) => {
    const share = total ? toolPercent.format(tokens/total) : '—';
    const amount = `≈ ${number(tokens)}<span class="tool-share">${share}</span>`;
    return `<li>${compositionRow(label,amount,label==='Definitions' ? definitionRows(catalog) : '','definitions')}</li>`;
  });
  return `<div class="tool-details">
    ${scaled ? `<p>Estimates before scaling · ≈ ${number(total)} Tools tokens</p>` : ''}
    <ul aria-label="Estimated tokens and share of Tools">${rows.join('')}</ul>
    ${tools.encryptedEstimates>0 ? '<p>Calls include an estimate for encrypted arguments based on model output minus reasoning tokens.</p>' : ''}
    ${tools.encryptedUnknown>0 ? '<p>Some encrypted arguments could not be counted.</p>' : ''}
  </div>`;
}
const sourceOrigins = {recorded:'Recorded path',matched:'Text matches file',unverified:'Unverified path',unmatched:'No matching local file'};
const comparisonIcon = `<svg aria-hidden="true" width="14" height="17" viewBox="0 0 16 19" fill="none" stroke-width="1.5" stroke-linecap="round">
  <rect x="2" y="1.5" width="12" height="16" rx="2" stroke="currentColor"/><path d="M5.5 6.5h5M8 4v5" stroke="var(--diff-plus)"/><path d="M5.5 13h5" stroke="var(--diff-minus)"/></svg>`;
function recordedVersions(step) {
  if(!step)return [];
  const versions=new Map(), seen=new Set();
  for(const s of state.session.steps) {
    if(!seen.has(s.sourceIndex)) {
      seen.add(s.sourceIndex);
      const sources=state.session.inputSources?.[s.sourceIndex] || [];
      for(const row of sources) {
        for(const entry of row.versions || []) {
          if(Number.isInteger(entry.version) && entry.historyId)versions.set(entry.version,entry);
        }
      }
    }
    if(s===step)break;
  }
  return [...versions.values()].sort((a,b)=>a.version-b.version);
}
function versionList(source,step) {
  const available=recordedVersions(step);
  const rows=source.versions.filter(v=>Number.isInteger(v.version)).sort((a,b)=>b.version-a.version).map(v=>{
    const title=`Version ${number(v.version)}`, fullTitle=html(source.name+' · '+title);
    const label=v.historyId ? `<button class="source-link" data-source-id="${html(v.historyId)}" data-source-kind="history" data-source-title="${fullTitle}">${title}</button>` : `<span>${title}</span>`;
    const steps=(v.steps || []).filter(Number.isInteger).map(id=>'#'+id);
    let hint=steps.length ? 'Seen at '+steps.join(', ') : 'Step unavailable';
    if(Number.isInteger(v.firstStep) && v.firstStep<v.steps?.[0]) {
      hint=`First seen at #${v.firstStep} · After compaction at ${steps.join(', ')}`;
      steps.unshift('#'+v.firstStep);
    }
    const current=v.current ? '<small class="version-current" title="Current at this step">Current</small>' : '';
    const prev=available.findLast(entry=>entry.version<v.version);
    const compareTitle=prev ? `Compare v${prev.version} → v${v.version}` : '';
    const compare=prev && v.historyId ? `<button class="version-compare" data-source-id="${html('diff:'+prev.historyId+':'+v.historyId)}" data-source-kind="diff" data-from="${prev.version}" data-to="${v.version}" title="${compareTitle}" aria-label="${compareTitle}">${comparisonIcon}</button>` : '';
    return `<li class="version-row"${v.current?' aria-current="true"':''}><div class="version-meta">${label}
      <small class="version-steps" title="${hint}" aria-label="${hint}">${steps.join(', ') || '—'}</small>${current}</div>
      ${compare}<span class="part-amount">≈ ${number(v.tokens)}</span></li>`;
  });
  return `<ul class="version-list">${rows.join('')}</ul>`;
}
function sourceRow(source,step) {
  const name=html(source.name || source.path || 'Unknown source');
  const count=Number.isFinite(source.tokens) ? `≈ ${number(source.tokens)}` : '<span title="Token count unavailable">—</span>';
  if(source.versions?.length) {
    const total=`<span title="Estimated tokens in the recorded history at this step, including repeats.">${count}</span>`;
    return `<li>${compositionRow(name,total,versionList(source,step),source.category+'/'+source.name)}</li>`;
  }
  const label=source.path && source.fileId
    ? `<button class="source-link" data-source-id="${html(source.fileId)}" title="View current file contents">${name}</button>`
    : `<span>${name}</span>`;
  const path=source.path ? `<bdi class="source-path">${html(source.path)}</bdi>` : '';
  const notes=[];
  if(Object.hasOwn(sourceOrigins,source.origin))notes.push(sourceOrigins[source.origin]);
  if(source.path && !source.fileId && source.origin==='recorded')notes.push('Preview unavailable');
  if(source.count>1)notes.push(`${number(source.count)} ${source.group==='reads'?'reads':'occurrences'}`);
  return `<li class="source-row"><div class="source-info">${label}${path}
    ${notes.length ? `<small>${notes.join(' · ')}</small>` : ''}</div><span class="part-amount">${count}</span></li>`;
}
function sourceDetails(r,kind,scaled) {
  const sources=state.session.inputSources?.[r.sourceIndex]?.filter(source=>source.category===kind);
  if(!sources?.length)return '';
  const list=rows=>`<ul class="source-list">${rows.map(source=>sourceRow(source,r)).join('')}</ul>`;
  let contents;
  if(kind==='skills') {
    const groups=[['catalog','Skill catalog'],['injected','Included skill text'],['reads','File reads']];
    const rows=groups.map(([group,label])=>{
      const entries=sources.filter(source=>source.group===group);
      if(!entries.length)return '';
      const known=entries.filter(source=>Number.isFinite(source.tokens));
      const amount=known.length ? `≈ ${number(known.reduce((sum,source)=>sum+source.tokens,0))}` : '—';
      return `<li>${compositionRow(label,amount,list(entries),kind+'/'+group)}</li>`;
    });
    contents=`<ul>${rows.join('')}</ul>`;
  } else {
    contents=list(sources);
  }
  return `<div class="source-details" style="--swatch:var(--${categories[kind][1]})">${scaled?'<p>Estimates before scaling.</p>':''}${contents}</div>`;
}
function updateComposition(markup) {
  const dialog = $('#composition-dialog'), details = $('#composition-details');
  const scroll = dialog.open ? dialog.scrollTop : 0;
  const focus = document.activeElement.closest('details')?.dataset.partPath;
  const file = document.activeElement.dataset.sourceId;
  const image = document.activeElement.dataset.imageKey;
  const side = document.activeElement.dataset.reading;
  const open = new Map();
  if (dialog.open) {
    for (const el of details.querySelectorAll('details[open]')) {
      open.set(el.dataset.partPath,el.querySelector('.estimate-details ul')?.scrollTop);
    }
  }
  const thumbnails=new Map([...details.querySelectorAll('[data-image-key]')].map(el=>[el.dataset.imageKey,el]));
  imageObserver.disconnect();
  details.innerHTML = markup;
  for(const el of details.querySelectorAll('[data-image-key]')){
    const previous=thumbnails.get(el.dataset.imageKey);
    if(previous)el.replaceWith(previous);
    imageObserver.observe(previous || el);
  }
  let nextFocus;
  for (const el of details.querySelectorAll('details')) {
    if (open.has(el.dataset.partPath)) {
      el.open=true;
      const list=el.querySelector('.estimate-details ul');
      if(list)list.scrollTop=open.get(el.dataset.partPath);
    }
    if (focus===el.dataset.partPath) {
      nextFocus=(image && el.querySelector(`[data-image-key="${CSS.escape(image)}"]`)) ||
        (file && el.querySelector(`[data-source-id="${CSS.escape(file)}"]`)) || el.querySelector('summary');
    }
  }
  if (focus) (nextFocus || details.querySelector('summary') || $('#close-composition')).focus({preventScroll:true});
  if(side)details.querySelector(`[data-reading="${side}"]`)?.focus({preventScroll:true});
  dialog.scrollTop=scroll;
}
function readingSwitch(r) {
  if(compositionTrigger!=='step-more')return '';
  const before=selected(), after=nextMeasurement(before);
  if(!after)return '';
  return `<div class="range-switch reading-switch" role="group" aria-label="Input to inspect">
    <button data-reading="${before.index}" aria-pressed="${r===before}">Before ${stepLabel(before)}</button>
    <button data-reading="${after.index}" aria-pressed="${r===after}">After ${stepLabel(after)}</button></div>`;
}
function imageGroup(step,images,label,delta) {
  const common=images.every(item=>item.source===images[0].source) ? images[0].source : '';
  const amount=delta ? '≈ '+change(delta)+' tokens' : 'No separate estimate';
  const tiles=images.map(({id,source,width,height},i)=>{
    const title=images.length>1 ? `${source} · ${i+1} of ${images.length}` : source;
    const key=`${step.index}-${i}-${id}`;
    const caption=width && height ? `${width} × ${height}` : '';
    return `<button class="image-tile" ${id?'aria-busy="true"':'disabled'} aria-haspopup="dialog" aria-controls="image-dialog"
      ${id?`data-image-id="${html(id)}" data-image-key="${html(key)}"`:''}
      data-title="${html(title)}" data-info="${html(label+' · '+amount+(images.length>1 && delta?' for '+images.length+' images':''))}"
      aria-label="${id?'Open image':'Unavailable image'} ${i+1} of ${images.length} from ${html(source)} at ${html(label)}">
      <span class="image-thumb"><span>${id?'Loading…':'Unavailable'}</span><img hidden alt="" decoding="async"></span>
      ${!common?`<span class="image-source">${html(source)}</span>`:''}
      <span class="image-size">${html(caption)}</span></button>`;
  });
  return `<li class="image-group">${compositionRow(html([label,common].filter(Boolean).join(' · ')),amount)}
    <div class="image-grid">${tiles.join('')}</div></li>`;
}
function estimateDetails(r,kind) {
  const methods={
    reasoning:'Estimated from recorded reasoning output in earlier responses. Each response counts from the next input until compaction.',
    images:'Estimates use unexplained input growth. Images received together share one estimate per step.',
    agents:'Estimated from unexplained growth when encrypted subagent messages arrive. Readable message text is already counted under Messages.',
  };
  if(!methods[kind])return '';
  const note=kind==='agents' ? ' The estimate excludes recorded reasoning and allows for routine per-step overhead.' : '';
  const col=state.session.compositionKinds.indexOf(kind);
  const rows=[];
  for(let step=r;step;){
    const previous=priorMeasurement(step);
    const start=!previous || followsCompaction(previous,step);
    const difference=step.inputParts[col]-(start?0:previous.inputParts[col]);
    const images=kind==='images' && state.session.imageSources?.[step.index];
    if(difference || images?.length){
      const label=start && step.compositionEvidence?.inheritedHistory ? 'Inherited at '+stepLabel(step) : stepLabel(step);
      rows.push(images?.length ? imageGroup(step,images,label,difference) :
        `<li>${compositionRow(label,'≈ '+change(difference))}</li>`);
    }
    if(start)break;
    step=previous;
  }
  if(kind==='images' && rows.length)return `<div class="source-details image-details" style="--swatch:var(--images)">
    <p>${methods.images}</p><ul aria-label="Images by input step">${rows.join('')}</ul></div>`;
  return `<div class="source-details estimate-details" style="--swatch:var(--${categories[kind][1]})">
    <p>${methods[kind]}${note}</p>
    ${rows.length?`<p>Changes to the estimate by input step</p><ul tabindex="0" aria-label="${categories[kind][0]} changes by input step">${rows.join('')}</ul>`:''}</div>`;
}
function compositionDetails() {
  if(sourcePreview || $('#image-dialog').open)return;
  const r = inspectedCompositionStep == null ? latestMeasured() : request(inspectedCompositionStep);
  const details = $('#composition-details');
  $('#composition-title').textContent = meterMode === 'model' ? 'Session usage by model' : 'Input by type';
  if(!r) { details.textContent='Awaiting the first measured step.';return; }
  if (meterMode === 'model') {
    const seen = new Set(), totals = new Map();
    for (const q of state.session.steps) {
      const key = q.usageKey ?? q.index;
      if (q.accountingReset || seen.has(key)) continue;
      seen.add(key);
      const model = q.model || 'Unknown model';
      const entry = totals.get(model) || {input:0,output:0,count:0};
      entry.input += q.input; entry.output += q.output; entry.count++;
      totals.set(model,entry);
    }
    details.innerHTML = `<p class="evidence-desc">Latest input · ${stepLabel(r)} · ${html(r.model || 'Unknown model')} · ${number(r.input)} tokens</p><table class="model-totals"><thead><tr><th>Model</th><th>Steps</th><th>Input</th><th>Output</th></tr></thead><tbody>${[...totals].sort((a,b) => b[1].input-a[1].input).map(([m,t]) => `<tr><th scope="row">${html(m)}</th><td>${number(t.count)}</td><td>${number(t.input)}</td><td>${number(t.output)}</td></tr>`).join('')}</tbody></table>`;
    return;
  }
  const c = breakdown(r);
  const status = typeStatus(r), evidence = r.compositionEvidence ?? c?.evidence;
  const values = typeValues(r), unknown = values.at(-1), attributed = r.input - unknown;
  const scope = inspectedCompositionStep == null ? 'Latest step' : 'Step';
  if (status === 'accounting-reset' || r.accountingReset) {
    details.innerHTML = `${readingSwitch(r)}<p class="composition-step">${scope} ${stepLabel(r)} · Counter reset</p><p class="evidence-desc">This step has no input measurement.</p>`;
    return;
  }
  const scaled = status === 'scaled';
  const method = state.session.tokenizer === 'o200k_base' ? 'Text estimates use the local o200k_base tokenizer.'
    : state.session.tokenizer === 'utf8-fallback' ? 'Tokenizer unavailable. The fallback estimates one token per four UTF-8 bytes.'
    : 'Text estimates use four UTF-8 bytes per token.';
  const history = evidence?.incompleteHistory ? 'Some parent history could not be restored. The breakdown may omit inherited text.'
    : evidence?.inheritedHistory ? 'Includes parent history up to the fork.' : '';
  let explanation;
  if (status === 'estimated') {
    explanation = (unknown ? `${number(r.input)} measured − ${number(attributed)} estimated = ${number(unknown)} Unknown. ` : '') +
      `${method} Instructions include system and project instructions and environment context.`;
    if(evidence?.mixedImageAgentSteps)explanation+=' When new images and encrypted agent messages arrive together, their combined unexplained growth stays in Unknown.';
    if(evidence?.estimatesCapped)explanation+=' The estimates for retained reasoning, images and agents were limited to the remaining measured input.';
  } else if (scaled) {
    const estimate = evidence?.visibleEstimate;
    const difference = Number.isFinite(estimate) ? `The estimate of ${number(estimate)} exceeds the measured input by ${number(estimate-r.input)} tokens.` : 'The estimate exceeds the measured input.';
    explanation = `${difference} The bars preserve the estimated proportions. Unknown cannot be calculated. ${method}`;
  } else if (status === 'compaction-input-unknown') {
    explanation = 'The log records the size of this compaction input, but does not identify which text it contained. Its full input falls under Unknown.';
  } else if (status === 'transcript-exceeds-input') {
    const estimate = Number.isFinite(evidence?.visibleEstimate) ? ` (${number(evidence.visibleEstimate)} tokens)` : '';
    explanation = `The estimate for the logged text${estimate} exceeds the ${number(r.input)} measured tokens. The log does not identify which text the model received, so the full input falls under Unknown.`;
  } else {
    explanation = 'The log provides the total input for this step without a usable breakdown by type.';
  }
  const observed = (scaled || status === 'estimated' || status === 'transcript-exceeds-input') && evidence
    ? [['toolDefinitions','tool definition','tool definitions'],['imageBlocks','image block','image blocks'],['opaqueItems','item with encrypted content','items with encrypted content']]
        .filter(([key]) => evidence[key] > 0 && !(key==='toolDefinitions' && r.toolsBreakdown))
        .map(([key,one,many]) => `${number(evidence[key])} ${evidence[key] === 1 ? one : many}`)
    : [];
  const raw = scaled && evidence?.rawParts;
  const fields = typeKinds.map((kind,i) => {
    if (!values[i] || (kind!=='unattributed' && !scaled && status!=='estimated')) return '';
    const original = raw && raw[state.session.compositionKinds.indexOf(kind)];
    const prefix = Number.isFinite(original) ? `≈ ${number(original)} → ` : '';
    const label = `<i style="--swatch:var(--${categories[kind][1]})" aria-hidden="true"></i>${categories[kind][0]}`;
    const amount = `${prefix}${scaled || status==='estimated' ? '≈ ' : ''}${number(values[i])}`;
    let children='';
    if(kind==='tools' && r.toolsBreakdown)children=toolDetails(r.toolsBreakdown,scaled);
    if(kind==='skills' || kind==='other')children=sourceDetails(r,kind,scaled);
    if(['reasoning','images','agents'].includes(kind))children=estimateDetails(r,kind);
    return `<li>${compositionRow(label,amount,children,kind)}</li>`;
  }).join('');
  updateComposition(`${readingSwitch(r)}<p class="composition-step">${scope} ${stepLabel(r)} · ${number(r.input)} measured input tokens</p>
    ${history ? `<p class="evidence-desc">${history}</p>` : ''}
    ${raw ? '<h3 class="composition-heading">Original estimate → Scaled estimate</h3>' : ''}
    <ul class="composition-values">${fields}</ul>
    <h3 class="composition-heading">${scaled ? 'Why scaled?' : unknown ? 'Why Unknown?' : 'How counted'}</h3><p class="evidence-desc">${explanation}</p>
    ${observed.length ? `<h3 class="composition-heading">Without individual measurements</h3><p class="evidence-desc">${observed.join(' · ')}. The log does not report separate input costs for these items.</p>` : ''}`);
}
function historyChart(r) {
  return `<section class="panel history-panel" data-canvas-part="chart"><div class="section-head"><div class="history-heading"><h2>Input by step</h2>
    <label class="reply-display"><input type="checkbox" id="show-replies" title="Show reply boundaries on chart" aria-label="Show reply boundaries on chart" aria-controls="plot" ${showReplies?'checked':''}><small id="reply-position" hidden></small></label>
    <button id="step-breakdown" aria-haspopup="dialog" hidden>Breakdown ›</button></div>
    <div class="history-actions"><button class="icon" id="pin-step" aria-controls="plot" aria-label="Pin step as A">${icon('pin')}</button><div class="range-switch" aria-label="Chart range">
    <button data-range="near" title="Zoom around the selected step. Double-click or double-tap the chart, or focus it and press Enter." aria-pressed="${state.range==='near'}">Nearby</button><button data-range="all" title="Show the full session. Press Escape on the chart." aria-pressed="${state.range==='all'}">All</button></div></div></div>${summary(r)}
    <div id="plot-legend" class="plot-legend" aria-label="Selected step breakdown"></div>
    <div class="history-graph"><svg id="plot" role="slider" tabindex="0" aria-orientation="horizontal" aria-label="Input and output token history" aria-keyshortcuts="ArrowLeft ArrowRight Home End Enter Escape"></svg>
    <div class="scrub">
    <button class="icon jump" id="jump-first" aria-label="First step" title="First step · Home">${icon('first')}</button>
    <button class="icon jump" id="jump-last" aria-label="Latest step" title="Follow latest step · End">${icon('last')}</button>
    <button class="icon" data-step="-1" aria-label="Previous step" title="Previous step · Hold to rewind" ${position(r)===1?'disabled':''}>‹</button>
    <button class="icon" data-step="1" aria-label="Next step" title="Next step · Hold to advance and follow the latest step" ${r===last()?'disabled':''}>›</button></div></div></section>`;
}
function historyBands(rows, x, y, base) {
  const xy = (a,b) => `${a.toFixed(2)},${b.toFixed(2)}`;
  function band(upper, lower, label, color) {
    return `<path class="area-band" fill="${color}" d="M${upper.join(' L')} L${lower.join(' L')} Z"><title>${html(label)}</title></path>`;
  }
  if(meterMode==='cache'){
    const upper=rows.map(q=>xy(x(q),y(q.input)));
    const cached=rows.map(q=>xy(x(q),y(seriesValues(q)[0])));
    return band(cached,[xy(x(rows.at(-1)),base),xy(x(rows[0]),base)],'Cached','url(#cache-fade)')+
      band(upper,cached.slice().reverse(),'New','var(--fresh)');
  }
  if (meterMode === 'model') {
    let model = rows[0].model, start = x(rows[0]), line = [], result = '';
    for (let i=0; i<rows.length; i++) {
      const q = rows[i];
      if (q.model !== model) {
        const previous = rows[i-1];
        const edge = (x(previous)+x(q))/2;
        const boundary = xy(edge, y((previous.input+q.input)/2));
        line.push(boundary);
        result += band(line,[xy(edge,base),xy(start,base)],model || 'Unknown model',modelColor(model));
        model=q.model; start=edge; line=[boundary];
      }
      line.push(xy(x(q),y(q.input)));
    }
    return result + band(line,[xy(x(rows.at(-1)),base),xy(start,base)],model || 'Unknown model',modelColor(model));
  }
  const values = rows.map(seriesValues), cumulative = new Array(rows.length).fill(0);
  return seriesLabels(rows[0]).map(({label,color}, k) => {
    if (!values.some(parts => parts[k]>0)) return '';
    const lower = [], upper = [];
    rows.forEach((q,i) => {
      const horizontal=x(q);
      lower.push(xy(horizontal,y(cumulative[i])));
      cumulative[i]+=values[i][k];
      upper.push(xy(horizontal,y(cumulative[i])));
    });
    return band(upper,lower.reverse(),label,color);
  }).join('');
}
function compactionGuide(r) {
  const limits = state.session.compactionLimits || [];
  const inTurn = limits.filter(limit => r.turnId && limit.turnId === r.turnId &&
    (!r.model || !limit.model || r.model === limit.model));
  const recorded = inTurn.findLast(limit => Date.parse(limit.time) <= Date.parse(r.time));
  const limit = recorded || inTurn[0] || limits.findLast(item => r.model && item.model === r.model);
  if (Number.isSafeInteger(limit?.tokens) && limit.tokens > 0) {
    return recorded
      ? {tokens:limit.tokens, source:'recorded', label:'Auto-compact limit', detail:'Codex checks total token usage against this limit. The curve shows input tokens.'}
      : {tokens:limit.tokens, source:'reference', label:'Compaction reference', detail:'Recorded auto-compaction limit used as a reference. The log does not give the limit at this step.'};
  }
  const observed = state.session.steps.filter(step => step.compositionStatus === 'compaction-input-unknown' && step.input > 0);
  const event = observed.findLast(step => step.index <= r.index) || observed[0];
  if (event) return {tokens:event.input, source:'observed', label:'Compaction '+stepLabel(event),
    detail:'Measured input of the compaction request at step '+stepLabel(event)+'. The trigger threshold is unavailable.'};
  return null;
}
function replyMarkers(rows,selectedReply,x,top,base) {
  const marks=[];
  let left=x(rows[0]),right=x(rows.at(-1));
  for(let i=1;i<rows.length;i++) {
    const step=rows[i], info=replySteps.get(step.index);
    if(!info?.start && !step.userMessage)continue;
    const edge=(x(rows[i-1])+x(step))/2;
    const starts=info?.start;
    const opens=starts && info.reply===selectedReply;
    const closes=starts && replySteps.get(rows[i-1].index)?.reply===selectedReply;
    if(opens)left=edge;
    if(closes)right=edge;
    const title=starts?`Reply ${info.reply.number} starts at ${stepLabel(step)} · ${info.reply.count} ${info.reply.count===1?'step':'steps'}`:
      `User message before ${stepLabel(step)}`;
    marks.push({edge,index:step.index,starts,active:opens || closes,title});
  }
  if(!marks.length)return '';
  let layer=selectedReply && (left>x(rows[0]) || right<x(rows.at(-1)))?
    `<rect class="reply-span" x="${left}" y="${top}" width="${right-left}" height="${base-top}"/>`:'';
  let lastLine=-Infinity;
  for(const mark of marks) {
    // Closely spaced full-height lines can obscure the trace on long histories.
    const full=mark.starts && (mark.active || mark.edge-lastLine>=5);
    if(full)lastLine=mark.edge;
    const bottom=full?base:Math.min(base,top+(mark.starts?10:6));
    layer+=`<g class="reply-mark"><title>${html(mark.title)}</title>
      <path d="M${mark.edge} ${top}V${bottom}" stroke="transparent" stroke-width="7"/>
      <line class="${mark.starts?'reply-boundary':'reply-followup'}${mark.active?' active':''}" data-step="${mark.index}" x1="${mark.edge}" x2="${mark.edge}" y1="${top}" y2="${bottom}"/></g>`;
  }
  return `<g data-chart-layer="reply-boundaries">${layer}</g>`;
}
function baselineStep() {
  const saved = state.baseline == null ? null : request(state.baseline);
  if(saved && !saved.accountingReset)return saved;
  const current=position(selected());
  return comparisonStarts.findLast(step=>position(step)<=current);
}
function updatePlotControls(r, a) {
  $('#jump-first').disabled = position(r) === 1;
  $('#jump-last').disabled = r === last();
  const pin = $('#pin-step');
  pin.disabled = !!r.accountingReset;
  const reset = a === r && state.baseline != null;
  pin.dataset.active = String(state.baseline != null && a != null);
  const title = pin.disabled ? 'Cannot pin a step without input' :
    reset ? 'Unpin A and resume automatic comparison' : 'Pin '+stepLabel(r)+' as A';
  pin.title = title + (a ? ' · A is '+stepLabel(a)+' ('+number(a.input)+' input)' : '');
  pin.setAttribute('aria-label',pin.title);
}
function comparisonLayer({r,a,guide,x,y,x0,x1,y0,base,w,fullHeight,first,end}) {
  if (!a || r.accountingReset) return '';
  const sx=x(r), sy=y(r.input), ay=y(a.input);
  const delta = r.input-a.input, percent = r.window>0 ? Math.round(100*r.input/r.window)+'%' : '—';
  const limit = guide && guide.tokens-r.input;
  const labelWidth=Math.min(38,w-x1-16);
  const amount=n=>short(labelWidth<38 && Math.abs(n)>=100000 ? Math.round(n/1000)*1000 : n);
  const signed = n => (n>0?'+':n<0?'−':'')+amount(Math.abs(n));
  const vertical = (from,to,offset,kind) => {
    const cx=x1+offset;
    return `<path class="measure-bracket ${kind}" d="M${cx-2} ${from}h4 M${cx} ${from}V${to} M${cx-2} ${to}h4"/>`;
  };
  const labels = [];
  let layer = '';
  const anchorInfo = 'A '+stepLabel(a)+' · '+number(a.input)+' input';
  const offLeft=position(a)<first, offRight=position(a)>end;
  const ax=offLeft?x0:offRight?x1:x(a);
  const equal=a===r;
  const overlap=guide && (ay-sy)*(y(guide.tokens)-sy)>0;
  // Share one track when the intervals point in opposite directions.
  const guideTrack=overlap ? 4 : 10, aTrack=10;
  if (guide) {
    const gy=y(guide.tokens);
    layer+=vertical(gy,sy,guideTrack,'budget');
    labels.push({kind:'budget',at:(gy+sy)/2,value:(guide.source==='recorded'?'':'≈')+amount(limit),
      title:guide.label+' − input = '+number(limit)+' tokens. '+guide.detail});
  }
  if (!equal) {
    layer+=`<path class="measure-rule anchor" d="M${ax} ${ay}H${x1+aTrack}"/>`;
    layer+=vertical(ay,sy,aTrack,'anchor');
  }
  layer+=`<path class="measure-rule current" d="M${sx} ${sy}H${x1+13}"/>`;
  labels.push({kind:'current',at:sy,value:percent,title:r.window>0 ?
    number(r.input)+' / '+number(r.window)+' context tokens' : 'Context window unavailable for this step'});
  labels.push({kind:'anchor',at:(ay+sy)/2,value:signed(delta),title:anchorInfo+' · Selected input minus A = '+change(delta)+' tokens'});

  // Keep the label order independent of the time order of the two steps.
  const top=9, bottom=Math.min(base+3,fullHeight-66);
  const gap=Math.min(18,(bottom-top)/Math.max(1,labels.length-1));
  labels.sort((u,v)=>u.at-v.at);
  const center=labels.findIndex(l=>l.kind==='current');
  labels[center].cy=Math.max(top+center*gap,Math.min(bottom-(labels.length-1-center)*gap,sy));
  for(let i=center-1;i>=0;i--)
    labels[i].cy=Math.max(top+i*gap,Math.min(labels[i+1].cy-gap,labels[i].at));
  for(let i=center+1;i<labels.length;i++)
    labels[i].cy=Math.min(bottom-(labels.length-1-i)*gap,Math.max(labels[i-1].cy+gap,labels[i].at));
  for(const {kind,at,cy,value,title} of labels) {
    const cx=w-2-labelWidth/2;
    const bg=kind==='current' ? `<rect x="${w-2-labelWidth}" y="${cy-8}" width="${labelWidth}" height="16" rx="4"/>`:'';
    const offset=kind==='budget'?guideTrack:kind==='anchor'?aTrack:10;
    const connector=Math.abs(cy-at)>4 && !(kind==='anchor' && !delta) ? `<path class="leader" d="M${x1+offset} ${at}H${x1+10}L${w-2-labelWidth} ${cy}"/>`:'';
    layer+=`<g class="measurement ${kind}"><title>${html(title)}</title>${connector}${bg}<text x="${cx}" y="${cy+3.4}" text-anchor="middle">${value}</text></g>`;
  }
  const dot = offLeft||offRight ? '' : `<circle cx="${ax}" cy="${ay}" r="${equal?6.6:3.6}"/>`;
  const letter = offLeft ? '‹ A' : offRight ? 'A ›' : 'A';
  const tx=Math.max(x0+10,Math.min(x1-10,ax));
  const above=ay-y0>15 && !(guide && tx<x0+165 && Math.abs(ay-11-(y(guide.tokens)+(y(guide.tokens)-y0>=13?-4:12)))<11);
  const ty=above ? ay-11 : Math.min(base-3,ay+13);
  layer+=`<g class="anchor-dot"><title>${anchorInfo}</title>${dot}<text x="${tx}" y="${ty+3}" text-anchor="middle">${letter}</text></g>`;
  return `<g data-chart-layer="comparison">${layer}</g>`;
}
function drawPlot() {
  const svg = $('#plot');
  if(!svg || !selected()) return;
  const r=selected(), rs=state.session.steps, a=baselineStep();
  updatePlotControls(r,a);
  const legend=$('#plot-legend');
  legend.dataset.mode=meterMode;
  const box=svg.getBoundingClientRect();
  const w=box.width, fullHeight=box.height;
  if(w<80 || fullHeight<42)return;
  const stripHeight=Math.min(48,Math.max(26,fullHeight*.16));
  const h=fullHeight-stripHeight-4;
  svg.dataset.mode=meterMode;
  // Labels use the panel padding. Keep the plot and output aligned with both button columns.
  const x0=38, x1=svg.parentElement.getBoundingClientRect().width-x0, y0=h<75?5:9, base=h-(h<75?14:17);
  svg.dataset.inset=x0;svg.dataset.span=x1-x0;
  const pinned=plotGesture?.plot===svg ? plotGesture : null;
  const slice=pinned ? rs.slice(pinned.first-1,pinned.last) : state.range==='near' ? rs.slice(Math.max(0,position(r)-6),position(r)+3) : rs;
  const first=position(slice[0]), end=position(slice.at(-1));
  const measured=slice.filter(q=>!q.accountingReset);
  svg.dataset.first=first;svg.dataset.last=end;
  svg.setAttribute('aria-valuemin','1');
  svg.setAttribute('aria-valuemax',String(rs.length));
  svg.setAttribute('aria-valuenow',String(position(r)));
  const guide=compactionGuide(r);
  const current=replySteps.get(r.index), indicator=$('#reply-position');
  indicator.hidden=!current;
  let valueText=stepValue(r)+', '+number(r.output)+' output tokens';
  if(scaledTypes(r))valueText+='. Type estimates scaled to measured input';
  if(current) {
    const {reply,ordinal}=current;
    const context=`Reply ${reply.number} · Step ${ordinal} of ${reply.count}`;
    indicator.innerHTML=`Reply ${reply.number}<span> · ${ordinal}/${reply.count}</span>`;
    indicator.title=`${context} · ${stepLabel(reply.first)} to ${stepLabel(reply.last)}`;
    valueText+=`. ${context}`;
  }
  if(!r.accountingReset && a){
    valueText+='. Compared with A '+stepLabel(a)+', '+change(r.input-a.input)+' input tokens';
    if(r.window>0)valueText+='. '+Math.round(r.input/r.window*100)+'% of context';
    if(guide)valueText+='. '+number(guide.tokens-r.input)+' tokens from input to '+guide.label;
  }
  svg.setAttribute('aria-valuetext',guide ? `${valueText}. ${guide.label}: ${number(guide.tokens)} tokens.` : valueText);
  const boundaries=showReplies?'Vertical dashes separate replies. Short ticks at the top mark messages within a reply. ':'';
  svg.setAttribute('aria-description',boundaries+'Drag over the input area or output bars, or use the arrow keys to select a step. Double-click, double-tap or press Enter for nearby steps. Escape shows the full session.');
  const details = $('#step-breakdown');
  details.hidden = meterMode !== 'type' || Boolean(r.accountingReset);
  details.setAttribute('aria-label',`Input by type for step ${stepLabel(r)}`);
  legend.innerHTML = r.accountingReset ? '<span>No input measurement</span>' : seriesLegend(r);
  legend.setAttribute('aria-label',`Step ${stepLabel(r)} · ${meterMode === 'type' ? 'estimated input by type' : 'input by '+meterMode}`);
  svg.setAttribute('aria-label', `Input by ${meterMode} and output · ${pairText(r)}`);
  if(!measured.length){svg.replaceChildren();return;}
  const hi=measured.reduce((n,q)=>Math.max(n,q.input),Math.max(guide?.tokens || 0,a?.input || 0));
  const gridCount=h<48?1:h<135?2:h<230?3:4;
  const rough=Math.max(1000,hi);
  const magnitude=10**Math.floor(Math.log10(rough));
  const ceiling=([1,1.25,1.5,1.75,2,2.5,3,4,5,6,7.5,8,9,10].find(n=>n*magnitude>=rough) || 10)*magnitude;
  const ticksY=gridCount>=3 && ceiling===2.5*magnitude ? 5 : gridCount;
  const x=q=>first===end ? (x0+x1)/2 : x0+(position(q)-first)/(end-first)*(x1-x0);
  const y=v=>base-v/ceiling*(base-y0);
  let grid='';
  for(let i=0;i<=ticksY;i++) {
    const n=ceiling*i/ticksY;
    grid+=`<path class="axis" d="M${x0} ${y(n)}H${x1}"/>`;
    if(y(n)<fullHeight-63)grid+=`<text x="0" y="${y(n)+3}">${short(n)}</text>`;
  }
  const prior=priorMeasurement(r), sx=x(r), sy=y(r.input);
  const segment=!r.accountingReset && prior && position(prior)>=first ? `<rect class="interval-fill" x="${x(prior)}" y="${y0}" width="${Math.max(1,sx-x(prior))}" height="${base-y0}"/>
    <circle class="before-point" cx="${x(prior)}" cy="${y(prior.input)}" r="3.8"/>`:'';
  // Reserve space for both source IDs when a step spans repeated measurements.
  const labelWidth = q => 6.5 * stepLabel(q).length;
  const width = labelWidth(r);
  const anchor = sx-width/2<x0 ? 'start' : sx+width/2>x1 ? 'end' : 'middle';
  const labelStart = sx-(anchor==='start' ? 0 : anchor==='end' ? width : width/2);
  const ticks = [[slice[0],'start'],[slice.at(-1),'end']].filter(([q,side])=>
    side==='start' ? x(q)+labelWidth(q)+4<labelStart : x(q)-labelWidth(q)-4>labelStart+width);
  const flags=slice.filter(q=>events(q).some(e=>e.kind==='compaction')).map(q=>`<path class="change-path" d="M${x(q)} ${base}v-5"><title>Compaction, step ${stepLabel(q)}</title></path>`).join('');
  let guideLayer='';
  if(guide) {
    const level=y(guide.tokens), caption=`${guide.label} · ${number(guide.tokens)}`;
    const labelY=level-y0>=13 ? level-4 : level+12;
    const ax=a ? x(a) : -1;
    const nearCaption=(px,py)=>px>=x0 && px<x0+163 && Math.abs(py-labelY+3)<10;
    const moveCaption=a && nearCaption(ax,y(a.input)) || nearCaption(sx,sy);
    const captionX=moveCaption ? x1-3 : x0+3;
    const crowded=moveCaption && x1-165<Math.max(ax,sx) && x1-x0<320;
    const label=crowded ? (guide.source==='recorded'?'Limit ':'Ref. ')+short(guide.tokens) : caption;
    guideLayer=`<g data-chart-layer="compaction-limit" data-source="${guide.source}" data-tokens="${guide.tokens}">
      <title>${caption} tokens. ${guide.detail}</title>
      <path class="compaction-limit-line" d="M${x0} ${level}H${x1}"/>
      ${h>=75?`<text class="compaction-limit-label" text-anchor="${moveCaption?'end':'start'}" x="${captionX}" y="${labelY}">${label}</text>`:''}</g>`;
  }
  // Keep the output bars on the input x-axis, including when Nearby is pinned during a drag.
  const bottom=fullHeight-2;
  const peak=measured.reduce((max,q)=>Math.max(max,q.output),1);
  const stride=(x1-x0)/Math.max(1,end-first);
  const barWidth=Math.min(14,Math.max(.7,stride*.78));
  function column(q) {
    const height=q.output>0 ? Math.max(2.4,q.output/peak*(stripHeight-4)) : 0;
    const bw=q===r?Math.max(3,barWidth):barWidth;
    return `<rect class="output-bar${q===r?' active':''}" x="${x(q)-bw/2}" y="${bottom-height}" width="${bw}" height="${height}" rx="${Math.min(1.7,bw/4)}"><title>${stepLabel(q)} · Output ${number(q.output)} tokens</title></rect>`;
  }
  const bars=measured.filter(q=>q!==r).map(column).join('')+(r.accountingReset?'':column(r));
  // Exclude the stacked areas from the dotted background in By type.
  const dotField=meterMode==='type'
    ? `M${x0},${y0} H${x1} V${base} ${measured.slice().reverse().map(q=>'L'+x(q)+','+y(q.input)).join(' ')} L${x0},${base} Z`
    : `M${x0},${y0} H${x1} V${base} H${x0} Z`;
  svg.setAttribute('viewBox',`0 0 ${w} ${fullHeight}`);
  svg.innerHTML=`<defs>
    <linearGradient id="cache-fade" x1="0" x2="0" y1="0" y2="1">
      <stop stop-color="var(--cache)" stop-opacity=".55"/><stop offset="1" stop-color="var(--cache)" stop-opacity=".055"/>
    </linearGradient>
    <pattern id="plot-dots" width="14" height="14" patternUnits="userSpaceOnUse" x="${x0}" y="${y0}">
      <circle cx="7" cy="7" r=".8" fill="var(--ink)" opacity=".21"/>
    </pattern>
    </defs>
    <g data-chart-layer="axes"><path d="${dotField}" fill="url(#plot-dots)"/>${grid}</g>
    <g data-chart-layer="history">${historyBands(measured,x,y,base)}</g>
    ${showReplies?replyMarkers(measured,current?.reply,x,y0,base):''}${guideLayer}
    <g data-chart-layer="output"><rect x="${sx-barWidth/2-2}" y="${h+3}" width="${barWidth+4}" height="${stripHeight}" rx="3" class="interval-fill"/><path d="M${sx} ${base}V${bottom}" class="cursor"/>${bars}</g>
    ${comparisonLayer({r,a,guide,x,y,x0,x1,y0,base,w,fullHeight,first,end})}
    <g data-chart-layer="selection">${segment}<path class="cursor" d="M${sx} ${y0}V${base}"/>${r.accountingReset?'':`<circle class="after-point" cx="${sx}" cy="${sy}" r="5"/>`}${flags}</g>
    <g data-chart-layer="labels">${ticks.map(([q,anchor])=>`<text x="${x(q)}" y="${h-2}" text-anchor="${anchor}">${stepLabel(q)}</text>`).join('')}
    <text class="selected-tick" x="${sx}" y="${h-2}" text-anchor="${anchor}">${stepLabel(r)}</text></g>`;
}
function eventRow(e,index) {
  return `<button class="event" data-kind="${html(e.kind)}" data-event="${html(e.id)}" data-request="${index}" title="${html(e.name)}"><span class="marker">${icon(e.kind)}</span>
    <span class="event-copy"><b class="event-name">${html(e.name)}</b><span class="event-meta">${html(eventKind(e))} · ${clock(e.time)}</span></span><span class="event-arrow" aria-hidden="true">›</span></button>`;
}

function ledgerBudget(r) {
  const measured=!r.accountingReset;
  const uncached=Number.isFinite(r.input) && Number.isFinite(r.cached) ? r.input-r.cached : null;
  return `<div class="ledger-budget"><div><small>Model input · tokens</small><strong>${number(measured?r.input:null)}</strong>
    <div class="ledger-note"><span>Cached ${number(measured?r.cached:null)}</span> <span>Uncached ${number(measured?uncached:null)}</span></div></div>
    <div><small>Model output · tokens</small><strong>${number(measured?r.output:null)}</strong><div class="ledger-note">${html(r.model || 'Unknown model')}</div></div></div>`;
}

function returnSize(call) {
  if (call.resultLine==null) return 'Awaiting return';
  if (!Number.isFinite(call.outputTokens)) return call.hasNonTextResult?'Non-text return':'Return size unknown';
  return '≈'+number(call.outputTokens)+(call.hasNonTextResult?' text tokens + non-text':' tokens returned');
}

function eventOutcome(e) {
  if(e.resultPreview)return e.resultPreview;
  if(Number.isFinite(e.exitCode))return 'Exit '+e.exitCode+(e.size===0?' · no stdout':'');
  if(e.status)return e.status;
  return e.visibleLine!=null?'Return recorded':'—';
}

function ledgerCall(record,sectionStep,incoming) {
  const {call,step,events:linked}=record;
  const actions=linked.filter(e=>e.line!==call.resultLine);
  const nested=actions.filter(e=>e.kind==='command' || e.kind==='mcp');
  const more=actions.filter(e=>!nested.includes(e));
  const ownerNote=incoming && step.index!==stepAt(position(sectionStep)-1)?.index ?
    `<small class="ledger-source">Called in ${stepLabel(step)}</small>`:'';
  const actionLink=e=>`<button class="link step-link" data-event="${html(e.id)}" data-request="${step.index}" title="Inspect ${html(e.name)}"><code>${html(e.commandPreview || e.name)}</code></button>${e.kind==='mcp'?'<small class="cmd-kind">MCP</small>':''}`;
  const uniqueCommand=call.commandPreview && !nested.some(e=>e.commandPreview);
  let body=uniqueCommand ? `<code class="command-preview">${html(call.commandPreview)}</code>`:'';
  if(nested.length===1 && nested[0].kind==='command'){
    const e=nested[0];
    body+=`<div class="ledger-source">${actionLink(e)}</div><p class="outcome-desc">${html(eventOutcome(e))}</p>`;
  } else if(nested.length){
    const rows=nested.map(e=>`<tr><td>${actionLink(e)}</td><td>${html(eventOutcome(e))}</td>
      <td>${Number.isFinite(e.payloadTokens?.output)?'≈'+number(e.payloadTokens.output):'—'}</td></tr>`).join('');
    body+=`<table class="return-table"><thead><tr><th>${nested.every(e=>e.kind==='command')?'Command':'Action'}</th><th>Result</th><th>Text tokens</th></tr></thead><tbody>${rows}</tbody></table>`;
  } else if(call.resultPreview){
    body+=`<p class="outcome-desc">${html(call.resultPreview)}</p>`;
  }
  return `<div class="return-card" data-call="${html(call.id)}"><div class="return-head"><strong>${html(call.name)}</strong><small>${returnSize(call)}</small></div>
    ${ownerNote}${body}${more.map(e=>eventRow(e,step.index)).join('')}</div>`;
}

function ledgerSections(r) {
  const prev=priorMeasurement(r);
  const delta=prev && !r.accountingReset ? r.input-prev.input:null;
  const incoming=(r.incomingCallIds || []).map(id=>callRecords.get(id)).filter(Boolean);
  const orphan=events(r).filter(e=>e.phase==='input' && !e.callId && e.visibleLine!=null && ['mcp','tool'].includes(e.kind));
  const fromEarlier=incoming.some(item=>item.step.index!==stepAt(position(r)-1)?.index);
  const fromLabel=fromEarlier?'From earlier steps':'From previous step';
  const unmatched=orphan.map(e=>`<div class="return-card"><div class="return-head">
    <button class="link step-link" data-event="${html(e.id)}" data-request="${r.index}">${html(e.name)}</button>
    <small>${Number.isFinite(e.payloadTokens?.output)?'≈'+number(e.payloadTokens.output)+' tokens returned':'Return size unknown'}</small></div>
    <p class="outcome-desc">${html(e.resultPreview || 'Issuing step unavailable.')}</p></div>`).join('');
  let input=incoming.map(rec=>ledgerCall(rec,r,true)).join('')+unmatched;
  if(!input) {
    const empty=!Array.isArray(r.incomingCallIds)?'Tool return links unavailable.':(!prev?'Start of recorded history.':'No incoming tool returns recorded.');
    input=`<p class="outcome-desc">${empty}</p>`;
  }
  const calls=r.calls || [];
  const output=calls.length?calls.map(c=>ledgerCall(callRecords.get(c.id),r,false)).join(''):
    (r.replyPreview?`<p class="outcome-desc">Reply excerpt</p><blockquote class="ledger-reply">${html(r.replyPreview)}</blockquote>`:'<p class="outcome-desc">No tool calls recorded.</p>');
  const amount=delta==null?(r.accountingReset?'Counter reset':'First input'):change(delta)+' input tokens';
  return `<section class="ledger-block" aria-label="${fromLabel}"><div class="ledger-heading"><h3>${fromLabel}</h3>
    <span class="input-delta" title="Change in total measured model input${prev?' since '+stepLabel(prev):''}">${amount}</span></div>${input}</section>
    <section class="ledger-block" aria-label="Called this step"><div class="ledger-heading"><h3>Called this step</h3><span class="size">${calls.length} ${calls.length===1?'call':'calls'}</span></div>${output}</section>`;
}

function ledgerStepNav(r) {
  const previous=stepAt(position(r)-1),next=stepAt(position(r)+1);
  return `<div class="step-nav" role="navigation" aria-label="Adjacent steps">
    ${previous?`<button id="ledger-prev" class="link step-link" data-step="-1" aria-label="Previous step ${stepLabel(previous)}">← ${stepLabel(previous)}</button>`:''}
    ${next?`<button id="ledger-next" class="link step-link" data-step="1">Next step ${stepLabel(next)} →</button>`:''}</div>`;
}

function ledgerEvidence(r) {
  function source(id,label) {
    const rec=callRecords.get(id);
    if(!rec)return '';
    const {call,step,events:linked}=rec;
    const observed=linked.filter(e=>e.line!==call.resultLine);
    const excerpt=call.commandPreview && !observed.some(e=>e.commandPreview)?`<code>${html(call.commandPreview)}</code>`:'';
    const resultLine=call.resultLine!=null?' · Return L'+call.resultLine:'';
    const actions=observed.filter(e=>e.commandPreview || e.resultPreview).map(e=>
      `<p><b>L${html(e.line)}</b> <code>${html(e.commandPreview || e.name)}</code>${e.resultPreview?' · '+html(e.resultPreview):''}</p>`).join('');
    return `<div class="ledger-source"><h3>${label} · ${html(call.name)}</h3><p>Step ${stepLabel(step)} · Call L${call.line}${resultLine}</p>
      ${excerpt}${actions}${call.resultPreview && !observed.some(e=>e.resultPreview===call.resultPreview)?`<p>${html(call.resultPreview)}</p>`:''}</div>`;
  }
  const other=events(r).filter(e=>!e.callId && !(e.phase==='input' && e.visibleLine!=null && ['mcp','tool'].includes(e.kind)));
  const activity=[['input','Other input'],['observed','Other observed activity']].map(([phase,label])=>{
    const rows=other.filter(e=>(e.phase==='input')===(phase==='input'));
    return rows.length?`<h3>${label}</h3>${rows.map(e=>eventRow(e,r.index)).join('')}`:'';
  }).join('');
  return `<h3>Rollout evidence</h3>${(r.incomingCallIds || []).map(id=>source(id,'Previous call')).join('')}${(r.calls || []).map(c=>source(c.id,'Called this step')).join('')}
    ${r.replyPreview && Number.isInteger(r.replyLine)?`<p>Reply excerpt · L${r.replyLine}</p>`:''}
    ${activity}<p class="ledger-note">Input change compares model inputs. Returned tokens estimate the text of each tool response, including its wrapper.</p>`;
}

const cycleScroll = {overview:{},request:{}};
let expandedLedgerStep=null;
function stepTiming(r) {
  function duration(ms) {
    if(!Number.isFinite(ms) || ms<0)return '—';
    if(ms>0 && ms<100)return '&lt;0.1s';
    return Math.round(ms/100)/10+'s';
  }
  return `<dl class="step-timing" aria-label="Step duration" title="Model response time is estimated. Tools shows elapsed time from calls to returns, counting overlapping intervals once. A dash means timing is unavailable.">
    <dt>model:</dt><dd>${duration(r.timing?.modelMs)}</dd>
    <dt>tools:</dt><dd>${duration(r.timing?.toolsMs)}</dd></dl>`;
}
function related(r) {
  const open=expandedLedgerStep===r.index;
  return `<section class="panel related-panel" data-canvas-part="related"><div class="section-head">
    <div class="related-title"><h2>Step ${stepLabel(r)}</h2><button id="inspect-request" class="link" data-open="${r.index}">Inspect full step&nbsp;›</button></div>
    ${stepTiming(r)}
    <button id="step-evidence-toggle" class="link" aria-controls="step-evidence" aria-expanded="${open}">Evidence ${open?'−':'+'}</button></div>
    <div class="preview-events" data-cycle-scroll="overview" data-request="${r.index}" tabindex="0" role="region" aria-label="Step ${stepLabel(r)} cycle">
    ${ledgerBudget(r)}${ledgerSections(r)}${ledgerStepNav(r)}<section class="ledger-evidence" id="step-evidence" ${open?'':'hidden'}>
    ${open?ledgerEvidence(r):''}</section></div></section>`;
}
function restorePreview() {
  const list = main.querySelector('[data-cycle-scroll]');
  if (!list) return;
  const pos = cycleScroll[list.dataset.cycleScroll];
  if (pos.index === list.dataset.request) list.scrollTop = pos.top;
  else {pos.index = list.dataset.request; pos.top = 0;}
}
main.addEventListener('scroll', e => {
  const kind=e.target.dataset?.cycleScroll;
  if (kind) cycleScroll[kind]={index:e.target.dataset.request,top:e.target.scrollTop};
}, true);

function requestSummary(r) {
  return `<section class="panel request-summary" data-canvas-part="request"><div class="headline"><div class="request-title"><button id="back-overview" data-view="overview" class="icon" title="Back to Overview" aria-label="Back to Overview">‹</button><h2>Step ${stepLabel(r)}</h2></div>
    ${stepTiming(r)}<div class="stepper">
    <button class="icon" data-step="-1" aria-label="Previous step" ${r.index===state.session.steps[0].index?'disabled':''}>‹</button><button class="icon" data-step="1" aria-label="Next step" ${r.index===last().index?'disabled':''}>›</button></div></div>
    ${summary(r)}${ledgerBudget(r)}</section>`;
}
function contextReading(side,r,segments,scale,delta,compacted) {
  const label=side==='before'?'Before':'After';
  const source=r?(side==='before'?'Step input ':'Next input ')+stepLabel(r):'';
  const measured=r && !r.accountingReset && Number.isFinite(r.input);
  const cap=measured && r.window>0?r.window:null;
  const total=measured?(cap?`${short(r.input)} / ${short(cap)} · ${Math.round(100*r.input/cap)}%`:`${short(r.input)} tokens · Window unknown`):
    (r?'No input measurement':'Awaiting next input');
  const diff=Number.isFinite(delta)?`<span class="reading-change" title="Change in measured input">${change(delta)} tokens</span>`:'';
  return `<div class="context-reading" data-side="${side}"><div class="reading-head"><span class="reading-label">${label}</span>
    <small class="reading-source">${source}${compacted?' · Compacted':''}${measured && scaledTypes(r)?' · Scaled types':''}</small>${diff}<span class="reading-values" title="${measured?number(r.input)+' input tokens'+(cap?' / '+number(cap)+' context window':''):total}">${total}</span></div>
    ${measured?meterBar(r,cap,segments,scale,label+' · '+source):`<div class="meter" role="img" aria-label="${label} · ${total}" data-state="${r?'unavailable':'waiting'}"></div>`}</div>`;
}
function contextKey(before,after) {
  const entries=new Map();
  for(const [side,series] of [['before',before],['after',after]]) {
    for(const s of series) {
      if(!entries.has(s.label))entries.set(s.label,{label:s.label,color:s.color,value:0});
      entries.get(s.label)[side]=s;
      entries.get(s.label).value=Math.max(entries.get(s.label).value,s.value);
    }
  }
  const value=(s,format)=>s?(s.estimated?'≈':'')+format(s.value):'—';
  const {items,more}=compactLegend([...entries.values()],'step-more');
  return `<div class="context-key" role="list" aria-label="Token breakdown, before and after">${items.map(({label,color,before,after})=>{
    const description=html(`${label} · Before ${value(before,number)} · After ${value(after,number)} tokens`);
    return `<span class="key-item" role="listitem" style="--swatch:${color}" title="${description}" aria-label="${description}"><i aria-hidden="true"></i>
      <span class="key-label">${html(label)}</span><span class="key-before">${value(before,short)}</span>
      <span class="key-arrow" aria-hidden="true">→</span><span>${value(after,short)}</span></span>`;
  }).join('')}</div>${more}`;
}
function nextMeasurement(r) {
  let nextIndex=position(r)+1, next=stepAt(nextIndex);
  while(next?.accountingReset)next=stepAt(++nextIndex);
  return next;
}
function stepContext(r) {
  const next=nextMeasurement(r);
  const before=meterSeries(r), after=meterSeries(next);
  const scale=Math.max(r.window || r.input || 0,next?.window || next?.input || 0);
  const reference=scale>0 && (before.length>0 && !r.window || after.length>0 && !next.window);
  const delta=before.length && after.length?next.input-r.input:null;
  const compacted=next && followsCompaction(r,next);
  return `<section class="panel step-context" data-canvas-part="step-context" data-capacity-mode="${meterMode}">
    <div class="section-head"><h2>Context window</h2>${meterSwitch('Breakdown for context before and after the step')}</div>
    ${contextReading('before',r,before,scale,null,false)}${contextReading('after',next,after,scale,delta,compacted)}
    ${reference?`<small class="reading-source">Shared scale · ${short(scale)} tokens</small>`:''}${contextKey(before,after)}</section>`;
}
function listPanel(activity) {
  if(activity)return ActivityExplorer.panel();
  const r=selected();
  return `<section class="panel step-panel" data-canvas-part="events"><h2>Step activity</h2><div id="event-list" class="step-events" data-cycle-scroll="request" data-request="${r.index}" tabindex="0" role="region" aria-label="Step results and events">${ledgerSections(r)}<section class="ledger-evidence">${ledgerEvidence(r)}</section></div></section>`;
}
function redrawList() {
  if(state.view==='activity')ActivityExplorer.redraw();
}
function evidence(event,r) {
  const call=r.calls.find(c=>c.eventIds.includes(event.id));
  const phase=call?'Called by this response':event.phase==='input'?'Added to this input':'Other observed activity';
  const fields=[['Step',stepLabel(r)],['Phase',phase],['Tool call',call?call.name+' · line '+number(call.line):null],['Time',clock(event.time)],['Status',event.status],['Exit code',event.exitCode],['Duration',Number.isFinite(event.durationMs)?number(event.durationMs)+' ms':null],['Command',event.commandPreview],['Result excerpt',event.resultPreview],
    ['Tool arguments',Number.isFinite(event.payloadTokens?.input)?'≈ '+number(event.payloadTokens.input)+' tokens':null],
    ['Tool result text',Number.isFinite(event.payloadTokens?.output)?'≈ '+number(event.payloadTokens.output)+' tokens':null],
    [event.kind==='command'?'Captured command output':'Result size',Number.isFinite(event.size)?number(event.size)+' characters':null],['Source',event.source],['Tool result',event.visibleLine!=null?'Rollout line '+number(event.visibleLine):null]];
  return `<section class="panel evidence-panel" id="evidence" data-canvas-part="evidence"><div class="section-head"><button class="link" id="close-evidence">‹ Step ${stepLabel(r)}</button><span class="tiny">Event details</span></div>
    <div id="evidence-body" class="evidence-body" tabindex="0" aria-label="Event details"><p class="evidence-kind">${html(eventKind(event))}</p><h2>${html(event.name)}</h2><p class="evidence-desc">${html(event.detail)}</p>
    <dl class="fields">${fields.filter(([,v])=>v!=null && v!=='').map(([k,v])=>`<dt>${k}</dt><dd>${html(v)}</dd>`).join('')}</dl></div></section>`;
}
function render() {
  if(!state.session) return;
  stopArrow(false);
  $('#event-count').textContent=short(ActivityExplorer.eventCount());
  const r=selected(), e=events(r).find(item=>item.id===state.eventId);
  const screen=e && state.view==='request'?'evidence':state.view;
  document.body.dataset.view=screen;
  for(const tab of document.querySelectorAll('.tabs button'))tab.setAttribute('aria-current',tab.dataset.view===(state.view==='request'?state.from:state.view)?'page':'false');
  if(!r && state.view!=='activity') {
    main.innerHTML='<p class="placeholder">Awaiting the first measured step.</p>';
    document.body.dataset.ready='true';return;
  }
  if(screen==='evidence')main.innerHTML=`<div class="layout evidence-layout">${wide.matches?requestSummary(r):''}${evidence(e,r)}</div>`;
  else if(screen==='request')main.innerHTML=`<div class="layout request-layout">${requestSummary(r)}${stepContext(r)}${listPanel(false)}</div>`;
  else if(screen==='activity')main.innerHTML=`<div class="layout activity-layout">${listPanel(true)}</div>`;
  else main.innerHTML=`<div class="layout overview-layout">${capacity()}${historyChart(r)}${related(r)}</div>`;
  paintCapacity();drawPlot();redrawList();restorePreview();
  if(screen==='evidence')ActivityExplorer.labelEvidenceBack();
  document.body.dataset.ready='true';
}
function setPlotRange(range, persist=true) {
  state.range=range==='near'?'near':'all';
  for(const button of main.querySelectorAll('[data-range]'))button.setAttribute('aria-pressed',String(button.dataset.range===state.range));
  drawPlot();
  if(persist)saveUrl();
}
function selectRequest(index,persist=true) {
  const r=request(index);
  if(!r || r.index===state.selected)return;
  expandedLedgerStep=null;state.selected=r.index;state.eventId=null;
  if(state.view==='overview' && $('#plot')) {
    main.querySelector('.history-panel .summary-line').outerHTML=summary(r);
    main.querySelector('.related-panel').outerHTML=related(r);
    for(const button of main.querySelectorAll('button[data-step]'))button.disabled=!stepAt(position(r)+Number(button.dataset.step));
    drawPlot();restorePreview();
  } else {
    render();
  }
  if(persist)saveUrl();
}
$('#inspector-root').addEventListener('click',e=>{
  const button=e.target.closest('button');
  if(!button || !state.session)return;
  if(button.dataset.meterMode){
    meterMode=button.dataset.meterMode;
    try { localStorage.setItem('session-inspector.meter',meterMode); } catch { /* Per-tab fallback. */ }
    const context=button.closest('.step-context');
    if(context) {
      context.outerHTML=stepContext(selected());
      main.querySelector('.step-context [aria-pressed="true"]')?.focus({preventScroll:true});
    } else {paintCapacity();drawPlot();}
    return;
  }
  if(button.id==='capacity-note' || button.id==='step-breakdown' || button.classList.contains('legend-more')){
    compositionTrigger=button.id;
    inspectedCompositionStep=button.closest('.capacity-panel') ? null : selected().index;
    compositionDetails();$('#composition-dialog').showModal();return;
  }
  if(button.id==='step-evidence-toggle'){
    const r=selected(),open=expandedLedgerStep!==r.index,previousTop=$('.preview-events').scrollTop;
    expandedLedgerStep=open?r.index:null;
    main.querySelector('.related-panel').outerHTML=related(r);
    const list=$('.preview-events'),evidence=$('#step-evidence');
    list.scrollTop=open?previousTop+evidence.getBoundingClientRect().top-list.getBoundingClientRect().top:0;
    $('#step-evidence-toggle').focus({preventScroll:true});
    return;
  }
  if(ActivityExplorer.onClick(button))return;
  if(button.dataset.view){navigate(button.dataset.view);return;}
  if(button.dataset.open){navigate('request',button.dataset.open);return;}
  if(button.dataset.event){navigate('request',button.dataset.request,button.dataset.event);return;}
  if(button.id==='close-evidence'){navigate(ActivityExplorer.evidenceBack()?'activity':'request');return;}
  if(button.dataset.step) {
    // The scrubber responds on pointerdown. Keyboard and assistive clicks still use click.
    if(e.detail>0 && button.closest('.scrub'))return;
    const token=focusToken();
    selectRequest(stepAt(position(selected())+Number(button.dataset.step))?.index);
    if(token)main.querySelector(token)?.focus({preventScroll:true});
    return;
  }
  if(button.id==='pin-step'){
    const r=selected();
    if(r.accountingReset)return;
    lastPlotTap=null;
    state.baseline=state.baseline!=null && baselineStep()===r ? null : r.index;
    drawPlot();saveUrl();return;
  }
  if(button.id==='jump-first' || button.id==='jump-last'){
    lastPlotTap=null;
    selectRequest((button.id==='jump-first'?stepAt(1):last()).index);
    return;
  }
  if(button.dataset.range){lastPlotTap=null;setPlotRange(button.dataset.range);return;}
  if(button.dataset.page && state.view==='activity')ActivityExplorer.page(Number(button.dataset.page));
});
// A gesture uses the coordinates and step domain it began with. The detail cards
// can update while scrubbing without replacing the captured SVG.
function atPlotX(gesture,x) {
  const fraction=Math.max(0,Math.min(1,(x-gesture.left)/gesture.width));
  return stepAt(Math.round(gesture.first+fraction*(gesture.last-gesture.first)))?.index;
}
function releasePlot() {
  const gesture=plotGesture;
  if(!gesture)return null;
  plotGesture=null;
  if(gesture.frame)cancelAnimationFrame(gesture.frame);
  if(gesture.plot.hasPointerCapture(gesture.id))gesture.plot.releasePointerCapture(gesture.id);
  return gesture;
}
function cancelPlot() {
  const gesture=releasePlot();
  lastPlotTap=null;
  if(!gesture)return;
  if(state.view==='overview') {
    selectRequest(gesture.original,false);
    drawPlot();
  }
}
function movedFar(gesture,event) {
  return Math.hypot(event.clientX-gesture.x,event.clientY-gesture.y) >= (gesture.type==='touch'?8:4);
}
function scheduleDrag(gesture,x) {
  gesture.pending=atPlotX(gesture,x);
  if(gesture.frame)return;
  gesture.frame=requestAnimationFrame(()=>{
    gesture.frame=0;
    if(plotGesture===gesture)selectRequest(gesture.pending,false);
  });
}
function stopArrow(persist=true) {
  if(!heldArrow)return;
  const {button,id,timer}=heldArrow;
  heldArrow=null;
  clearTimeout(timer);
  button.classList.remove('is-repeating');
  if(button.hasPointerCapture(id))button.releasePointerCapture(id);
  if(persist)saveUrl();
}
function startArrow(button,id) {
  lastPlotTap=null;
  button.setPointerCapture(id);
  const direction=Number(button.dataset.step);
  const hold={button,id,timer:null};
  heldArrow=hold;
  function advance() {
    if(heldArrow!==hold)return;
    const next=stepAt(position(selected())+direction);
    if(!next || !button.isConnected){stopArrow();return;}
    selectRequest(next.index,false);
    // Release at either end immediately. A live update can now follow the tail
    // even while the pointer is still down on the disabled Next button.
    if(button.disabled){stopArrow();return;}
    const repeating=hold.timer!==null;
    if(repeating)button.classList.add('is-repeating');
    hold.timer=setTimeout(advance,repeating?100:350);
  }
  advance();
}
main.addEventListener('pointerdown',event=>{
  const arrow=event.target.closest('.scrub button[data-step]');
  if(arrow) {
    if(event.button===0 && event.isPrimary && !arrow.disabled && !heldArrow && !plotGesture)
      startArrow(arrow,event.pointerId);
    return;
  }
  if(heldArrow)return;
  const plot=event.target.closest('#plot');
  if(!plot || event.button!==0 || event.target.closest('.measurement'))return;
  if(plotGesture){if(plotGesture.id!==event.pointerId)cancelPlot();return;}
  if(!event.isPrimary)return;
  const box=plot.getBoundingClientRect();
  plotGesture={plot,id:event.pointerId,type:event.pointerType,x:event.clientX,y:event.clientY,
    left:box.left+Number(plot.dataset.inset),width:Math.max(1,Number(plot.dataset.span)),first:Number(plot.dataset.first),last:Number(plot.dataset.last),
    original:state.selected,range:state.range,dragged:false,pending:null,frame:0};
  plot.setPointerCapture(event.pointerId);
  plot.focus({preventScroll:true});
});
main.addEventListener('pointermove',event=>{
  const g=plotGesture;
  if(!g || g.id!==event.pointerId)return;
  if(!g.dragged && !movedFar(g,event))return;
  g.dragged=true;lastPlotTap=null;
  scheduleDrag(g,event.clientX);
});
main.addEventListener('pointerup',event=>{
  const g=plotGesture;
  if(!g || g.id!==event.pointerId)return;
  const index=atPlotX(g,event.clientX);
  const dragged=g.dragged || movedFar(g,event);
  releasePlot();
  if(dragged) {
    lastPlotTap=null;
    selectRequest(index,false);
    drawPlot(); // Recenter Nearby now that the pointer is released.
    saveUrl();
    return;
  }
  const now=performance.now(), previous=lastPlotTap;
  const close=previous && previous.type===g.type && previous.range==='all' && g.range==='all' &&
    Math.hypot(previous.x-event.clientX,previous.y-event.clientY)<=(g.type==='touch'?20:6);
  lastPlotTap={type:g.type,x:event.clientX,y:event.clientY,index,range:g.range,time:now,
    nativeIndex:close?previous.index:null};
  // Touch does not expose a uniform dblclick event. A small motion tolerance
  // also keeps the second tap on the same measurement in a dense full-session plot.
  if(close && now-previous.time<=(g.type==='touch'?440:340)) {
    selectRequest(previous.index,false);
    lastPlotTap=null;
    setPlotRange('near');
  } else {
    selectRequest(index,false);
    saveUrl();
  }
});
main.addEventListener('dblclick',event=>{
  if(!event.target.closest('#plot') || event.target.closest('.measurement') || state.range!=='all' || lastPlotTap?.nativeIndex==null)return;
  // Respect slower mouse double-click timings recognized by the OS.
  event.preventDefault();
  selectRequest(lastPlotTap.nativeIndex,false);lastPlotTap=null;setPlotRange('near');
});
main.addEventListener('lostpointercapture',event=>{
  if(heldArrow?.id===event.pointerId && heldArrow.button===event.target)stopArrow();
  if(event.target.id==='plot' && plotGesture?.id===event.pointerId)cancelPlot();
});
window.addEventListener('pointercancel',event=>{
  if(heldArrow?.id===event.pointerId)stopArrow();
  if(plotGesture?.id===event.pointerId)cancelPlot();
},duringMount);
window.addEventListener('pointerup',event=>{
  if(heldArrow?.id===event.pointerId)stopArrow();
},duringMount);
window.addEventListener('blur',()=>{stopArrow();cancelPlot();},duringMount);
document.addEventListener('visibilitychange',()=>{if(document.hidden)stopArrow();},duringMount);
main.addEventListener('change',event=>{
  if(event.target.id==='show-replies') {
    showReplies=event.target.checked;
    try {localStorage.setItem(replyDisplayKey,String(showReplies));} catch { /* Per-tab fallback. */ }
    drawPlot();return;
  }
  ActivityExplorer.onChange(event.target);
});
main.addEventListener('keydown',event=>{
  if(event.target.id!=='plot')return;
  if(event.altKey || event.ctrlKey || event.metaKey)return;
  if(event.key==='Enter' || event.key==='Escape') {
    event.preventDefault();lastPlotTap=null;
    setPlotRange(event.key==='Enter'?'near':'all');
  } else {
    const current=position(selected());
    const index={ArrowLeft:current-1,ArrowRight:current+1,Home:1,End:state.session.steps.length}[event.key];
    if(index!=null){event.preventDefault();lastPlotTap=null;selectRequest(stepAt(index)?.index);}
  }
});
function sessionDetails() {
  const s=state.session;if(!s)return;
  const fields=[['Model',s.model],['Session ID',s.threadId],['Steps',number(s.steps.length)],['Total input',number(s.totals.input)],['Of it cached',number(s.totals.cached)],['Total output',number(s.totals.output)]];
  $('#session-details').innerHTML=`<p class="session-title">${html(s.title)}</p><dl class="fields">${fields.map(([k,v])=>`<dt>${k}</dt><dd>${html(v)}</dd>`).join('')}</dl>`;
}
$('#session-info').addEventListener('click',()=>{if(state.session){sessionDetails();$('#session-dialog').showModal();}});
$('#close-dialog').addEventListener('click',()=>$('#session-dialog').close());
let sourcePreview=null;
function setSourceViewer(open) {
  $('#composition-title').hidden=open;
  $('#composition-details').hidden=open;
  $('#source-back').hidden=!open;
  $('#source-view').hidden=!open;
  $('#composition-dialog').setAttribute('aria-labelledby',open?'source-name':'composition-title');
}
function formatDiff(text) {
  return text.split('\n').map((line,i)=>{
    let kind='';
    if(i===0 && line.startsWith('--- ') || i===1 && line.startsWith('+++ '))kind='file';
    else if(line.startsWith('@@'))kind='hunk';
    else if(line.startsWith('+'))kind='plus';
    else if(line.startsWith('-'))kind='minus';
    return kind ? `<span class="diff-${kind}">${html(line)}</span>` : html(line);
  }).join('\n');
}
function diffOptions(preview) {
  for(const key of ['from','to']) {
    const select=$('#diff-'+key);
    select.replaceChildren(...preview.versions.map(v=>{
      const option=new Option('Version '+v.version,String(v.version));
      option.selected=v.version===preview[key];
      option.disabled=key==='from'?v.version>=preview.to:v.version<=preview.from;
      return option;
    }));
  }
}
async function readPreview(id) {
  if(hosted)return appHost.readSource(id);
  const response=await fetch('/api/source?id='+encodeURIComponent(id),{cache:'no-store',signal:lifetime.signal});
  if(response.ok)return response.json();
}
async function loadSource(preview) {
  sourcePreview=preview;
  const text=$('#source-text'), status=$('#source-status'), opener=$('#source-open');
  const diff=preview.kind==='diff', history=preview.kind==='history';
  const description=diff?'Unified diff':history?'Recorded instructions':'Current file contents';
  $('#source-name').textContent=diff?'Global AGENTS.md · Compare versions':preview.title;
  $('#source-path').textContent=preview.path;
  $('#source-path').hidden=!preview.path;
  $('#diff-versions').hidden=!diff;
  if(diff)diffOptions(preview);
  opener.hidden=hosted && !appHost?.canOpenFile;
  opener.title=hosted?'Open in side panel':'Open in new tab';
  opener.setAttribute('aria-label',opener.title);
  opener.disabled=true;
  $('#source-open-error').hidden=true;
  text.textContent='';text.hidden=true;text.scrollTop=0;
  text.setAttribute('aria-label',description);
  status.textContent=diff?'Comparing versions…':history?'Reading recorded instructions…':'Reading current file…';
  try {
    const result=await readPreview(preview.id);
    if(sourcePreview!==preview)return;
    if(result?.reason==='comparison_too_large') {
      status.textContent='These versions are too large to compare here. Choose another pair.';
      return;
    }
    if(result?.status!=='ok' || typeof result.text!=='string')throw Error('unavailable');
    status.textContent=result.text?description+(result.truncated?' · Preview truncated':''):diff?'No differences.':'The file is empty.';
    if(diff)text.innerHTML=formatDiff(result.text);
    else text.textContent=result.text;
    text.hidden=!result.text;
    opener.disabled=false;
  } catch {
    if(sourcePreview===preview)status.textContent=diff?'Comparison unavailable.':'File contents are unavailable.';
  }
}
function openSource(button) {
  const dialog=$('#composition-dialog');
  const preview={button,id:button.dataset.sourceId,kind:button.dataset.sourceKind || 'file',
    title:button.dataset.sourceTitle || button.textContent,path:button.closest('.source-info')?.querySelector('.source-path')?.textContent || '',
    scroll:dialog.scrollTop,signature:state.signature};
  if(preview.kind==='diff') {
    preview.from=Number(button.dataset.from);preview.to=Number(button.dataset.to);
    preview.versions=recordedVersions(inspectedCompositionStep==null?latestMeasured():request(inspectedCompositionStep));
  }
  setSourceViewer(true);
  dialog.scrollTop=0;
  loadSource(preview);
  $('#source-back').focus({preventScroll:true});
}
$('#diff-versions').addEventListener('change',()=>{
  const preview=sourcePreview;
  if(preview?.kind!=='diff')return;
  const from=Number($('#diff-from').value),to=Number($('#diff-to').value);
  const old=preview.versions.find(v=>v.version===from), next=preview.versions.find(v=>v.version===to);
  if(old && next && from<to)loadSource({...preview,from,to,id:`diff:${old.historyId}:${next.historyId}`});
});
$('#source-open').addEventListener('click',async()=>{
  const preview=sourcePreview, button=$('#source-open'), error=$('#source-open-error');
  if(!preview || button.disabled)return;
  if(!hosted) {
    const url=URL.createObjectURL(new Blob([$('#source-text').textContent],{type:'text/plain;charset=utf-8'}));
    const link=document.createElement('a');
    link.href=url;link.target='_blank';link.rel='noopener noreferrer';
    link.click();
    setTimeout(()=>URL.revokeObjectURL(url),60000);
    return;
  }
  if(!appHost?.canOpenFile)return;
  button.disabled=true;error.hidden=true;
  try {
    await appHost.openFile(preview.id);
  } catch {
    if(sourcePreview===preview){
      error.textContent='Could not open the side panel. Try again.';
      error.hidden=false;
    }
  } finally {
    if(sourcePreview===preview)button.disabled=false;
  }
});
function closeSource() {
  const preview=sourcePreview;
  if(!preview)return;
  sourcePreview=null;
  setSourceViewer(false);
  $('#source-text').textContent='';
  const dialog=$('#composition-dialog');
  if(dialog.open) {
    preview.button.focus({preventScroll:true});
    dialog.scrollTop=preview.scroll;
    if(preview.signature!==state.signature)compositionDetails();
  }
}
// Only visible tiles request image bytes. Keep the existing source transfer free
// for file previews if the user scrolls past a long list or closes the dialog.
let imageQueue=Promise.resolve();
const visibleImages=new WeakSet();
async function loadTile(tile){
  const visible=()=>tile.isConnected && visibleImages.has(tile);
  if(!visible() || !tile.hasAttribute('aria-busy'))return;
  const img=tile.querySelector('img'), message=tile.querySelector('.image-thumb span');
  try{
    const result=await readPreview(tile.dataset.imageId);
    if(!visible())return;
    if(result?.status!=='ok' || !/^data:image\/(png|jpeg|webp|gif);base64,/.test(result.dataUrl))throw Error();
    img.src=result.dataUrl;
    await img.decode();
    if(!visible())return;
    const size=img.naturalWidth+' × '+img.naturalHeight;
    tile.querySelector('.image-size').textContent=size;
    tile.title=tile.dataset.title+' · '+size+' · Open image';
    img.hidden=false;
    message.hidden=true;
    tile.removeAttribute('aria-busy');
    if(tile.dataset.openWhenReady && tile===document.activeElement)openImage(tile);
    delete tile.dataset.openWhenReady;
  }catch{
    if(!visible())return;
    tile.disabled=true;
    tile.removeAttribute('aria-busy');
    message.textContent='Unavailable';
    tile.setAttribute('aria-label',tile.getAttribute('aria-label').replace(/^Open image/,'Unavailable image'));
  }
}
const imageObserver=new IntersectionObserver(entries=>{
  for(const {target:tile,isIntersecting} of entries){
    if(isIntersecting){
      visibleImages.add(tile);
      imageQueue=imageQueue.then(()=>loadTile(tile));
    }else{
      visibleImages.delete(tile);
      delete tile.dataset.openWhenReady;
      tile.setAttribute('aria-busy','true');
      if(tile.disabled)tile.setAttribute('aria-label',tile.getAttribute('aria-label').replace(/^Unavailable image/,'Open image'));
      tile.disabled=false;
      const img=tile.querySelector('img');
      img.hidden=true;
      img.removeAttribute('src');
      const message=tile.querySelector('.image-thumb span');
      message.hidden=false;
      message.textContent='Loading…';
    }
  }
},{root:$('#composition-dialog')});
const imageDialog=$('#image-dialog'), original=$('#image-original'), frame=$('#image-frame');
function zoomImage(actual){
  frame.classList.toggle('actual',actual);
  const zoom=$('#image-zoom');
  zoom.textContent=actual?'Fit':'1:1';
  zoom.title=actual?'Fit to panel':'Show at actual size';
  zoom.setAttribute('aria-label',zoom.title);
}
function openImage(tile){
  if(tile.hasAttribute('aria-busy')){
    tile.dataset.openWhenReady='true';
    tile.focus({preventScroll:true});
    return;
  }
  original.src=tile.querySelector('img').src;
  original.alt=tile.getAttribute('aria-label').replace(/^Open image/,'Image');
  $('#image-title').textContent=tile.dataset.title;
  $('#image-info').textContent=tile.dataset.info+' · '+tile.querySelector('.image-size').textContent+' px';
  zoomImage(false);
  imageDialog.showModal();
  frame.scrollTo(0,0);
}
$('#image-zoom').addEventListener('click',()=>zoomImage(!frame.classList.contains('actual')));
original.addEventListener('click',event=>{
  const x=event.offsetX/original.width, y=event.offsetY/original.height;
  zoomImage(!frame.classList.contains('actual'));
  frame.scrollTo(x*original.width-frame.clientWidth/2,y*original.height-frame.clientHeight/2);
});
$('#close-image').addEventListener('click',()=>imageDialog.close());
imageDialog.addEventListener('close',()=>{
  original.removeAttribute('src');
  if($('#composition-dialog').open)compositionDetails();
});
$('#composition-details').addEventListener('click',event=>{
  const tile=event.target.closest('button[data-image-id]');
  if(tile){openImage(tile);return;}
  const side=event.target.closest('button[data-reading]');
  if(side){
    inspectedCompositionStep=Number(side.dataset.reading);
    compositionDetails();
    return;
  }
  const button=event.target.closest('button[data-source-id]');
  if(button)openSource(button);
});
$('#source-back').addEventListener('click',closeSource);
$('#composition-dialog').addEventListener('cancel',event=>{
  if(sourcePreview){event.preventDefault();closeSource();}
});
$('#close-composition').addEventListener('click',()=>$('#composition-dialog').close());
$('#composition-dialog').addEventListener('close',()=>{
  imageObserver.disconnect();
  $('#composition-details').replaceChildren();
  closeSource();
  document.getElementById(compositionTrigger)?.focus({preventScroll:true});
  compositionTrigger = null;
  inspectedCompositionStep = null;
});
const layoutObserver=new ResizeObserver(()=>{drawPlot();redrawList();});
layoutObserver.observe(main);
function resizedPanel(){cancelPlot();render();}
wide.addEventListener('change',resizedPanel);
window.addEventListener('popstate',()=>{if(!localNavigation && state.session){cancelPlot();readUrl();render();if(state.view==='activity')ActivityExplorer.restoreFocus();}},duringMount);
function setStatus(text,live,description='') {
  $('#status').dataset.state=live?'live':'offline';
  $('#status').title=description;
  const label=$('#status').lastElementChild;
  if(label.textContent!==text)label.textContent=text;
}
let refreshTimer, refreshActive=false, revision=null, reloading=false;
let feedbackTimer, confirmReload=appHost?.reopened;
const reloadButton=$('#reload-inspector'), reloadFeedback=$('#reload-feedback');
reloadButton.title=hosted?'Reload installed inspector and restart its MCP server':'Reload browser preview';
reloadButton.setAttribute('aria-label',reloadButton.title);
function reloadNotice(message,error=false) {
  clearTimeout(feedbackTimer);
  reloadFeedback.textContent=message;
  reloadFeedback.dataset.state=error?'error':'';
  if(message)feedbackTimer=setTimeout(()=>{reloadFeedback.textContent='';},error?10000:4500);
}
function reloadRoute() {
  if(state.session) {
    saveUrl();
    if(state.view==='overview' && state.selected===last()?.index) {
      const url=routeUrl();
      url.searchParams.delete('request');
      writeRoute(url,routeMemo());
    }
  }
  return {address:routeUrl().href,memo:routeMemo(),theme:themeMode,showReplies};
}
reloadButton.addEventListener('click',async()=>{
  if(reloading)return;
  reloading=true;clearTimeout(refreshTimer);
  reloadButton.setAttribute('aria-busy','true');
  reloadNotice('');
  setStatus('Reloading',false);
  $('#status').dataset.state='busy';
  try {
    if(hosted)await appHost.reload(reloadRoute());
    else {
      const response=await fetch('/',{method:'HEAD',cache:'no-store'});
      if(!response.ok)throw Error('The local preview is unavailable.');
      reloadRoute();location.reload();
    }
  } catch(error) {
    if(appHost?.closed)return;
    reloading=false;reloadButton.setAttribute('aria-busy','false');
    const help=hosted?'Reopen Session inspector from this chat and retry.':'Check the local preview and retry.';
    reloadNotice(error?.message && !['Failed to fetch','The app host declined the request','App host timed out'].includes(error.message)?error.message:help,true);
    setStatus('Retrying',false);refresh();
  }
});
function confirmPanel() {
  if(!confirmReload)return;
  confirmReload=false;
  const label=appHost.restoreError || 'Inspector and MCP reloaded · v'+document.documentElement.dataset.version;
  reloadNotice(label,!!appHost.restoreError);reloadButton.focus({preventScroll:true});
}
function hostStatus(status) {
  const states={
    connecting:['Connecting','Waiting for the chat to open the inspector…'],
    waiting:['Waiting','Waiting for the first session measurement…'],
    unbound:['No session','Open Session Inspector from a local Codex chat to see its session.'],
    expired:['Expired','Reopen Session Inspector from this chat to resume live updates.']
  };
  const [label,detail]=states[status] || ['Retrying','Waiting for session data from Codex…'];
  setStatus(label,false,detail);
  if(!state.session)main.innerHTML=`<p class="placeholder">${detail}</p>`;
}
function refreshPreview(response) {
  const version=response.headers.get('X-Inspector-Frontend');
  const marker=document.querySelector('meta[name="inspector-frontend"]');
  if(!version || !marker || marker.content===version)return false;
  const [page,styles]=version.split('.');
  if(page!==marker.content.split('.')[0]) {
    reloadRoute();
    location.reload();
    return true;
  }
  for(const link of document.querySelectorAll('link[rel="stylesheet"]')) {
    const url=new URL(link.href);
    if(url.origin===location.origin) {
      url.searchParams.set('v',styles);
      link.href=url.href;
    }
  }
  marker.content=version;
  return false;
}

async function refresh() {
  if(reloading || refreshActive || appHost?.closed)return;
  clearTimeout(refreshTimer);refreshActive=true;
  try {
    let data, nextRevision=null;
    if(hosted) {
      const result=await appHost.read(revision);
      if(reloading || appHost.closed)return;
      if(result.status==='unchanged' && state.session) {setStatus('Live',true);return;}
      if(result.status!=='snapshot') {hostStatus(result.status);if(result.status==='waiting')confirmPanel();return;}
      data=result.snapshot;nextRevision=result.revision;
    } else {
      const response=await fetch('/api/session',{cache:'no-store'});
      if(reloading)return;
      if(refreshPreview(response))return;
      if(!response.ok)throw Error('Session temporarily unavailable');
      data=await response.json();
    }
    if(reloading || appHost?.closed)return;
    if(!Array.isArray(data.steps)) {
      setStatus('Update needed',false);
      if(!state.session)main.innerHTML='<p class="placeholder">Waiting for the local service to provide model steps.</p>';
      return;
    }
    const nextAppearance = JSON.stringify([data.theme,data.palettes]);
    if (appearanceKey !== nextAppearance) {
      appearanceKey = nextAppearance;
      hostTheme = ['light','dark'].includes(data.theme) ? data.theme : 'system';
      hostPalettes = data.palettes;
      applyTheme();
    }
    const sig=nextRevision || [data.threadId,data.title,data.window,data.requests?.length,data.steps.length,data.updatedAt,data.historyRevision].join('|');
    const tappingPlot=state.view==='overview' && lastPlotTap && performance.now()-lastPlotTap.time<550;
    if(sig!==state.signature && !heldArrow && !plotGesture && !tappingPlot){
      const first=!state.session, focus=focusToken(), scroller=$('.evidence-body'), scroll=scroller?.scrollTop;
      const followLatest = state.view==='overview' && state.selected!=null &&
        state.session?.threadId===data.threadId && state.selected===last()?.index;
      if(state.view==='activity')ActivityExplorer.capture();
      indexSteps(data);state.signature=sig;state.session=data;
      for (const row of data.steps) if (row.model) modelColor(row.model);
      const eventId = state.view==='request' ? canonicalEvent(state.eventId || routeUrl().searchParams.get('event')) : null;
      const owner = eventOwners.get(eventId);
      const current = followLatest ? last() : owner || selected();
      if(first || !current)readUrl();
      else if(current.index!==state.selected || (owner && eventId!==state.eventId)) {
        state.selected=current.index;
        if(owner) state.eventId=eventId;
        replaceSelectionInUrl();
      }
      render();
      if(focus)document.querySelector(focus)?.focus({preventScroll:true});
      if(scroll!=null && $('.evidence-body'))$('.evidence-body').scrollTop=scroll;
      if($('#session-dialog').open)sessionDetails();
      if($('#composition-dialog').open)compositionDetails();
    }
    if(sig===state.signature)revision=nextRevision;
    setStatus('Live',true);confirmPanel();
  } catch {
    if(!appHost?.closed && !reloading) {
      setStatus('Retrying',false);
      if(!state.session)main.innerHTML=hosted ? '<p class="placeholder">Waiting for the inspector connection to Codex…</p>' : '<p class="placeholder">Waiting for the local session service…</p>';
    }
  } finally {
    refreshActive=false;
    if(!appHost?.closed && !reloading)refreshTimer=setTimeout(refresh,2500);
  }
}
appHost?.events.addEventListener('binding',refresh);
appHost?.events.addEventListener('stop',()=>{
  imageObserver.disconnect();
  lifetime.abort();stopArrow(false);clearTimeout(refreshTimer);clearTimeout(feedbackTimer);layoutObserver.disconnect();releasePlot();
  systemTheme.removeEventListener('change',applyTheme);wide.removeEventListener('change',resizedPanel);
});
refresh();
