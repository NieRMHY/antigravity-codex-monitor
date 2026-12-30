import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import esbuild from 'esbuild';

const here = path.dirname(fileURLToPath(import.meta.url));
const outDir = path.resolve(here, '..', 'plugin', 'ui');
fs.mkdirSync(outDir, { recursive: true });

const built = await esbuild.build({
  stdin: { contents: fs.readFileSync(path.join(here, 'app.ts'), 'utf8'), resolveDir: here, sourcefile: 'app.ts', loader: 'ts' },
  tsconfigRaw: {},
  plugins: [{name: 'local-sdk', setup(build) {
    build.onResolve({ filter: /^@modelcontextprotocol\/ext-apps$/ }, () => ({path: 'sdk', namespace: 'local-sdk'}));
    build.onLoad({ filter: /.*/, namespace: 'local-sdk' }, () => ({contents: fs.readFileSync(path.join(here, 'node_modules/@modelcontextprotocol/ext-apps/dist/src/app-with-deps.js'), 'utf8'), loader: 'js'}));
  }}],
  bundle: true,
  format: 'iife',
  target: 'es2020',
  minify: true,
  write: false,
});

const js = built.outputFiles[0].text.replace(/<\/script>/gi, '<\\/script>');

// DeepSeek Harness desktop artwork, apps/desktop/resources/icon-windows.svg at 841f76d3c51966375ebed9b25512ebce4ac02079.
const dshIcon = fs.readFileSync(path.join(here, 'assets', 'dsh-windows.svg'), 'utf8');
const dshLicense = fs.readFileSync(path.join(here, 'assets', 'dsh-windows.LICENSE'), 'utf8');
// Lightweight mathematically seamless Endfield CAD broken-arc contours (~3 KB).
// Two-weight concentric standard circular arcs with staggered architectural voids, micro square anchor
// nodes, and center crosshairs — every element crossing y=0 or y=H is wrapped at y±H for exact repeat-y.
const makeContoursUri = (stroke, opacity) => {
  const W = 260;
  const H = 460;
  const op = parseFloat(opacity);
  const rad = d => (d * Math.PI) / 180;
  const f = n => n.toFixed(2);
  const wrapY = (cy, margin, draw) => {
    const out = [draw(cy)];
    if (cy - margin < 0) out.push(draw(cy + H));
    if (cy + margin > H) out.push(draw(cy - H));
    return out.join('');
  };
  const circle = (cx, cy, r, attrs = '') =>
    wrapY(cy, r, y => `<circle cx="${cx}" cy="${y}" r="${r}"${attrs}/>`);
  const arc = (cx, cy, r, a0, a1, attrs = '') => {
    let sweep = a1 - a0;
    while (sweep < 0) sweep += 360;
    const large = sweep > 180 ? 1 : 0;
    return wrapY(cy, r, y => {
      const x1 = cx + r * Math.cos(rad(a0));
      const y1 = y + r * Math.sin(rad(a0));
      const x2 = cx + r * Math.cos(rad(a1));
      const y2 = y + r * Math.sin(rad(a1));
      return `<path d="M${f(x1)} ${f(y1)}A${r} ${r} 0 ${large} 1 ${f(x2)} ${f(y2)}"${attrs}/>`;
    });
  };
  const cross = (cx, cy, s, attrs = '') =>
    wrapY(cy, s, y => `<path d="M${cx - s} ${y}h${s * 2}M${cx} ${y - s}v${s * 2}"${attrs}/>`);
  const node = (cx, cy, r, deg, fillOp) =>
    wrapY(cy, r + 4, y => {
      const x = cx + r * Math.cos(rad(deg)) - 1.5;
      const ny = y + r * Math.sin(rad(deg)) - 1.5;
      return `<rect x="${f(x)}" y="${f(ny)}" width="3" height="3" fill="${stroke}" fill-opacity="${fillOp}" stroke="none"/>`;
    });

  const faint = ` stroke-opacity="${(op * 0.62).toFixed(2)}" stroke-width="0.85"`;
  const mid = ` stroke-opacity="${(op * 0.96).toFixed(2)}" stroke-width="1"`;
  const bold = ` stroke-opacity="${Math.min(1, op * 1.38).toFixed(2)}" stroke-width="1.25"`;
  const nodeOp = Math.min(1, op * 1.7).toFixed(2);
  const crossAttr = ` stroke-opacity="${Math.min(1, op * 1.38).toFixed(2)}"`;

  const paths = [
    // Upper-right drafting cluster (210, 114)
    circle(210, 114, 52, faint),
    arc(210, 114, 80, 96, 278, bold),
    node(210, 114, 80, 96, nodeOp),
    node(210, 114, 80, 278, nodeOp),
    arc(210, 114, 80, 318, 42, faint),
    arc(210, 114, 108, 126, 266, mid),
    arc(210, 114, 108, 304, 24, mid),
    arc(210, 114, 108, 62, 98, faint),
    arc(210, 114, 136, 152, 248, mid),
    arc(210, 114, 136, 286, 352, mid),
    arc(210, 114, 136, 36, 114, faint),
    arc(210, 114, 164, 178, 258, faint),
    arc(210, 114, 164, 308, 46, faint),
    cross(210, 114, 6, crossAttr),

    // Lower-left drafting cluster (64, 348)
    circle(64, 348, 52, faint),
    arc(64, 348, 80, 274, 98, bold),
    node(64, 348, 80, 274, nodeOp),
    node(64, 348, 80, 98, nodeOp),
    arc(64, 348, 80, 142, 224, faint),
    arc(64, 348, 108, 308, 86, mid),
    arc(64, 348, 108, 128, 208, mid),
    arc(64, 348, 108, 246, 280, faint),
    arc(64, 348, 136, 332, 68, mid),
    arc(64, 348, 136, 108, 178, mid),
    arc(64, 348, 136, 220, 294, faint),
    arc(64, 348, 164, 352, 74, faint),
    arc(64, 348, 164, 132, 218, faint),
    cross(64, 348, 6, crossAttr),
  ].join('');

  return 'data:image/svg+xml,' + encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" fill="none" stroke="${stroke}" stroke-opacity="${opacity}" stroke-width="1">${paths}</svg>`
  );
};
const efContoursLight = makeContoursUri('#ffffff', '0.56');
const efContoursDark = makeContoursUri('#fffa00', '0.34');
const syntaxLicense = fs.readFileSync(path.join(here, 'node_modules/highlight.js/LICENSE'), 'utf8');
// Load fonts via native CSS @font-face (off-main-thread decode, zero <head> JS blocking).
// Omit unused Google Sans Latin/Italic to keep MCP HTML payload compact and fast.
const fontFacesCss = [
  ['Noto Sans SC UI', 'noto-sans-sc-ui.woff2', '100 900', 'normal', ''],
  ['Saira', 'Saira-var.woff2', '100 900', 'normal', '50% 125%'],
].map(([family, file, weight, style, stretch]) => {
  const b64 = fs.readFileSync(path.join(here, 'assets', 'fonts', file)).toString('base64');
  return `@font-face{font-family:"${family}";src:url("data:font/woff2;base64,${b64}") format("woff2");font-weight:${weight};font-style:${style};${stretch ? `font-stretch:${stretch};` : ''}font-display:swap;}`;
}).join('\n');
const bolt = '<svg viewBox="0 0 20 20" aria-hidden="true"><path fill="currentColor" d="M11.8 1.8 4 11.2a.7.7 0 0 0 .54 1.15h4.02L7.8 18a.4.4 0 0 0 .7.32l7.62-9.55a.7.7 0 0 0-.55-1.14h-4.03l.95-5.48a.4.4 0 0 0-.69-.35Z"/></svg>';
const dshSilhouette = dshIcon.match(/<path d="(M968\.002[^"]+)"/)?.[1];
if (!dshSilhouette) throw new Error('Missing DSH routing icon');
const arrow = '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 10h11m-4-4 4 4-4 4"/></svg>';
const pickerChevron = '<svg viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="m4 6 4 4 4-4"/></svg>';
const languageIcon = '<svg class="language-globe" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.45" aria-hidden="true"><circle cx="10" cy="10" r="7.4"/><ellipse cx="10" cy="10" rx="3.3" ry="7.4"/><path d="M2.6 10h14.8"/></svg>';
const toolbarIcon = path => `<svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>`;
const settingsClose = '<form method="dialog"><button class="choice-later" aria-label="关闭" title="关闭"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.8" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg></button></form>';
const workspaceIcon = toolbarIcon('M2.5 5A1.5 1.5 0 0 1 4 3.5h4l2 2H16A1.5 1.5 0 0 1 17.5 7v8a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 15Z');
const slidersIcon = '<svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><path d="M3 6h3m4 0h7M3 14h7m4 0h3"/><circle cx="8" cy="6" r="2"/><circle cx="12" cy="14" r="2"/></svg>';
const trashIcon = '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 5.5h13M7.5 5.5V4A1 1 0 0 1 8.5 3h3a1 1 0 0 1 1 1v1.5M5.5 5.5l.7 10.4A1.3 1.3 0 0 0 7.5 17h5a1.3 1.3 0 0 0 1.3-1.1l.7-10.4M8.5 8.5v5M11.5 8.5v5"/></svg>';
const fastTrack = (icon = '') => `<span class="fast-track" aria-hidden="true"><span class="fast-particles"><i></i><i></i><i></i><i></i><i></i><i></i></span><span class="fast-thumb">${icon}</span></span>`;
const fastControl = (label) => `<span class="fast-group">
  <button type="button" class="fast-switch" role="switch" aria-label="${label}" aria-checked="false" id="choice-fast">
    ${fastTrack(bolt)}<span class="fast-word">Fast</span>
  </button>
</span>`;

const css = `
:root, [data-theme="light"], [data-theme="light"] [data-executor="codex"] {
  --canvas: #faf9f5;
  --surface: #ffffff;
  --surface-warm: #f3f1ea;
  --surface-subtle: #f6f4ee;
  --bubble-ag: #efece3;
  --bubble-ag-border: #e3dfd2;
  --border: #e7e4db;
  --border-soft: #efede6;
  --ink: #24221f;
  --ink-2: #66625a;
  --ink-3: #8d887e;
  --clay: #c96442;
  --clay-soft: rgba(201, 100, 66, 0.11);
  --ag-accent: #5268a8;
  --ag-soft: rgba(82, 104, 168, 0.11);
  --sage: #2e7d5b;
  --sage-soft: rgba(46, 125, 91, 0.11);
  --amber: #b36b1d;
  --amber-soft: rgba(179, 107, 29, 0.12);
  --crimson: #c2413a;
  --crimson-soft: rgba(194, 65, 58, 0.11);
  --code-bg: #f4f2ec;
  --shadow-sm: 0 1px 2px rgba(28, 25, 21, 0.04);
  --chinese: "Noto Sans SC UI", "Noto Sans SC", "Source Han Sans SC", "Noto Sans CJK SC", "PingFang SC", "Microsoft YaHei";
  --sans: "Google Sans", var(--chinese), system-ui, sans-serif;
  --mono: "Cascadia Code", "JetBrains Mono", ui-monospace, Consolas, var(--chinese), monospace;
}

[data-theme="dark"], [data-theme="dark"] [data-executor="codex"] {
  --canvas: #1c1b18;
  --surface: #252420;
  --surface-warm: #2c2a25;
  --surface-subtle: #21201c;
  --bubble-ag: #2d2b25;
  --bubble-ag-border: #3a372f;
  --border: #33312b;
  --border-soft: #2a2823;
  --ink: #eceae3;
  --ink-2: #a5a096;
  --ink-3: #7c776e;
  --clay: #de7d5c;
  --clay-soft: rgba(222, 125, 92, 0.15);
  --ag-accent: #8ca4e8;
  --ag-soft: rgba(140, 164, 232, 0.14);
  --sage: #58b88d;
  --sage-soft: rgba(88, 184, 141, 0.14);
  --amber: #e3a24c;
  --amber-soft: rgba(227, 162, 76, 0.15);
  --crimson: #e0716a;
  --crimson-soft: rgba(224, 113, 106, 0.15);
  --code-bg: #181714;
  --shadow-sm: 0 1px 3px rgba(0, 0, 0, 0.22);
}

[data-theme="light"][data-route="dsh"], [data-theme="light"] [data-executor="dsh"] {
  --canvas: #f5f8fc; --surface: #fff; --surface-subtle: #eff4fa; --surface-warm: #e6eef8;
  --code-bg: #edf2f8; --bubble-ag: #e6eef9; --bubble-ag-border: #c9daee;
  --ink: #152033; --ink-2: #4b5d77; --ink-3: #566882; --border: #d5dfec; --border-soft: #e4ecf5;
  --clay: #2563eb; --accent-text: #1d4ed8; --clay-soft: #dce9fc;
  --sage: #1c6b4a; --crimson: #b1352f; --amber: #9a5b13; --ag-accent: #43599a;
}
[data-theme="dark"][data-route="dsh"], [data-theme="dark"] [data-executor="dsh"] {
  --canvas: #0f1520; --surface: #161f2e; --surface-subtle: #131b28; --surface-warm: #1d283b;
  --code-bg: #0b101a; --bubble-ag: #1b2639; --bubble-ag-border: #2c3e5c;
  --ink: #e8eef7; --ink-2: #9fb0c7; --ink-3: #7b8fa9; --border: #263449; --border-soft: #1d2839;
  --clay: #4d8bff; --accent-text: #79aaff; --clay-soft: #1d3152; --ag-accent: #8ca4e8;
}
[data-executor="codex"] { --accent-text: var(--clay); }
[data-executor] { color: var(--ink); }
[data-route="dsh"] .chat-header { box-shadow: inset 0 2px var(--clay); }
[data-executor="dsh"] .reply-card { border-left: 2px solid var(--clay); }
[data-executor="dsh"] .trace-drawer { background: var(--surface-subtle); }
[data-executor="dsh"] .live-chip, [data-executor="dsh"] .avatar-cx, [data-executor="dsh"] .mini-dsh { color: var(--accent-text); }
[hidden] { display: none !important; }
.route-control, .route-options, .fast-group, .fast-switch { display: inline-flex; align-items: center; }
.route-control { gap: 8px; font: 12px var(--sans); white-space: nowrap; color: var(--ink-2); }
.route-options { gap: 2px; padding: 3px; border-radius: 999px; background: var(--surface-warm); box-shadow: inset 0 0 0 1px var(--border-soft); }
.route-options button, .fast-switch, .speed-reset, .choice-later, .reopen-choice, .retry-detect { color: var(--ink-2); border: 0; background: transparent; font: inherit; cursor: pointer; border-radius: 999px; }
.route-dsh-icon { width: 14px; height: 14px; vertical-align: -2px; margin-right: 3px; }
.route-options button { padding: 5px 10px; transition: color .16s, background .16s, box-shadow .16s; }
.route-options button[aria-pressed="true"] { background: var(--surface); color: var(--accent-text,var(--clay)); box-shadow: 0 1px 4px #0002; font-weight: 650; }
.route-options button:hover:enabled, .choice-later:hover, .speed-reset:hover { background: var(--surface); color: var(--ink); }
.fast-group { gap: 1px; }
.fast-switch { gap: 5px; font: 600 12px var(--sans); padding: 3px; }
.fast-track { --track-width: 46px; position: relative; display: flex; align-items: center; flex: none; width: var(--track-width); height: 21px; padding: 2px; border-radius: 99px; background: var(--surface-warm); box-shadow: inset 0 0 0 1px var(--border); transition: background .18s; }
.fast-thumb { display: grid; place-items: center; width: 17px; height: 17px; border-radius: 50%; color: var(--ink-2); background: var(--surface); box-shadow: 0 1px 3px #0002; transition: transform .18s ease-out,color .18s; }
.fast-thumb svg { width: 13px; height: 13px; }
.fast-switch[aria-checked="true"] .fast-track { background: #bf603c; box-shadow: none; }
.fast-switch[aria-checked="true"] .fast-thumb { transform: translateX(calc(var(--track-width) - 21px)); background: #fff8ec; color: #a34b28; }
.fast-switch:hover:enabled .fast-track { outline: 2px solid var(--clay-soft); }
.speed-reset { padding: 2px 4px; white-space: nowrap; font-size: 11px; }
.choice { box-sizing: border-box; width: min(420px,calc(100% - 24px)); max-height: calc(100% - 24px); overflow-y: auto; padding: clamp(18px,4vw,28px); border-radius: 26px; border: 1px solid var(--border); color: var(--ink); background: radial-gradient(ellipse at 2% 0%,var(--clay-soft),transparent 44%),var(--surface); box-shadow: 0 20px 80px #16172138,0 4px 14px #1b151615; }
.choice::backdrop { background: rgba(32,30,35,.28); backdrop-filter: blur(5px); }
[data-theme="dark"] .choice::backdrop { background: rgba(8,10,15,.52); }
.choice[open] { animation: arrive-choice .2s ease-out both; }
@keyframes arrive-choice { from { opacity: 0; transform: translateY(6px) scale(.985); } to { opacity: 1; transform: none; } }
.choice-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.choice-origin { display: inline-flex; align-items: center; gap: 8px; font: 600 12px var(--sans); color: var(--ink-2); }
.choice-origin-icon { width: 27px; height: 27px; background: #fff; display: grid; place-items: center; border: 1px solid var(--border-soft); border-radius: 50%; }
.choice-origin-icon svg { width: 17px; height: 17px; }
.choice-later { padding: 5px 8px; font-size: 12px; }
.choice h2 { margin: 18px 0 8px; font: 600 clamp(23px,4.5vw,28px)/1.22 var(--sans); letter-spacing: -.035em; outline: none !important; }
.choice-summary { display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; margin: 0 0 20px; color: var(--ink-2); font: 13px/1.65 var(--sans); }
.choice-actions { display: grid; gap: 9px; }
.choice-pick { --tone: #9f4d2c; --wash: #f8eee5; --rim: #e9cbb8; display: flex; align-items: center; gap: 12px; width: 100%; padding: 12px 14px; text-align: left; color: var(--ink); background: linear-gradient(105deg,var(--wash),var(--surface)); border: 1px solid var(--rim); border-radius: 17px; cursor: pointer; transition: transform .16s, box-shadow .16s, border-color .16s; }
.choice-pick[data-pick="dsh"] { --tone: #265bb6; --wash: #eaf2ff; --rim: #cadbf1; }
[data-theme="dark"] .choice-pick { --tone: #eeaa89; --wash: #392d27; --rim: #554138; }
[data-theme="dark"] .choice-pick[data-pick="dsh"] { --tone: #8ab5ff; --wash: #203049; --rim: #344963; }
.pick-medal, .pick-arrow { border-radius: 50%; display: grid; place-items: center; color: var(--tone); }
.pick-medal { width: 37px; height: 37px; background: var(--surface); box-shadow: 0 1px 4px #0001; }
.pick-medal svg { width: 24px; height: 24px; }
#choice-dsh { background: none; box-shadow: none; }
#choice-dsh svg { width: 37px; height: 37px; }
.pick-name { flex: 1; font: 600 16px var(--sans); }
.pick-name small { display: block; font: 11px/1.5 var(--sans); color: var(--ink-2); }
.pick-arrow { width: 27px; height: 27px; background: var(--wash); transition: transform .16s; }
.pick-arrow svg { width: 16px; height: 16px; }
.choice-pick:hover:enabled { transform: translateY(-1px); border-color: var(--tone); box-shadow: 0 4px 12px #0001; }
.choice-pick:hover:enabled .pick-arrow { transform: translateX(2px); }
.choice button:disabled, .route-control button:disabled { opacity: .55; cursor: default; }
.choice-foot { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; margin-top: 14px; color: var(--ink-2); font: 12px var(--sans); }
.choice-foot .fast-group { margin-inline-start: auto; }
:is(#choice-effort, #choice-dsh-settings), #cancel-pending { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
:is(#choice-effort, #choice-dsh-settings) {
  min-height: 34px; padding: 6px 11px; border-radius: 12px; border: 1px solid color-mix(in srgb, var(--clay) 23%, var(--border-soft));
  background: var(--clay-soft); color: color-mix(in srgb, var(--clay) 65%, var(--ink)); font: 600 13px/1.4 var(--sans);
}
:is(#choice-effort, #choice-dsh-settings):hover:enabled { border-color: var(--clay); }
:is(#choice-effort, #choice-dsh-settings) svg, #cancel-pending svg { width: 16px; height: 16px; flex: none; }
@media (max-width: 360px) {
  .choice-foot { column-gap: 6px; }
  :is(#choice-effort, #choice-dsh-settings) { padding-inline: 8px; font-size: 12px; }
}
.choice-footer { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 14px; padding-top: 8px; border-top: 1px solid var(--border-soft); }
#cancel-pending { margin-inline-start: -5px; min-height: 30px; padding: 4px 5px; border: 0; border-radius: 8px; background: transparent; color: var(--ink-2); font: 12px/1.4 var(--sans); }
#cancel-pending:hover:enabled { color: var(--crimson); background: var(--crimson-soft); }
.choice-note { margin: 14px 0 0; color: var(--ink-2); font-size: 12px; }
.choice-notice:not(:empty) { margin-top: 10px; color: var(--ink-2); font-size: 12px; }
.reopen-choice { margin: 6px 12px; align-self: flex-start; padding: 6px 12px; background: var(--clay-soft); color: var(--ink); }
@media (prefers-reduced-motion: reduce) {
  .choice[open], .choice-pick, .pick-arrow, .fast-thumb, .fast-track, .route-options button { animation: none; transition: none; }
}
.run-fast { display: inline-flex; vertical-align: -2px; margin-inline-start: 4px; color: #111; border-radius: 4px; }
.run-fast svg { width: 13px; height: 13px; }
[data-theme="dark"] .run-fast { background: #eee9df; }
.route-notice, .mixed-route { padding: 5px 12px; font: 12px/1.5 var(--sans); overflow-wrap: anywhere; }
.route-notice { color: var(--ink-2); }
.update-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 5px 12px; padding: 7px 12px; color: var(--ink); background: var(--surface-subtle); border-bottom: 1px solid var(--border); font: 12px/1.55 var(--sans); }
.update-bar > :first-child { flex: 1 1 150px; min-width: 0; overflow-wrap: anywhere; }
.update-bar button { font: 600 12px/1.4 var(--sans); color: var(--ag-accent); background: var(--surface); border: 1px solid var(--border); border-radius: 6px; padding: 4px 9px; cursor: pointer; }
.update-bar button:focus-visible { outline: 2px solid var(--ag-accent); outline-offset: 2px; }
.major-upgrade { background: var(--ag-soft); }
.major-upgrade strong { display: block; }
.release-dialog { width: min(390px,calc(100% - 24px)); }
.release-edition, .release-section, .release-buttons { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
.release-edition { color: var(--ink-2); font: 600 12px/1.5 var(--sans); }
.release-edition small { font: 11px/1.5 var(--sans); }
.release-dialog h2 { margin: 8px 0 21px; font: 500 clamp(36px,9vw,48px)/1.08 var(--sans); letter-spacing: -.045em; overflow-wrap: anywhere; }
.release-section { padding-top: 13px; border-top: 1px solid var(--border); font: 600 13px/1.6 var(--sans); }
.release-section a { color: var(--ink-2); font: 12px/1.6 var(--sans); text-underline-offset: 3px; }
.release-notes { margin: 8px 0 0; padding-inline-start: 17px; font: 14px/1.65 var(--sans); overflow-wrap: anywhere; }
.release-notes li { padding-inline-start: 2px; margin-block: 5px; }
.release-notes li::marker { color: var(--clay); font-size: .8em; }
.release-buttons { justify-content: flex-end; margin-top: 22px; }
.release-buttons button { flex: 1 1 auto; min-height: 40px; padding: 8px 12px; border: 1px solid var(--border); border-radius: 12px; font: 600 13px/1.4 var(--sans); cursor: pointer; }
.release-later { background: var(--surface); color: var(--ink-2); }
.release-later:hover { color: var(--ink); background: var(--surface-warm); }
.release-buttons .release-install { background: var(--ink); color: var(--surface); border-color: var(--ink); }
.release-install:hover { opacity: .88; }
.cli-footer { display: flex; align-items: center; justify-content: space-between; flex: none; gap: 4px; padding: 4px 12px; border-top: 1px solid var(--border-soft); color: var(--ink-2); font: 11px/1.4 var(--sans); }
.cli-badge { min-width: 0; display: inline-flex; align-items: center; flex-wrap: wrap; gap: 2px 7px; padding: 4px 9px; min-height: 25px; border-radius: 8px; border: 1px solid var(--border); background: var(--surface); color: var(--ink-2); cursor: pointer; font: 600 12px/1.4 var(--sans); font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.cli-badge::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.cli-badge[data-tone="new"] { color: var(--sage); background: var(--sage-soft); border-color: transparent; }
.cli-badge[data-tone="old"] { color: var(--crimson); background: var(--crimson-soft); border-color: transparent; }
.cli-badge:hover, .cli-badge:focus-visible { border-color: currentColor; }
.cli-badge strong:not(:empty) { padding-inline-start: 7px; border-inline-start: 1px solid currentColor; }
.cli-footer small { flex: none; font: inherit; }
.release-cli { margin: 0 0 16px; font: 13px/1.55 var(--sans); overflow-wrap: anywhere; }
.cli-requirement { padding: 10px 12px; background: var(--crimson-soft); border-inline-start: 3px solid var(--crimson); border-radius: 3px 10px 10px 3px; }
.cli-requirement strong { display: block; font: 700 14px/1.55 var(--sans); color: #ac302b; }
[data-theme="dark"] .cli-requirement strong { color: #ff948c; }
.cli-requirement em { display: block; color: var(--ink); font-style: normal; font-weight: 600; margin-top: 4px; }
.cli-detail, .cli-auto { margin-top: 10px; }
.cli-detail { color: var(--ink-2); }
.cli-update-row { display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap; margin-top: 12px; font-weight: 600; }
#cli-versions { display: grid; gap: 4px; font-variant-numeric: tabular-nums; }
#cli-terminal { font-size: 12px; color: var(--ink-2); }
.cli-update-row button { border: 1px solid var(--border); background: var(--surface); color: var(--ink); padding: 6px 10px; border-radius: 9px; font: 600 12px/1.5 var(--sans); cursor: pointer; }
.cli-update-row button:hover:enabled { background: var(--surface-warm); }
.cli-auto { display: flex; align-items: center; gap: 7px; cursor: pointer; }
.cli-auto input { margin: 0; width: 16px; height: 16px; accent-color: var(--sage); flex-shrink: 0; }
.cli-result:not(:empty) { margin-top: 8px; font-weight: 600; color: var(--ink); }
.mixed-route { color: var(--accent-text,var(--clay)); background: var(--clay-soft); }
.retry-detect { text-decoration: underline; color: var(--ink); }
:focus-visible { outline: 2px solid var(--accent-text,var(--clay)) !important; outline-offset: 2px; }
@media (max-width: 780px) {
  .chat-header:has(.route-control:not([hidden])) .thread-meta { display: none; }
}
@media (max-width: 480px) {
  .shell .chat-header { padding: 8px 10px; gap: 3px; }
  .shell .header-controls { gap: 3px; }
  .shell .chat-scroll { --feed-top: 12px; padding: 0 12px 28px; }
  .shell .exec-align-left { padding-left: 0; }
  .follow-long { display: none; }
  .route-control { gap: 3px; }
  .route-options button { padding: 5px 7px; }
  .route-control > .route-label, .route-control .fast-word { display: none; }
}
@media (max-width: 380px) {
  .shell .chat-header { padding-inline: 7px; }
  .shell .header-controls .icon-btn { width: 25px; }
}
* { box-sizing: border-box; }
:where(button, input, select, textarea, option), pre > code { font-family: inherit; }
html, body {
  margin: 0; height: 100%;
  background: var(--canvas); color: var(--ink);
  font-family: var(--sans); font-size: 13.5px; line-height: 1.62;
  -webkit-font-smoothing: antialiased;
}

.shell {
  display: grid;
  grid-template-columns: 248px minmax(0, 1fr);
  height: 100vh;
  overflow: hidden;
}
.compact-switcher { display:block; flex:0 0 0; min-height:0; padding:0 12px; }
@media (max-width: 780px) {
  .shell { grid-template-columns: 1fr; }
  .shell > .sidebar { display: none; }
}

.task-picker { width: 100%; min-width: 0; position: relative; z-index: 3; }
.task-picker > summary { list-style: none; display: flex; align-items: center; gap: 9px; padding: 7px 11px; border-radius: 14px; background: var(--surface-warm); color: var(--ink); font: 12px/1.45 var(--sans); cursor: pointer; }
.task-picker > summary::-webkit-details-marker { display: none; }
.task-picker > summary::after { content: ''; width: 6px; height: 6px; margin: -3px 2px 0 0; border: solid var(--ink-2); border-width: 0 1.5px 1.5px 0; transform: rotate(45deg); flex: none; }
.task-picker[open] > summary::after { transform: translateY(3px) rotate(225deg); }
.task-trigger-title, .task-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.task-trigger-title { flex: 1; min-width: 0; }
.task-count { color: var(--ink-2); white-space: nowrap; }
.task-options { position: absolute; inset: calc(100% + 5px) 0 auto; max-height: min(55vh,390px); overflow: auto; overscroll-behavior: contain; padding: 6px; background: var(--surface); color: var(--ink); border: 1px solid var(--border); border-radius: 17px; box-shadow: 0 10px 32px #17181f23; scrollbar-width: thin; scrollbar-color: var(--border) transparent; }
.history-tools { display:flex; gap:8px; align-items:center; padding:4px 3px 8px; }
.history-tools input { min-width:0; flex:1; }
.older-events { background:var(--surface); color:var(--ink-2); font:inherit; border:1px solid var(--border); border-radius:8px; padding:4px 6px; }
.older-events { cursor:pointer; margin:4px; }
.workspace-path { color:var(--ink-2); font-size:12px; overflow-wrap:anywhere; }
.workspace-path summary { cursor:pointer; }
.side-head .history-scope { margin-bottom:5px; }
.task-group { display: flex; align-items: center; gap: 6px; padding: 7px 8px; border-radius: 9px; color: var(--ink-2); font: 600 12px/1.45 var(--sans); list-style: none; cursor: pointer; user-select: none; }
.task-group::-webkit-details-marker { display: none; }
.task-group:hover { background: var(--surface-warm); }
.task-section[open] > .task-group .proj-chevron { transform: rotate(90deg); }
.task-section + .task-section { margin-top: 2px; }
.task-option { display: flex; align-items: center; width: 100%; gap: 9px; padding: 7px 9px; border: 0; border-radius: 11px; text-align: left; color: var(--ink); background: transparent; cursor: pointer; }
.task-option:hover, .task-option:focus-visible { background: var(--surface-warm); }
.task-option[aria-current="true"] { background: var(--clay-soft); }
.task-copy { min-width: 0; flex: 1; }
.task-title { display: block; font: 500 12px/1.4 var(--sans); }
.task-copy small { color: var(--ink-2); font: 10px/1.4 var(--sans); }
.task-avatar { width: 25px; height: 25px; flex: none; display: grid; place-items: center; border-radius: 9px; background: var(--surface-subtle); }
.task-picker .mini-icon { width: 16px; height: 16px; flex: none; }
.task-tick { width: 13px; color: var(--accent-text,var(--clay)); }
/* Full-height Claude-style warm sidebar */
.sidebar {
  background: var(--surface-subtle);
  border-right: 1px solid var(--border-soft);
  display: flex; flex-direction: column; overflow: hidden;
}
.side-brand {
  display: flex; align-items: center; gap: 11px;
  padding: 15px 14px 12px;
}
.brand-medallions {
  display: inline-flex; align-items: center; flex-shrink: 0;
}
.medal {
  width: 38px; height: 38px; border-radius: 999px;
  background: #ffffff;
  border: 1px solid var(--border);
  box-shadow: 0 2px 6px rgba(28, 25, 21, 0.07);
  display: grid; place-items: center;
  position: relative;
  overflow: hidden;
}
[data-theme="dark"] .medal-gpt { background: var(--surface); }
.medal-ag { z-index: 2; }
.medal-gpt {
  margin-left: -10px; z-index: 1;
  box-shadow: 0 0 0 2.5px var(--surface-subtle), 0 2px 6px rgba(28, 25, 21, 0.07);
  color: var(--ink);
}
.medal-ag img {
  width: 34px; height: 34px;
  object-fit: cover; display: block;
  transform: scale(1.16);
}
.medal-gpt svg { width: 22px; height: 22px; display: block; }
.brand-copy { display: flex; flex-direction: column; min-width: 0; line-height: 1.24; }
.brand-title {
  font-family: var(--sans); font-size: 15.5px; font-weight: 500;
  letter-spacing: -0.01em; color: var(--ink);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.brand-x { color: var(--ink-3); font-family: var(--sans); font-size: 12px; margin: 0 3px; font-weight: 400; }
.brand-sub { font-size: 11px; color: var(--ink-3); margin-top: 2px; letter-spacing: 0.02em; }

.side-head { padding: 4px 12px 10px; }
.search-field {
  position: relative; display: flex; align-items: center;
}
.search-icon {
  position: absolute; left: 10px; width: 13px; height: 13px; color: var(--ink-3); pointer-events: none;
}
.ctrl-input {
  width: 100%;
  background: var(--surface-warm); color: var(--ink);
  border: 1px solid transparent; border-radius: 9px;
  padding: 6px 10px 6px 30px; font-size: 12.5px; font-family: inherit;
  transition: background .15s, border-color .15s, box-shadow .15s;
}
.ctrl-input::placeholder { color: var(--ink-3); }
.ctrl-input:focus {
  outline: none; background: var(--surface);
  border-color: var(--border); box-shadow: var(--shadow-sm);
}
.ctrl-select {
  width: 100%;
  background: var(--surface-warm); color: var(--ink);
  border: 1px solid transparent; border-radius: 9px;
  padding: 6px 10px; font-size: 12.5px; font-family: inherit;
}
.ctrl-select:focus { outline: none; background: var(--surface); border-color: var(--border); }

.side-list { flex: 1; overflow-y: auto; padding: 2px 8px 14px; display: flex; flex-direction: column; gap: 6px; }
.proj-group { display: flex; flex-direction: column; }
.proj-head {
  display: flex; align-items: center; gap: 6px;
  padding: 6px 8px; border-radius: 8px;
  cursor: pointer; list-style: none; user-select: none;
  color: var(--ink-2); font-size: 12px; font-weight: 600;
  transition: background .14s, color .14s;
}
.proj-head::-webkit-details-marker { display: none; }
.proj-head:hover { background: var(--surface-warm); color: var(--ink); }
.proj-chevron { width: 12px; height: 12px; color: var(--ink-3); flex-shrink: 0; transition: transform .15s ease; }
.proj-group[open] > .proj-head .proj-chevron { transform: rotate(90deg); }
.proj-folder { width: 13px; height: 13px; color: var(--clay); opacity: 0.85; flex-shrink: 0; }
.proj-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.proj-count {
  font-size: 10.5px; font-family: var(--sans); color: var(--ink-3);
  padding: 0 5px; border-radius: 999px; background: var(--surface-warm);
}
.proj-items {
  display: flex; flex-direction: column; gap: 2px;
  padding: 3px 0 2px 12px; margin-left: 11px;
  border-left: 1px solid var(--border-soft);
}
.side-item {
  width: 100%; text-align: left; cursor: pointer;
  padding: 7px 9px; border-radius: 9px;
  border: 1px solid transparent; background: transparent; color: var(--ink);
  transition: background .14s;
}
.side-item:hover { background: var(--surface-warm); }
.side-item.active { background: var(--surface); border-color: var(--border-soft); box-shadow: var(--shadow-sm); }
.side-item-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.side-title { font-size: 12.5px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.status-dot { width: 6px; height: 6px; border-radius: 50%; flex-shrink: 0; }
.status-dot.running { background: var(--clay); animation: pulse 1.3s ease-in-out infinite; }
.status-dot.done { background: var(--sage); opacity: 0.55; }
.side-meta {
  display: flex; align-items: center; gap: 6px;
  font-size: 10.5px; color: var(--ink-3); margin-top: 3px;
  min-width: 0;
}
.side-meta-txt { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; min-width: 0; }
.dir-icons {
  display: inline-flex; align-items: center; gap: 2.5px;
  padding: 2px 5px; border-radius: 6px;
  background: var(--surface-warm); color: var(--ink-2);
  flex-shrink: 0;
}
.mini-icon { width: 11px; height: 11px; display: block; flex-shrink: 0; }
.mini-arrow { width: 9px; height: 9px; color: var(--ink-3); display: block; flex-shrink: 0; }
.empty-side { padding: 24px 10px; text-align: center; font-size: 12px; color: var(--ink-3); }

/* Single calm editorial header on chat pane */
.chat-pane { display: flex; flex-direction: column; overflow: hidden; min-width: 0; background: var(--canvas); }
.chat-header {
  z-index: 5;
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 11px 20px;
  background: color-mix(in srgb, var(--canvas) 88%, transparent);
  backdrop-filter: blur(10px);
  border-bottom: 1px solid var(--border-soft);
  flex-shrink: 0;
}
.thread-meta { min-width: 0; flex: 1; }
.thread-title-group { min-width: 0; }
.thread-title-row { display: flex; align-items: center; gap: 8px; }
.thread-name {
  font-family: var(--sans); font-size: 15.5px; font-weight: 500;
  color: var(--ink); letter-spacing: 0.01em;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.header-run-dot {
  width: 7px; height: 7px; border-radius: 50%; background: var(--clay);
  animation: pulse 1.2s ease-in-out infinite; flex-shrink: 0;
}
.thread-sub {
  font-size: 11.5px; color: var(--ink-3); margin-top: 1px;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}

.header-controls { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }

.follow-toggle {
  display: inline-flex; align-items: center; flex: none; gap: 5px; white-space: nowrap;
  min-height: 28px; padding: 3px 9px 3px 6px; border-radius: 9px;
  background: transparent; border: 1px solid transparent;
  color: var(--ink-2); font-size: 12px; font-family: inherit;
  cursor: pointer; transition: background .15s, color .15s;
}
.follow-glyph { display: block; flex: none; width: 18px; height: 18px; }
.follow-toggle[aria-pressed="true"] {
  color: var(--accent-text, var(--clay));
  background: var(--clay-soft);
  border-color: color-mix(in srgb, currentColor 19%, transparent);
}
.follow-toggle:hover { border-color: color-mix(in srgb, currentColor 42%, transparent); }

.icon-btn {
  width: 28px; height: 28px; border-radius: 8px;
  border: 1px solid transparent; background: transparent;
  color: var(--ink-2); display: grid; place-items: center;
  cursor: pointer; transition: background .15s, color .15s;
}
.update-anchor { position: relative; display: inline-flex; align-items: center; }
#release-toast {
  position: absolute; top: calc(100% + 6px); left: 50%; transform: translateX(-50%); z-index: 1;
  width: max-content; max-width: min(30ch, calc(100vw - 24px)); pointer-events: none;
  color: var(--ink); font: 12px/1.5 var(--sans); overflow-wrap: anywhere;
}
#release-toast:not(:empty) {
  padding: 6px 11px; border: 1px solid var(--border); border-radius: 10px;
  background: var(--surface); box-shadow: 0 4px 12px #0002;
}
@media (max-width: 780px) {
  #release-toast { left: auto; right: 0; transform: none; }
}
#check-update-btn { color:var(--accent-text,var(--clay)); display: inline-flex; align-items: center; width: auto; padding-inline: 8px; font: 12px var(--sans); white-space: nowrap; border-color: var(--border); }
#check-update-btn:focus-visible { outline: 2px solid var(--ag-accent); outline-offset: 2px; }
#check-update-btn:disabled { opacity: .6; cursor: default; }
.icon-btn:hover { background: var(--surface-warm); color: var(--ink); }
.icon-btn svg { width: 14px; height: 14px; transition: transform .5s ease; }
.icon-btn.spinning svg { transform: rotate(360deg); }

.chat-scroll { flex: 1; overflow-y: auto; overflow-anchor: none; padding: 0 16px 36px; }
.chat-feed { max-width: 740px; margin: 0 auto; padding-top: var(--feed-top, 18px); display: flex; flex-direction: column; gap: 24px; }
.round-pair { display: flex; flex-direction: column; gap: 16px; }

.msg-row { display: flex; width: 100%; }
.msg-row.from-right, .msg-row.from-ag { justify-content: flex-end; }
.msg-row.from-left, .msg-row.from-codex { justify-content: flex-start; }

.msg-col { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.ag-col { max-width: 86%; align-items: flex-end; }
.left-dispatch-col { max-width: 86%; align-items: flex-start; }
.codex-col { width: 100%; max-width: 94%; align-items: flex-start; }
.exec-right-col { width: 100%; max-width: 94%; align-items: flex-end; }

.speaker-line { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; font-size: 11.5px; color: var(--ink-3); }
.speaker-line.right { justify-content: flex-end; }
.avatar {
  width: 32px; height: 32px; border-radius: 999px;
  display: grid; place-items: center;
  flex-shrink: 0; border: 1px solid var(--border);
  box-shadow: var(--shadow-sm);
}
.avatar-svg { width: 20px; height: 20px; display: block; }
.avatar-ag { background: var(--surface); }
.avatar-cx { background: var(--surface); color: var(--ink); }
.speaker-name { font-weight: 600; color: var(--ink-2); }
.round-tag {
  padding: 1px 7px; border-radius: 999px; font-size: 10.5px;
  background: var(--ag-soft); color: var(--ag-accent); font-weight: 500;
}
.model-tag { min-width: 0; overflow-wrap: anywhere; font-family: var(--sans); font-size: 11px; color: var(--ink-2); }
.speaker-time { font-family: var(--sans); font-size: 10.5px; color: var(--ink-3); }
.live-chip {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 1px 8px; border-radius: 999px; font-size: 10.5px; font-weight: 600;
  background: var(--clay-soft); color: var(--clay);
}
.pulse-dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; animation: pulse 1.2s ease-in-out infinite; }
@keyframes pulse { 0%,100% { opacity: 1; transform: scale(1); } 50% { opacity: 0.3; transform: scale(1.4); } }

/* Dispatcher bubble (left for Codex, right for Antigravity) */
.bubble-dispatch {
  background: var(--bubble-ag);
  border: 1px solid var(--bubble-ag-border);
  padding: 11px 15px;
  color: var(--ink);
  width: 100%;
  box-shadow: var(--shadow-sm);
}
.bubble-right { border-radius: 16px 4px 16px 16px; }
.bubble-left { border-radius: 4px 16px 16px 16px; margin-left: 40px; width: calc(100% - 40px); }
.more-prompt {
  display: block; width: 100%; margin-top: 8px; padding: 7px 0 2px; text-align: start;
  background: none; border: 0; border-top: 1px solid var(--border);
  cursor: pointer; font: 500 12px/1.5 var(--sans); color: var(--ag-accent);
}
.more-prompt:hover { text-decoration: underline; }
.prompt-full {
  margin: 8px 0 0; padding: 10px 12px; border-radius: 9px;
  background: var(--surface); border: 1px solid var(--border);
  font-family: var(--sans); font-size: 11.5px; line-height: 1.55;
  white-space: pre-wrap; word-break: break-word; color: var(--ink-2);
  max-height: 300px; overflow-y: auto;
}

/* Executor editorial column (left for Codex, right for Antigravity) */
.exec-content { width: 100%; display: flex; flex-direction: column; gap: 9px; }
.exec-align-left { padding-left: 40px; }
.exec-align-right { padding-right: 40px; }

/* Claude-style collapsible thinking/work drawer */
.trace-drawer {
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface-subtle);
  overflow: hidden;
  transition: border-color .2s;
}
.trace-drawer.is-running { border-color: var(--clay); background: var(--surface); }
.trace-summary {
  padding: 8px 12px; cursor: pointer; list-style: none;
  display: flex; align-items: center; gap: 8px;
  font-size: 12px; color: var(--ink-2); user-select: none;
}
.trace-summary::-webkit-details-marker { display: none; }
.trace-summary:hover { color: var(--ink); }
.trace-icon { color: var(--clay); display: inline-flex; align-items: center; font-size: 12px; }
.trace-label { flex: 1; font-weight: 500; }
.trace-chevron { font-size: 11px; color: var(--ink-3); transition: transform .15s; }
.trace-drawer[open] .trace-chevron { transform: rotate(180deg); }

.trace-body {
  padding: 6px 12px 11px;
  border-top: 1px solid var(--border-soft);
  display: flex; flex-direction: column; gap: 7px;
}
.step { display: flex; flex-direction: column; }
.step-note {
  flex-direction: row; align-items: flex-start; gap: 7px;
  padding: 6px 9px; border-radius: 8px; background: var(--surface);
  border: 1px solid var(--border-soft); font-size: 12px; color: var(--ink-2);
}
.step-icon { color: var(--ink-3); flex-shrink: 0; font-size: 12px; }
.step-text { flex: 1; min-width: 0; }
.step-wait { font-size: 12px; color: var(--ink-3); padding: 4px 2px; }

.step-box {
  border: 1px solid var(--border-soft); border-radius: 8px;
  background: var(--surface); overflow: hidden;
}
.step-box summary {
  padding: 6px 10px; cursor: pointer; list-style: none;
  display: flex; align-items: center; gap: 7px; font-size: 11.5px;
}
.step-box summary::-webkit-details-marker { display: none; }
.cmd-preview, .file-name {
  flex: 1; font-family: var(--sans); font-size: 11.5px; color: var(--ink);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
details[data-call][open] .cmd-preview { white-space: pre-wrap; overflow-wrap: anywhere; }
.file-name[data-move] { white-space: normal; overflow-wrap: anywhere; }
@media (max-width: 480px) {
  details[data-call][open] summary { flex-wrap: wrap; }
  details[data-call][open] .cmd-preview { flex: 1 1 75%; }
  details[data-call][open] .step-pill { margin-left: auto; }
  .shell .codex-col { max-width: 100%; }
}
.step-pill {
  padding: 1px 6px; border-radius: 999px; font-size: 10.5px; font-family: var(--sans); flex-shrink: 0;
}
.st-ok { background: var(--sage-soft); color: var(--sage); }
.st-err { background: var(--crimson-soft); color: var(--crimson); }
.st-run { background: var(--amber-soft); color: var(--amber); }

.step-out {
  margin: 0; padding: 8px 10px; border-top: 1px solid var(--border-soft);
  background: var(--code-bg); font-family: var(--mono); font-size: 11px;
  white-space: pre-wrap; word-break: break-word; color: var(--ink-2);
  max-height: 220px; overflow-y: auto;
}
.command-progress { display: grid; grid-template-columns: minmax(0,1fr) 4ch; align-items: center; gap: 8px; padding: 6px 10px; color: var(--ink-2); background: var(--code-bg); font: 11px/14px var(--sans); min-height: 26px; }
div.trace-summary { cursor: default; }
.command-track { height: 4px; overflow: hidden; border-radius: 10px; background: var(--border); }
.command-track i { display: block; width: 100%; height: 100%; border-radius: inherit; background: linear-gradient(90deg, var(--clay), var(--accent-text, var(--clay))); }
.command-percent { text-align: right; font-variant-numeric: tabular-nums; }
.command-progress.is-waiting .command-track i { animation: command-activity 1.5s ease-in-out var(--progress-offset, 0ms) infinite alternate; }
@keyframes command-activity { from { clip-path: inset(0 64% 0 0 round 4px); } to { clip-path: inset(0 0 0 64% round 4px); } }
@media (prefers-reduced-motion: no-preference) {
  .is-settling { --finish-motion: 640ms var(--finish-offset, 0ms) both; }
  .is-settling .command-track i { animation: command-fill var(--finish-motion) cubic-bezier(.34,.08,.25,1); }
  .is-settling .command-percent { animation: command-confirm var(--finish-motion) ease-out; }
  .is-settling > summary .step-pill { animation: command-badge var(--finish-motion) ease-out; }
  .is-settling .command-output { display: grid; animation: command-reveal var(--finish-motion) ease-in-out; }
  .is-settling .command-output > div { min-height: 0; overflow: hidden; }
  @keyframes command-fill { from { clip-path: var(--activity-from); } 85%, to { clip-path: inset(0 0 0 0 round 4px); } }
  @keyframes command-confirm { 0%, 55% { opacity: 0; } to { opacity: 1; } }
  @keyframes command-badge { from { background-color: var(--amber-soft); color: var(--amber); } }
  @keyframes command-reveal { 0%, 18% { grid-template-rows: 0fr; opacity: 0; } to { grid-template-rows: 1fr; opacity: 1; } }
}
@media (prefers-reduced-motion: reduce) {
  .command-progress.is-waiting .command-track i { animation: none; background: repeating-linear-gradient(120deg, var(--clay) 0 4px, transparent 4px 10px); }
}

.file-kind {
  padding: 1px 6px; border-radius: 5px; font-size: 10.5px; font-weight: 600; flex-shrink: 0;
}
.k-add { background: var(--sage-soft); color: var(--sage); }
.k-upd { background: var(--ag-soft); color: var(--ag-accent); }
.k-write { background: var(--surface-subtle); color: var(--ink-2); }
.k-del { background: var(--crimson-soft); color: var(--crimson); }
.diff-hint { font-size: 10.5px; color: var(--ink-3); flex-shrink: 0; }

.diff-view {
  padding: 6px 0; border-top: 1px solid var(--border-soft);
  background: var(--code-bg); font-family: var(--mono); font-size: 11px;
  max-height: 240px; overflow: auto;
}
.diff-line { padding: 0 10px; white-space: pre; }
.diff-add { background: var(--sage-soft); color: var(--sage); }
.diff-del { background: var(--crimson-soft); color: var(--crimson); }
.diff-hunk { color: var(--ag-accent); font-weight: 600; }

/* Executor formal reply card */
.reply-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 4px 16px 16px 16px;
  padding: 12px 16px;
  box-shadow: var(--shadow-sm);
}
.reply-right { border-radius: 16px 4px 16px 16px; }

.rich-body {
  font-family: var(--sans);
  font-size: 14.5px;
  line-height: 1.76;
  letter-spacing: 0.01em;
}
.rich-body p { margin: 0 0 8px; }
.rich-body p:last-child { margin-bottom: 0; }
.rich-list { margin: 5px 0 9px; padding-left: 20px; }
.rich-list:last-child { margin-bottom: 0; }
.rich-list li { margin: 4px 0; }
.rich-list li.nested-li { margin-left: 16px; list-style-type: circle; font-size: 0.95em; color: var(--ink-2); }
.bubble-ag .rich-body { font-size: 14px; line-height: 1.7; }
.step-note .rich-body { font-size: 12.5px; line-height: 1.6; }
.live-whisper { font-family: var(--sans); }
.inline-code {
  font-family: var(--mono); font-size: 11.5px;
  padding: 1.5px 5.5px; border-radius: 5px;
  background: var(--code-bg); border: 1px solid var(--border-soft);
  color: var(--ink);
  overflow-wrap: anywhere; word-break: break-word;
}
.md-h { font-family: var(--sans); margin: 10px 0 6px; color: var(--ink); font-weight: 600; }
.md-h1 { font-size: 16px; }
.md-h2 { font-size: 15px; }
.md-h3, .md-h4 { font-size: 14px; }
.md-hr { border: 0; border-top: 1px solid var(--border); margin: 10px 0; }
.md-quote {
  margin: 8px 0; padding: 6px 12px;
  border-left: 3px solid var(--clay);
  background: var(--surface-subtle); color: var(--ink-2);
  border-radius: 0 8px 8px 0;
}
.md-code {
  margin: 8px 0; padding: 10px 12px; border-radius: 9px;
  background: var(--code-bg); border: 1px solid var(--border);
  font-family: var(--mono); font-size: 11.5px; line-height: 1.55;
  overflow-x: auto; color: var(--ink);
}
.table-wrap {
  margin: 10px 0; border-radius: 10px;
  border: 1px solid var(--border);
  overflow-x: auto; background: var(--surface);
}
.md-table {
  width: 100%; border-collapse: collapse;
  font-family: var(--sans); font-size: 12.5px; line-height: 1.58;
}
.md-table th {
  text-align: left; font-weight: 600; color: var(--ink-2);
  background: var(--surface-subtle);
  padding: 8px 11px; border-bottom: 1px solid var(--border);
  white-space: nowrap;
}
.md-table td {
  padding: 8px 11px; border-bottom: 1px solid var(--border-soft);
  vertical-align: top; color: var(--ink);
  overflow-wrap: anywhere; word-break: break-word;
}
.md-table tr:last-child td { border-bottom: 0; }
.md-table tbody tr:hover { background: var(--surface-subtle); }

.touched-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; padding-top: 9px; border-top: 1px solid var(--border-soft); }
.touched-chip {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 3px 9px; border-radius: 8px;
  background: var(--surface-subtle); border: 1px solid var(--border);
  color: var(--ink-2); font-family: var(--sans); font-size: 11px;
}
.touched-chip[data-move] { max-width: 100%; }
.touched-chip[data-move] > :last-child { min-width: 0; overflow-wrap: anywhere; }
.touched-chip[data-move] .chip-mark { flex-shrink: 0; }
.chip-mark { font-weight: 700; padding: 0 3px; border-radius: 4px; }

.live-whisper {
  font-size: 12px; color: var(--ink-2); font-style: italic; padding-left: 2px;
}
.thinking-line {
  display: flex; align-items: center; gap: 8px;
  font-size: 12px; color: var(--ink-3); padding: 4px 2px;
}
.typing-dots { display: inline-flex; gap: 3px; }
.typing-dots span {
  width: 5px; height: 5px; border-radius: 50%; background: var(--clay);
  animation: bounce 1.1s infinite ease-in-out;
}
.typing-dots span:nth-child(2) { animation-delay: 0.16s; }
.typing-dots span:nth-child(3) { animation-delay: 0.32s; }
@keyframes bounce { 0%,80%,100% { opacity: 0.25; transform: scale(0.8); } 40% { opacity: 1; transform: scale(1.1); } }

.spinner {
  width: 11px; height: 11px; border-radius: 50%;
  border: 1.8px solid currentColor; border-top-color: transparent;
  display: inline-block; animation: spin .75s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }

.empty-chat { text-align: center; padding: 64px 20px; color: var(--ink-2); }
.empty-emblem { font-size: 26px; color: var(--clay); margin-bottom: 10px; }
.empty-title { font-family: var(--sans); font-size: 16px; color: var(--ink); font-weight: 600; }
.dispatch-followup { flex: none; }
#followup-help { display: grid; place-items: center; width: 28px; height: 28px; padding: 0; border: 0; border-radius: 8px; background: transparent; color: var(--ink-2); cursor: pointer; }
#followup-help svg { width: 16px; height: 16px; }
#followup-help:not([data-clock]) svg:last-child, #followup-help[data-clock] svg:first-child { display: none; }
#followup-help[data-silent=true] { color:var(--accent-text,var(--clay)); background:var(--clay-soft); }
#followup-help[data-silent=true]::before {
  content:""; position:absolute; width:19px; height:1.6px; border-radius:2px;
  background:currentColor; transform:rotate(-45deg);
}
#followup-help:hover, #followup-help[aria-expanded="true"] { color: var(--ink); background: var(--surface-warm); }
#followup-help:focus-visible { outline: 2px solid var(--ag-accent); outline-offset: -2px; }
#followup-tip {
  position:fixed; inset:auto; margin:0; padding:6px; box-sizing:border-box;
  width:min(235px,calc(100vw - 16px)); max-height:calc(100vh - 16px);
  overflow:auto; overscroll-behavior:contain; scrollbar-width:thin;
  border:1px solid var(--border); border-radius:16px; background:var(--surface);
  color:var(--ink-2); font:13px/1.5 var(--sans); text-align:start; white-space:normal;
  box-shadow:0 2px 6px #1118270a,0 12px 34px #11182721;
}
[data-theme=dark] #followup-tip { box-shadow:0 3px 8px #0002,0 14px 34px #0006 }
#followup-summary { padding:6px 8px; }
#followup-current { display:block; margin-bottom:3px; color:var(--ink); font-weight:600; }
#followup-detail, #followup-preview { font-size:12px; }
#followup-preview { display:block; padding:5px 8px; color:var(--ink); }
#followup-actions { display:grid; gap:2px; }
#followup-summary:not([hidden]) ~ #followup-actions:not([hidden]) {
  padding-top:4px; margin-top:3px; border-top:1px solid var(--border-soft);
}
#followup-actions button {
  display:flex; align-items:center; gap:8px; min-height:36px; padding:7px 9px;
  border:0; border-radius:10px; background:transparent; color:var(--ink);
  font:500 13px/1.4 var(--sans); cursor:pointer; text-align:start;
}
#followup-actions button::after {
  content:""; flex:none; width:6px; height:6px; margin-inline:0 2px;
  border:solid var(--ink-2); border-width:1.5px 1.5px 0 0; transform:rotate(45deg);
}
#inspection-shortcut { justify-content:space-between; }
#followup-actions button:enabled:hover { background:var(--surface-warm); }
#followup-actions button:focus-visible { outline-offset:-2px; }
#followup-actions button:disabled { cursor:default; opacity:.55; }
#route-receipt small {
  margin-inline-start:auto; padding:3px 8px; border-radius:99px;
  background:var(--clay-soft); color:var(--accent-text,var(--clay)); font:500 12px/1.4 var(--sans);
}
.followup-method { color: var(--ink-2); font: 11px/1.5 var(--sans); }
#choice-followup:not(:empty) { margin: -10px 0 16px; color: var(--ink-2); font: 12px/1.5 var(--sans); }
#empty-model-actions:not([hidden]) { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; padding: 8px 12px; font: 13px var(--sans); color: var(--ink-2); }
#empty-model-actions button { min-height: 30px; padding: 3px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); color: var(--ink); font: inherit; cursor: pointer; }
#empty-model-actions button:hover { border-color: currentColor; }
.empty-sub { font-size: 12.5px; color: var(--ink-3); max-width: 340px; margin: 6px auto 0; }
.mono { font-family: var(--mono); }
.muted { color: var(--ink-3); }
`;

const html = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<!-- highlight.js
${syntaxLicense}
-->
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Codex Monitor</title>
<style>${fontFacesCss}
${css}
${fs.readFileSync(path.join(here, 'dispatch.css'), 'utf8')}
${fs.readFileSync(path.join(here, 'children.css'), 'utf8')}
${fs.readFileSync(path.join(here, 'task-tools.css'), 'utf8')}
${fs.readFileSync(path.join(here, 'tool-loading.css'), 'utf8')}
${fs.readFileSync(path.join(here, 'sidebar.css'), 'utf8')}
${fs.readFileSync(path.join(here, 'conversation-menu.css'), 'utf8')}
${fs.readFileSync(path.join(here, 'quota.css'), 'utf8')}
${fs.readFileSync(path.join(here, 'inspection.css'), 'utf8')}
${fs.readFileSync(path.join(here, 'approvals.css'), 'utf8')}
${fs.readFileSync(path.join(here, 'trail.css'), 'utf8')}
${fs.readFileSync(path.join(here, 'panel-views.css'), 'utf8')}
:root {
  --ef-contours-light: url("${efContoursLight}");
  --ef-contours-dark: url("${efContoursDark}");
}
${fs.readFileSync(path.join(here, 'endfield.css'), 'utf8')}
</style>
</head>
<body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <defs>
    <!-- DeepSeek Harness desktop icon
${dshLicense}
    -->
    <symbol id="dsh-official" viewBox="0 0 1024 1024">${dshIcon}</symbol>
    <clipPath id="gemStarClip">
      <path d="M12 1.2C12 7.18 7.18 12 1.2 12C7.18 12 12 16.82 12 22.8C12 16.82 16.82 12 22.8 12C16.82 12 12 7.18 12 1.2Z"/>
    </clipPath>
    <radialGradient id="gemRed" cx="50%" cy="50%" r="55%">
      <stop offset="0%" stop-color="#EA4335"/>
      <stop offset="58%" stop-color="#EA4335" stop-opacity="0.9"/>
      <stop offset="100%" stop-color="#EA4335" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="gemYellow" cx="50%" cy="50%" r="55%">
      <stop offset="0%" stop-color="#FBBC04"/>
      <stop offset="56%" stop-color="#FBBC04" stop-opacity="0.92"/>
      <stop offset="100%" stop-color="#FBBC04" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="gemGreen" cx="50%" cy="50%" r="55%">
      <stop offset="0%" stop-color="#34A853"/>
      <stop offset="54%" stop-color="#34A853" stop-opacity="0.88"/>
      <stop offset="100%" stop-color="#34A853" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="gemBlue" cx="50%" cy="50%" r="58%">
      <stop offset="0%" stop-color="#4285F4"/>
      <stop offset="60%" stop-color="#4285F4" stop-opacity="0.95"/>
      <stop offset="100%" stop-color="#4285F4" stop-opacity="0"/>
    </radialGradient>
  </defs>
</svg>
<div class="shell">
  <aside class="sidebar">
    <div class="side-brand">
      <div class="brand-medallions" aria-hidden="true">
        <span class="medal medal-ag">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <g clip-path="url(#gemStarClip)">
              <rect width="24" height="24" fill="#4285F4"/>
              <circle cx="4" cy="4" r="14" fill="url(#gemRed)"/>
              <circle cx="4" cy="20" r="14" fill="url(#gemYellow)"/>
              <circle cx="20" cy="20" r="13.5" fill="url(#gemGreen)"/>
              <circle cx="20" cy="4" r="14" fill="url(#gemBlue)"/>
            </g>
          </svg>
        </span>
        <span class="medal medal-gpt" id="brand-medal">
          <svg viewBox="0 0 24 24" fill="currentColor">
            <path d="M22.282 9.821a5.985 5.985 0 0 0-.516-4.91 6.046 6.046 0 0 0-6.51-2.9A6.065 6.065 0 0 0 4.981 4.18a5.985 5.985 0 0 0-3.998 2.9 6.046 6.046 0 0 0 .743 7.097 5.98 5.98 0 0 0 .51 4.911 6.051 6.051 0 0 0 6.515 2.9A5.985 5.985 0 0 0 13.26 24a6.056 6.056 0 0 0 5.772-4.206 5.99 5.99 0 0 0 3.997-2.9 6.056 6.056 0 0 0-.747-7.073zM13.26 22.43a4.476 4.476 0 0 1-2.876-1.04l.141-.081 4.779-2.758a.795.795 0 0 0 .392-.681v-6.737l2.02 1.168a.071.071 0 0 1 .038.052v5.583a4.504 4.504 0 0 1-4.494 4.494zM3.6 18.304a4.47 4.47 0 0 1-.535-3.014l.142.085 4.783 2.759a.771.771 0 0 0 .78 0l5.843-3.369v2.332a.08.08 0 0 1-.033.062L9.74 19.95a4.5 4.5 0 0 1-6.14-1.646zM2.34 7.896a4.485 4.485 0 0 1 2.366-1.973V11.6a.766.766 0 0 0 .388.676l5.815 3.355-2.02 1.168a.076.076 0 0 1-.071 0l-4.83-2.786A4.504 4.504 0 0 1 2.34 7.872zm16.597 3.855l-5.833-3.387L15.119 7.2a.076.076 0 0 1 .071 0l4.83 2.791a4.494 4.494 0 0 1-.676 8.105v-5.678a.79.79 0 0 0-.407-.667zm2.01-3.023l-.141-.085-4.774-2.782a.776.776 0 0 0-.785 0L9.409 9.23V6.897a.066.066 0 0 1 .028-.061l4.83-2.787a4.5 4.5 0 0 1 6.68 4.66zm-12.64 4.135l-2.02-1.164a.08.08 0 0 1-.038-.057V6.075a4.5 4.5 0 0 1 7.375-3.453l-.142.08L8.704 5.46a.795.795 0 0 0-.393.681zm1.097-2.365l2.602-1.5 2.607 1.5v2.999l-2.597 1.5-2.607-1.5z"/>
          </svg>
        </span>
      </div>
      <div class="brand-copy">
        <span class="brand-title"><span class="ef-mark-a" aria-hidden="true"><span class="ef-mark-c">A</span><span class="ef-mark-m">A</span><span class="ef-mark-k">A</span><i class="ef-mark-cmy"></i></span><span class="sr-only">A</span>NTIGRAVITY<span class="brand-x">×</span><span id="brand-executor">Codex</span></span>
        <span class="brand-sub">调度与实时监控</span>
      </div>
      <span class="ef-brand-spectrum" aria-hidden="true"><span class="ef-cmy-cover"></span></span>
    </div>
    <div class="side-head">
      <button id="side-scope" type="button" data-history-scope class="history-scope"></button>
      <div class="search-field">
        <svg class="search-icon" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="9" cy="9" r="5.5"/><path d="M13.5 13.5L17 17" stroke-linecap="round"/></svg>
        <input id="side-search" class="ctrl-input" type="search" placeholder="搜索对话..." />
      </div>
      <div id="side-exec-filter" class="side-exec-filter" role="group" aria-label="按执行器筛选">
        <button type="button" data-exec-filter="all" aria-pressed="true">全部</button>
        <button type="button" data-exec-filter="codex" aria-pressed="false"><i class="exec-dot" data-exec="codex" aria-hidden="true"></i>Codex</button>
        <button type="button" data-exec-filter="dsh" aria-pressed="false"><i class="exec-dot" data-exec="dsh" aria-hidden="true"></i>DSH</button>
      </div>
    </div>
    <div id="side-list" class="side-list"></div>
  </aside>

  <section id="chat-pane" class="chat-pane">
    <header class="chat-header">
      <div class="ef-cmy-bar" aria-hidden="true"><span class="ef-cmy-cover"></span></div>
      <div class="ef-edge-wipe" id="ef-edge-wipe" aria-hidden="true"></div>
      <button id="ef-side-toggle" class="icon-btn ef-side-toggle" type="button" aria-pressed="false" title="收起 / 展开左侧历史栏" aria-label="收起 / 展开左侧历史栏">${toolbarIcon('M3 4.5h14v11H3zM8 4.5v11')}</button>
      <div class="route-control" id="route-control" hidden>
        <span class="route-label">后续任务派给</span><div class="route-options" id="route-options" role="group" aria-label="选择本对话后续新任务的执行器">
          <button type="button" data-route-pick="codex" aria-pressed="false"><span id="route-codex-icon" aria-hidden="true"></span>Codex</button><button type="button" data-route-pick="dsh" aria-pressed="false" title="DeepSeek Harness"><svg class="route-dsh-icon" viewBox="100 140 900 790" aria-hidden="true"><path fill="currentColor" d="${dshSilhouette}"/></svg>DSH</button>
        </div>
        <span id="route-fast" hidden><span class="fast-group">
          <button type="button" class="fast-switch" role="switch" aria-label="派发给 Codex 的任务速度" aria-checked="false" data-fast>
            <span class="fast-word">Fast</span>${fastTrack()}
          </button><button type="button" class="speed-reset" data-reset-speed hidden title="恢复跟随 Codex 速度配置" aria-label="恢复跟随 Codex 速度配置">${toolbarIcon('M3.5 4.5v4h4M4 8a6.4 6.4 0 1 1 .9 6.1')}</button>
        </span></span>
        <div class="route-settings">
          <button id="model-settings-btn" type="button" aria-haspopup="dialog" aria-controls="model-settings" hidden>
            <svg viewBox="0 0 20 20" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><path d="m10 2 7 4v8l-7 4-7-4V6Zm-7 4 7 4 7-4m-7 4v8"/></svg>
            <span class="model-entry-label"><span class="model-entry-brand" id="model-entry-brand">Codex </span>模型</span><span id="model-entry-value">跟随配置</span>
            <span id="model-entry-effort">智能分档</span>
          </button>
          <button id="peer-model-settings-btn" type="button" aria-haspopup="dialog" aria-controls="model-settings" hidden>
            <svg viewBox="0 0 20 20" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><path d="m10 2 7 4v8l-7 4-7-4V6Zm-7 4 7 4 7-4m-7 4v8"/></svg>
            <span class="model-entry-label"><span class="model-entry-brand" id="peer-model-entry-brand">DSH </span>模型</span><span id="peer-model-entry-value">跟随配置</span>
            <span id="peer-model-entry-effort">智能分档</span>
          </button>
          <button id="workspace-btn" type="button" aria-haspopup="dialog" aria-controls="workspace-dialog" hidden>
            ${workspaceIcon}<span id="workspace-current"></span>${pickerChevron}
          </button>
        </div>
      </div>
      <div id="thread-meta" class="thread-meta"></div>
      <div class="header-controls">
        <div class="dispatch-followup" id="dispatch-followup" hidden>
          <button type="button" id="followup-help" aria-labelledby="followup-current" aria-describedby="followup-detail" aria-controls="followup-tip" aria-expanded="false">
            ${toolbarIcon('M4.5 8a5.5 5.5 0 0 1 11 0c0 3.5.8 4.6 1.8 5.9H2.7C3.7 12.6 4.5 11.5 4.5 8ZM8 16a2.2 2.2 0 0 0 4 0')}
            ${toolbarIcon('M17.5 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM10 5.5V10l3 2')}
          </button>
          <div id="followup-tip" role="tooltip" popover="manual" hidden>
            <div id="followup-summary"><strong id="followup-current"></strong><span id="followup-detail"></span></div>
            <span id="followup-preview" hidden></span>
            <div id="followup-actions" hidden>
              <button id="route-receipt" type="button" aria-haspopup="dialog" aria-controls="inspection-dialog" hidden><span></span><small></small></button>
              <button id="inspection-shortcut" type="button" aria-haspopup="dialog" aria-controls="inspection-dialog" hidden></button>
            </div>
          </div>
        </div>
        <button aria-label="自动跟随" id="follow-btn" class="follow-toggle" type="button" aria-pressed="true" title="新派单出现时自动切换并滚动到底部">
          <svg class="follow-glyph" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
            <path opacity=".7" d="m4.75 4.75 5.25 5 5.25-5"/><path d="m4.75 10.25 5.25 5 5.25-5"/>
          </svg>
          <span class="follow-label"><span class="follow-long">自动</span>跟随</span>
        </button>
        <span class="update-anchor">
          <button id="check-update-btn" class="icon-btn" type="button" title="检查插件更新" hidden>检查更新</button>
          <span id="release-toast" role="status" aria-atomic="true"></span>
        </span>
        <button id="defaults-btn" type="button" class="icon-btn" title="新对话默认配置" aria-label="新对话默认配置" aria-haspopup="dialog" aria-controls="defaults-dialog">${slidersIcon}</button>
        <button id="language-btn" type="button" class="language-pill" aria-label="Language / 语言" title="Language / 语言" aria-haspopup="dialog" aria-controls="language-dialog" data-open-language>${languageIcon}Language / 语言</button>
        <button id="theme-btn" class="icon-btn" type="button" title="切换浅色 / 深色主题">
          <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16.2 12.1A6.5 6.5 0 0 1 7.9 3.8a6.5 6.5 0 1 0 8.3 8.3z"/></svg>
        </button>
        <button id="refresh-btn" class="icon-btn" type="button" title="立即刷新">
          <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16.5 10a6.5 6.5 0 1 1-1.6-4.25"/><path d="M16.5 3.5v3.2h-3.2"/></svg>
        </button>
          <span id="more-wrap"><button type="button" id="more-btn" class="icon-btn" aria-label="更多操作" aria-haspopup="menu" aria-controls="more-menu" aria-expanded="false">⋯</button>
            <span id="more-menu" role="menu" aria-label="更多操作" hidden>
              <span class="more-section more-maintenance" role="group">
                <button role="menuitem" type="button" id="menu-check-update" title="检查插件更新" hidden>${toolbarIcon('M2 10a8 8 0 1 0 16 0 8 8 0 1 0-16 0M10 14V6m-3.5 3.5L10 6l3.5 3.5')}检查更新</button>
                <button role="menuitem" type="button" id="menu-tools" aria-haspopup="dialog" aria-controls="tools-dialog" hidden>${toolbarIcon('M3 5h14M3 10h14M3 15h14M7 3v4m6 1v4m-5 1v4')}工具加载与恢复</button>
              </span>
              <span class="more-section" role="group">
                <button role="menuitem" type="button" id="native-entry" hidden aria-haspopup="dialog">${toolbarIcon('M4 5h9a5 5 0 0 1 0 10H8M8 1 4 5l4 4')}<span></span></button>
                <button role="menuitem" type="button" id="menu-export-all" data-export-all title="导出整个 Antigravity 对话" aria-label="导出整个 Antigravity 对话" aria-haspopup="dialog" hidden>${toolbarIcon('M10 2.5v10m-4-4 4 4 4-4M3 13v3.5h14V13')}导出整个对话</button>
                <button role="menuitem" type="button" id="access-entry" hidden aria-haspopup="dialog" aria-controls="session-access">${toolbarIcon('M5 8h10v9H5ZM7 8V6a3 3 0 0 1 6 0v2M10 12v2')}<span></span></button>
                <button role="menuitem" type="button" id="inspection-entry" hidden aria-haspopup="dialog" aria-controls="inspection-dialog"><svg viewBox="100 140 900 790" aria-hidden="true"><path fill="currentColor" d="${dshSilhouette}"/></svg><span></span><small></small></button>
              </span>
              <span class="more-section more-settings" role="group">
                <button role="menuitem" data-target="workspace-btn" aria-haspopup="dialog" aria-controls="workspace-dialog" hidden>${workspaceIcon}当前工作区<span id="menu-workspace-value"></span></button>
                <button role="menuitem" data-target="defaults-btn" aria-haspopup="dialog" aria-controls="defaults-dialog">${slidersIcon}新对话默认配置</button>
              </span>
              <span class="more-section more-quick" role="group">
                <span class="more-pair">
                  <button role="menuitem" data-target="language-btn" aria-label="Language / 语言" title="Language / 语言" aria-haspopup="dialog" aria-controls="language-dialog">${languageIcon}中 / EN</button>
                  <button role="menuitem" type="button" id="menu-theme" data-target="theme-btn"></button>
                </span>
                <span class="more-pair">
                  <button role="menuitem" data-target="refresh-btn">${toolbarIcon('M16.5 10a6.5 6.5 0 1 1-1.6-4.25M16.5 3.5v3.2h-3.2')}刷新</button>
                  <button role="menuitem" id="menu-detect" hidden>${toolbarIcon('M14 8.5a5.5 5.5 0 1 1-11 0 5.5 5.5 0 1 1 11 0Zm-1.5 4 4.5 4.5')}重新检测执行器</button>
                </span>
              </span>
            </span>
          </span>
      </div>
    </header>
    <dialog id="session-access" class="choice pv" aria-labelledby="session-access-title">
      <div class="choice-head pv-head"><span class="pv-badge"><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M12 2 4 5v6c0 5 4 9 8 11 4-2 8-6 8-11V5Zm-4 10 3 3 5-6"/></svg></span><div><h2 id="session-access-title" tabindex="-1" autofocus></h2><small>对所有聊天生效</small></div>${settingsClose}</div>
      <form data-grant hidden></form><p role="status" aria-live="polite"></p>
    </dialog>
    <dialog id="inspection-dialog" aria-labelledby="inspection-title">
      <div class="iw-top"><div class="iw-row">
        <svg class="iw-brand" viewBox="0 0 24 24" aria-hidden="true"><use href="#dsh-official"/></svg>
        <div><h2 id="inspection-title"></h2><small id="iw-owner"></small></div>
        <button type="button" id="iw-close" data-operation="close" autofocus>×</button></div>
        <nav><button type="button"></button><button type="button" data-operation="schedules"></button><button type="button"></button><button type="button" data-operation="approvals"></button></nav>
      </div>
      <div id="iw-approvals" hidden></div>
      <div id="iw-content"></div>
      <div id="iw-foot"><div id="iw-status" role="status"></div><div id="iw-actions"></div></div>
    </dialog>
    <details id="codex-context" hidden>
      <summary>
        <span class="ctx-label"></span><strong></strong>
        <meter min="0" max="100" aria-label="上下文占用"></meter>
        <span class="ctx-hint"></span>
      </summary>
      <div class="ctx-details">
        <div class="ctx-counts"></div>
        <div class="ctx-info" role="status"></div>
        <div class="ctx-actions">
          <span class="ctx-meta"></span>
          <button type="button" id="ctx-dismiss" hidden>取消</button>
          <button type="button" id="ctx-compact" hidden>手动压缩</button>
        </div>
      </div>
    </details>

    <div id="empty-model-actions" role="group" aria-labelledby="empty-model-label" hidden>
      <span id="empty-model-label">新对话的默认模型</span>
      <button type="button" data-empty-model="codex" aria-haspopup="dialog" aria-controls="model-settings" hidden>Codex 模型</button>
      <button type="button" data-empty-model="dsh" aria-haspopup="dialog" aria-controls="model-settings" hidden>DSH 模型</button>
    </div>
    <nav id="question-notices" aria-label="待回复提问" aria-live="polite" hidden></nav>
    <div class="compact-switcher">
      <details id="task-picker" class="task-picker">
        <summary id="task-trigger" aria-label="切换查看的任务"></summary>
        <div class="task-options"><div class="history-tools"><button id="compact-scope" type="button" data-history-scope class="history-scope"></button><input id="picker-search" class="ctrl-input" type="search" aria-label="搜索历史" placeholder="搜索历史任务" /></div><div id="task-options"></div></div>
      </details>
    </div>

    <div id="single-owner" hidden><button type="button" id="single-heading" aria-controls="task-picker" aria-expanded="false"></button><span class="session-owner"></span></div>
    <section id="multi-task-deck" aria-labelledby="mt-heading" hidden>
      <div class="mt-deck-head"><button type="button" id="mt-heading" aria-controls="task-picker" aria-expanded="false">本对话任务</button><span id="multi-deck-summary"></span><span id="session-owner" class="session-owner" hidden></span>
        <button id="mt-expand-btn" type="button" aria-controls="multi-deck-list" aria-expanded="false" hidden>展开本页</button>
      </div>
      <div id="deck-pages" hidden></div>
      <div id="multi-deck-list" class="mt-deck-list"></div>
      <div id="mt-divider" role="separator" aria-orientation="horizontal" aria-valuemin="56" tabindex="0" aria-label="调整任务列表高度" title="上下拖动调整高度，双击重置"></div>
    </section>

    <section id="major-upgrade" class="update-bar major-upgrade" aria-labelledby="major-title" hidden>
      <div><strong id="major-title"></strong><span id="major-message"></span></div>
      <button type="button" id="major-dismiss">知道了</button>
    </section>
    <div id="release-update" class="update-bar" role="status" hidden>
      <span id="release-message"></span><button type="button" id="release-action" hidden></button>
    </div>
    <dialog id="tools-dialog" class="choice" aria-labelledby="tools-loading-title" aria-describedby="tools-count">
      <header class="tl-head">
        <span class="tl-emblem" data-tl-icon="tune"></span>
        <button type="button" id="tools-back" class="tl-icon" data-tl-icon="back" aria-label="返回工具名单" hidden></button>
        <div>
          <h2 id="tools-loading-title" tabindex="-1" autofocus>工具加载与恢复</h2>
          <div id="tools-count"></div>
        </div>
        <button type="button" id="tools-close" class="tl-icon" data-tl-icon="x" aria-label="关闭"></button>
      </header>
      <div id="tools-details">
        <div id="tools-tabs" role="tablist" aria-label="加载方式">
          <button type="button" id="tools-eager" role="tab" aria-controls="tools-list">预加载<b></b></button>
          <button type="button" id="tools-lazy" role="tab" aria-controls="tools-list">按需加载<b></b></button>
          <button type="button" id="tools-disabled" role="tab" aria-controls="tools-list">禁用<b></b></button>
        </div>
        <div id="tools-list" role="tabpanel" tabindex="0"></div>
      </div>
      <div id="tools-status"><span data-tl-icon="info"></span><span></span></div>
      <div class="tl-foot" id="tools-overview">
        <span class="tl-meta" id="tools-migration" title="已迁移旧版的全量预加载设置。" hidden><span data-tl-icon="ok"></span>已迁移旧版设置</span>
        <button type="button" class="tl-primary" id="tools-recover">检查与恢复<span data-tl-icon="forward"></span></button>
      </div>
      <div id="tools-guide" hidden>
        <h3><span>1</span>检查宿主</h3>
        <p>在 dropped 列表中查找缺失的工具名。</p>
        <div class="tl-cmd" id="tools-doctor"></div>
        <h3><span>2</span><span id="tools-mode"></span></h3>
        <p id="tools-advice"></p>
        <div class="tl-cmd" id="tools-preview"></div>
        <details id="tools-hint">
          <summary><span data-tl-icon="right"></span><span id="tools-apply-label"></span></summary>
          <p>修改会影响所有聊天。等任务结束并确认预览结果后，在第二条命令末尾加上 --apply 再运行，然后手动刷新 Monitor。</p>
          <div id="tools-undo" hidden>
            <p>如需撤销，用下面的命令预览。确认后，同样加上 --apply 再运行。</p>
            <div class="tl-cmd" id="tools-rollback"></div>
          </div>
        </details>
        <pre id="tools-steps" tabindex="0" hidden></pre>
      </div>
      <div class="tl-foot" id="tools-actions" hidden>
        <span class="tl-meta"><span data-tl-icon="shield"></span>仅检查和预览</span>
        <button type="button" class="tl-primary" id="tools-copy" title="复制检查和预览命令"><span data-tl-icon="copy"></span>复制两条命令</button>
      </div>
      <div id="tools-feedback" role="status"></div>
    </dialog>
    <dialog id="release-dialog" class="choice release-dialog" aria-labelledby="release-label release-title">
      <div class="release-edition"><span id="release-label">Monitor 有新版本</span><small id="release-current"></small></div>
      <h2 id="release-title" tabindex="-1" autofocus></h2>
      <div class="release-cli" id="release-cli" hidden>
        <div class="cli-requirement" id="cli-requirement-box" hidden><strong id="cli-requirement"></strong><em id="cli-warning"></em></div>
        <div class="cli-update-row">
          <div id="cli-versions"><span id="cli-active"></span><span id="cli-terminal"></span></div>
          <button type="button" id="cli-install" hidden></button>
        </div>
        <div id="cli-detail" class="cli-detail"></div>
        <label class="cli-auto" id="cli-auto-label" hidden><input id="cli-auto" type="checkbox">空闲时自动更新 Codex CLI 独立版</label>
        <div class="cli-result" id="cli-result" role="status"></div>
      </div>
      <div class="release-section" id="release-section"><span>本次更新</span><a id="release-link" target="_blank" rel="noopener noreferrer">完整发布说明 ↗</a></div>
      <ul id="release-notes" class="release-notes"></ul>
      <p id="release-empty" class="choice-note" hidden>此版本的摘要暂缺，可查看完整发布说明。</p>
      <p id="release-major" class="choice-note" hidden></p>
      <div class="release-buttons">
        <button type="button" class="release-later" id="cli-skip" hidden>跳过此版本</button>
        <button type="button" class="release-later" id="release-later">稍后再更新</button>
        <button type="button" class="release-install" id="release-install"></button>
      </div>
    </dialog>
    <div id="service-update" class="route-notice" role="status" hidden>监控服务仍在使用旧版。重新加载 Monitor MCP 或重启 Antigravity 即可启用对话隔离和历史搜索。</div>
    <div id="mixed-route" class="mixed-route" hidden></div>
    <button type="button" id="reopen-choice" class="reopen-choice" hidden>为待派任务选择执行器</button>
    <span id="session-feedback" role="status" aria-atomic="true"></span>
    <div id="conversation-menu" role="menu" aria-label="对话操作" hidden>
      <button type="button" role="menuitem" data-copy-session hidden>${toolbarIcon('M8.5 7h7A1.5 1.5 0 0 1 17 8.5v7a1.5 1.5 0 0 1-1.5 1.5h-7A1.5 1.5 0 0 1 7 15.5v-7A1.5 1.5 0 0 1 8.5 7ZM4 13a1.5 1.5 0 0 1-1-1.5v-7A1.5 1.5 0 0 1 4.5 3h7A1.5 1.5 0 0 1 13 4')}复制 Session ID</button>
      <button type="button" role="menuitem" data-export-session aria-haspopup="dialog" hidden>${toolbarIcon('M10 2.5v10m-4-4 4 4 4-4M3 13v3.5h14V13')}导出完整子会话</button>
      <div role="separator" hidden></div>
      <button type="button" role="menuitem" id="menu-watch-task" hidden aria-haspopup="dialog">${toolbarIcon('M4.5 8a5.5 5.5 0 0 1 11 0c0 3.5.8 4.6 1.8 5.9H2.7C3.7 12.6 4.5 11.5 4.5 8ZM8 16a2.2 2.2 0 0 0 4 0')}<span></span></button>
      <button type="button" role="menuitem" id="menu-task-info" aria-expanded="false" aria-controls="task-info"></button>
      <pre id="task-info" hidden tabindex="0"></pre>
      <button type="button" role="menuitem" data-menu-stop disabled><svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="4.5" y="4.5" width="11" height="11" rx="2"/></svg><span data-stop-label>中止本单</span></button>
      <p id="schedule-stop-hint" class="schedule-stop-hint" hidden></p>
      <button type="button" role="menuitem" data-menu-delete>${trashIcon}永久删除此对话</button>
      <p data-stop-error role="alert" hidden></p>
    </div>
    <dialog id="language-dialog" class="choice" aria-labelledby="language-title">
      <div class="choice-head">
        <h2 id="language-title">语言</h2>
        <form method="dialog"><button type="submit" class="language-close" aria-label="关闭" title="关闭">
          <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="m4 4 8 8m0-8-8 8"/></svg>
        </button></form>
      </div>
      <div class="language-options">
        <button type="button" data-language="zh-CN" lang="zh-CN">简体中文</button>
        <button type="button" data-language="en" lang="en">English</button>
      </div>
      <p id="language-error" role="alert"></p>
    </dialog>
    <dialog id="delete-dialog" aria-labelledby="delete-heading" aria-describedby="delete-title delete-detail">
      <h2 id="delete-heading">永久删除此对话？</h2>
      <p id="delete-title" data-delete-title></p><p id="delete-detail" data-delete-detail></p>
      <p data-delete-error role="alert" hidden></p>
      <div class="delete-actions"><button type="button" data-delete-cancel autofocus>取消</button><button type="button" data-delete-confirm disabled>永久删除</button></div>
    </dialog>
    <dialog id="model-settings" class="choice pv" aria-labelledby="model-title">
      <div class="choice-head pv-head"><button type="button" class="pv-back" aria-label="返回"><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M20 12H4m6-6-6 6 6 6"/></svg></button><div><h2 id="model-title" tabindex="-1" autofocus>Codex 模型</h2></div>${settingsClose}</div>
      <div id="model-policy" role="group" aria-label="模型策略">
        <button type="button" data-model-policy="inherit_only" aria-pressed="true">跟随配置</button>
        <button type="button" data-model-policy="allow_override" aria-pressed="false">自定义</button>
      </div>
      <div id="model-settings-body">
        <small id="model-managed" class="model-note" hidden>由环境配置管理</small>
        <section id="model-preset" class="model-section" aria-labelledby="model-preset-label">
          <div class="model-field-heading">
            <span id="model-preset-label" title="仅当前对话生效">默认模型</span>
            <button id="model-manual-toggle" type="button" aria-expanded="false" aria-controls="model-manual">输入模型 ID</button>
          </div>
          <div id="model-picker">
            <button id="model-picker-btn" type="button" aria-haspopup="listbox" aria-expanded="false" aria-controls="model-options" aria-labelledby="model-preset-label model-picker-value">
              <span id="model-picker-value">选择模型</span>
              ${pickerChevron}
            </button>
            <div id="model-options" class="picker-options" popover="manual" role="listbox" aria-labelledby="model-preset-label" hidden></div>
          </div>
          <form id="model-manual" novalidate hidden>
            <input id="model-id" aria-label="模型 ID" aria-describedby="model-status" placeholder="输入模型 ID" maxlength="128" autocomplete="off" spellcheck="false">
          </form>
          <small id="catalog-status" class="model-note" role="status"></small>
        </section>
        <section id="effort-picker" class="model-section" aria-labelledby="effort-title">
          <div class="effort-row">
            <span id="effort-title" title="仅当前对话生效">思考强度</span>
            <button type="button" id="next-effort" title="仅当前对话生效" aria-expanded="false" aria-controls="effort-options" aria-labelledby="effort-title effort-value" aria-describedby="effort-model">
              <span id="effort-value">智能分档</span>${pickerChevron}
            </button>
          </div>
          <div id="effort-options" popover="manual" role="group" aria-labelledby="effort-title" hidden>
            ${['', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra', 'persistent'].map(level =>
              `<button type="button" data-effort="${level}" aria-pressed="${!level}">${level || '智能分档'}</button>`).join('')}
          </div>
          <small id="effort-model" class="model-note"></small>
        </section>
        <section id="dsh-subagent-section" class="model-section" aria-labelledby="dsh-subagent-title" hidden>
          <div class="effort-row">
            <span id="dsh-subagent-title" title="仅当前对话生效">允许调用子代理</span>
            <button type="button" id="dsh-allow-subagents" class="fast-switch" role="switch" aria-checked="true" aria-labelledby="dsh-subagent-title">
              <span class="subagent-track" aria-hidden="true"><span class="subagent-thumb"></span></span>
              <span id="dsh-subagent-state" class="fast-word">开</span>
            </button>
          </div>
          <small id="dsh-subagent-hint" class="model-note">关闭后，本对话的 DSH 任务将禁用子代理工具（单次派单可动态覆盖）。</small>
        </section>
        <p id="model-status" class="choice-notice" role="status" hidden></p>
      </div>
      <div class="model-settings-footer">
        <small id="model-scope"></small>
        <button id="model-confirm" type="button">确认</button>
      </div>
    </dialog>
    <dialog id="dispatch-tools" class="choice pv" aria-labelledby="tools-title">
      <div class="choice-head pv-head"><button type="button" class="pv-back" aria-label="返回"><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M20 12H4m6-6-6 6 6 6"/></svg></button><div><h2 id="tools-title" tabindex="-1" autofocus></h2></div>${settingsClose}</div>
      <div id="tools-body"></div><p role="status" id="tools-message"></p>
    </dialog>
    <dialog id="workspace-dialog" class="choice pv" aria-labelledby="workspace-title" aria-describedby="workspace-note">
      <div class="choice-head pv-head"><span class="pv-badge"><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M3 7v12h18V6H11L9 4H3ZM3 9h18"/></svg></span><div><h2 id="workspace-title" tabindex="-1" autofocus>当前对话的工作区</h2><small>仅影响新派的 Git 任务</small></div>${settingsClose}</div>
      <div class="workspace-scroll">
      <div class="workspace-options">
        <button type="button" data-chat-ws="auto" aria-pressed="false">
          <span>智能决定</span><small>空闲时原地编辑，并发写入时使用 Worktree。</small>
        </button>
        <button type="button" data-chat-ws="in-place" aria-pressed="false">
          <span>始终原地</span><small>直接修改当前项目的文件。</small>
        </button>
        <button type="button" data-chat-ws="worktree" aria-pressed="false">
          <span>始终 Worktree</span><small>在独立的 Git 工作副本中编辑。</small>
        </button>
      </div>
      <div class="pv-note workspace-note"><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v5M12 8v.2"/></svg><span><span id="workspace-description"></span> <span id="workspace-note">运行中和续跑的任务保留原目录。</span></span></div>
      <details id="workspace-location" hidden></details>
      <details id="workspace-advanced" open hidden>
        <summary>${slidersIcon}<span></span><small></small></summary>
        <div class="location-body">
          <p id="parallel-writes-warning"></p>
          <label><input type="checkbox" role="switch" id="parallel-writes" aria-describedby="parallel-writes-warning"><span></span></label>
        </div>
      </details>
      </div>
      <button type="button" class="settings-link" data-dsh-options="chat">${slidersIcon}<span>DSH 工作区与长期目标</span><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg></button>
      <p id="workspace-status" class="choice-notice" role="status" hidden></p>
    </dialog>
    <dialog id="defaults-dialog" class="choice pv" aria-labelledby="defaults-title">
      <div class="choice-head pv-head"><span class="pv-badge"><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M3 6h4m4 0h10M3 12h11m4 0h3M3 18h4m4 0h10M7 6a2 2 0 1 0 4 0 2 2 0 1 0-4 0M14 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0M7 18a2 2 0 1 0 4 0 2 2 0 1 0-4 0"/></svg></span><div><h2 id="defaults-title" tabindex="-1" autofocus>新对话默认配置</h2><small>通用设置与执行器偏好</small></div>${settingsClose}</div>
      <div class="pv-tabs" id="defaults-tabs" role="tablist" aria-labelledby="defaults-title">
        <button type="button" id="defaults-tab-general" role="tab" aria-controls="defaults-page-general" data-default-tab="general" aria-selected="true" tabindex="0">通用</button>
        <button type="button" id="defaults-tab-codex" role="tab" aria-controls="defaults-page-codex" data-default-tab="codex" aria-selected="false" tabindex="-1">Codex</button>
        <button type="button" id="defaults-tab-dsh" role="tab" aria-controls="defaults-page-dsh" data-default-tab="dsh" aria-selected="false" tabindex="-1">DSH</button>
      </div>
      <div id="defaults-body">
        <div id="defaults-page-general" class="pv-page" role="tabpanel" aria-labelledby="defaults-tab-general">
          <section id="defaults-policy" class="model-section" aria-labelledby="defaults-policy-label" hidden>
          <div class="model-field-heading"><span id="defaults-policy-label">派单策略</span></div>
          <div class="defaults-seg" role="group" aria-labelledby="defaults-policy-label" aria-describedby="defaults-policy-note">
            <button type="button" data-dispatch-policy="proactive" aria-pressed="false">主动派单</button>
            <button type="button" data-dispatch-policy="on-demand" aria-pressed="false">仅点名派单</button>
          </div>
          <small class="model-note" id="defaults-policy-note" aria-live="polite"></small>
        </section>
          <section class="model-section" aria-labelledby="defaults-exec-label">
          <div class="model-field-heading"><span id="defaults-exec-label">默认执行器</span></div>
          <div class="defaults-seg" role="group" aria-labelledby="defaults-exec-label">
            <button type="button" data-default-exec="ask" aria-pressed="true">首单询问</button>
            <button type="button" data-default-exec="codex" aria-pressed="false">Codex</button>
            <button type="button" data-default-exec="dsh" aria-pressed="false">DSH</button>
          </div>
          <small class="model-note">需要派单时使用此选择。只有一个执行器可用时会自动使用它。</small>
        </section>
          <section class="model-section" aria-labelledby="defaults-ws-label">
          <div class="model-field-heading"><span id="defaults-ws-label">默认工作区（Git 仓库）</span></div>
          <div class="defaults-seg" role="group" aria-labelledby="defaults-ws-label" aria-describedby="defaults-ws-note">
            <button type="button" data-default-ws="auto" aria-pressed="false">智能决定</button>
            <button type="button" data-default-ws="in-place" aria-pressed="false">始终原地</button>
            <button type="button" data-default-ws="worktree" aria-pressed="true">始终 Worktree</button>
          </div>
          <small class="model-note" id="defaults-ws-note" aria-live="polite"></small>
        </section>
        </div>
        <div id="defaults-page-codex" class="pv-page" role="tabpanel" aria-labelledby="defaults-tab-codex" hidden>
          <section class="model-section" aria-labelledby="defaults-speed-label">
          <div class="model-field-heading"><span id="defaults-speed-label">Codex 默认速度</span></div>
          <div class="defaults-seg" role="group" aria-labelledby="defaults-speed-label">
            <button type="button" data-default-speed="inherit" aria-pressed="true">随配置</button>
            <button type="button" data-default-speed="standard" aria-pressed="false">标准</button>
            <button type="button" data-default-speed="fast" aria-pressed="false">Fast</button>
          </div>
        </section>
          <section id="defaults-transport" class="model-section" aria-labelledby="defaults-transport-label" hidden>
          <div class="model-field-heading"><span id="defaults-transport-label">Codex 传输模式</span></div>
          <div class="defaults-seg" role="group" aria-labelledby="defaults-transport-label" aria-describedby="defaults-transport-note">
            <button type="button" data-codex-transport="app-server">app-server</button>
            <button type="button" data-codex-transport="exec">exec</button>
          </div>
          <small class="model-note" id="defaults-transport-note"><strong>所有对话的新派单和续派都生效。</strong> <span id="defaults-transport-detail" aria-live="polite"></span></small>
        </section>
          <section id="defaults-auto-read" class="model-section" aria-labelledby="auto-read-label" hidden>
          <button type="button" id="codex-auto-read" class="model-field-heading fast-switch" role="switch" aria-checked="false" aria-labelledby="auto-read-label" aria-describedby="auto-read-note">
            <span id="auto-read-label">Codex 派单成功后自动标为已读</span>
            <span class="fast-track" aria-hidden="true"><span class="fast-thumb"></span></span>
          </button>
          <small class="model-note" id="auto-read-note" aria-live="polite"></small>
        </section>
          <div class="defaults-model-links"><button type="button" class="defaults-model-btn" data-open-global-model="codex" aria-controls="model-settings" aria-haspopup="dialog">
              <span class="pv-badge"><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="m12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5"/></svg></span><span>默认模型与思考强度<small id="defaults-codex-summary">跟随配置，思考强度：智能分档</small></span><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg>
            </button></div>
        </div>
        <div id="defaults-page-dsh" class="pv-page" role="tabpanel" aria-labelledby="defaults-tab-dsh" hidden>
          <section id="defaults-receipts" class="model-section" aria-labelledby="defaults-receipt-label" hidden>
          <div class="model-field-heading"><span id="defaults-receipt-label">DSH 全局默认回执</span></div>
          <div class="defaults-seg" role="group" aria-labelledby="defaults-receipt-label">
            <button type="button" data-default-receipt="normal">正常通知</button>
            <button type="button" data-default-receipt="silent">静默完成</button>
          </div>
          <small class="model-note">对继承全局设置的聊天生效。静默仅跳过事件模式的普通成功通知。</small>
        </section>
          <div class="defaults-model-links"><button type="button" class="defaults-model-btn" data-open-global-model="dsh" aria-controls="model-settings" aria-haspopup="dialog">
              <span class="pv-badge"><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="m12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5"/></svg></span><span>默认模型与思考强度<small id="defaults-dsh-summary">跟随配置，思考强度：智能分档</small></span><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg>
            </button>
            <button type="button" class="defaults-model-btn" data-dsh-options="global" aria-controls="dispatch-tools" aria-haspopup="dialog">
              <span class="pv-badge"><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M3 7v12h18V6H11L9 4H3ZM3 9h18"/></svg></span><span>工作区与长期目标<small id="defaults-workspace-summary">Agent 模式与审查权限</small></span><svg class="pv-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg>
            </button></div>
        </div>
      </div>
      <div class="model-settings-footer">
        <small id="defaults-pending"></small>
        <p id="defaults-status" class="choice-notice" role="status" hidden></p>
        <button id="defaults-confirm" type="button">保存</button>
      </div>
    </dialog>
    <dialog id="first-choice" class="choice" aria-labelledby="choice-title" aria-describedby="choice-summary">
      <div class="choice-head"><span class="choice-origin"><span class="choice-origin-icon" id="choice-source" aria-hidden="true"></span>Antigravity</span><button type="button" class="language-pill" aria-haspopup="dialog" aria-controls="language-dialog" data-open-language>${languageIcon}Language / 语言</button></div>
      <h2 id="choice-title" tabindex="-1" autofocus>这次任务派给谁？</h2>
      <p id="choice-summary" class="choice-summary"></p>
      <div id="choice-followup"></div>
      <label id="pending-receipt" class="receipt-choice" hidden>本单 DSH 回执<select id="pending-receipt-value">
        <option value=""></option><option value="normal">正常通知</option><option value="silent">静默完成</option>
      </select></label>
      <small class="model-note" id="pending-receipt-hint" hidden></small>
      <p id="choice-model" class="choice-note" hidden></p>
      <p id="choice-worktree" class="choice-note" hidden></p>
      <label class="workspace-warning" hidden><input id="workspace-exception" type="checkbox"><span></span></label>
      <div class="choice-actions">
        <button type="button" data-pick="codex" class="choice-pick" aria-label="派给 Codex"><span class="pick-medal" id="choice-codex" aria-hidden="true"></span><span class="pick-name">派给 Codex<small>Codex CLI</small></span><span class="pick-arrow">${arrow}</span></button>
        <button type="button" data-pick="dsh" class="choice-pick" aria-label="派给 DSH"><span class="pick-medal" id="choice-dsh" aria-hidden="true"></span><span class="pick-name">派给 DSH<small>DeepSeek Harness</small></span><span class="pick-arrow">${arrow}</span></button>
      </div>
      <div id="choice-speed" class="choice-foot">
        <button id="choice-effort" type="button" aria-haspopup="dialog" aria-controls="model-settings">${slidersIcon}<span id="choice-effort-label">设置 Codex 思考强度</span></button>
        <button id="choice-dsh-settings" type="button" data-executor="dsh" aria-haspopup="dialog" aria-controls="model-settings" hidden>${slidersIcon}设置 DSH 思考强度</button>
        ${fastControl("本单 Codex Fast")}
      </div>
      <p class="choice-note">本对话会记住选择，之后可在顶栏改派。</p>
      <button type="button" class="settings-link extra-link" data-dsh-options="chat">${slidersIcon}<span>DSH 工作区与长期目标</span></button>
      <div id="choice-notice" class="choice-notice" role="status"></div>
      <div class="choice-footer">
        <button id="cancel-pending" type="button">${trashIcon}撤销这笔待派单</button>
        <button type="button" data-retry class="retry-detect" hidden>重试检测</button>
      </div>
    </dialog>
    <div id="route-notice" class="route-notice" role="status" tabindex="-1" hidden><span id="route-message"></span>
      <button type="button" data-retry class="retry-detect" hidden>重试检测</button>
    </div>
    <div class="ef-dialogue-stage">
      <div class="ef-stage-field" aria-hidden="true">
        <span class="ef-field-cover"></span>
        <span class="ef-field-edge">MONITOR // TELEMETRY</span>
      </div>
      <div id="chat-scroll" class="chat-scroll">
        <div id="chat-feed" class="chat-feed"></div>
      </div>
      <div id="branch-dock"></div>
    </div>
    <div id="cli-footer" class="cli-footer">
      <button class="cli-badge" id="cli-badge" type="button" aria-haspopup="dialog" hidden>
        <span id="cli-version"></span><strong id="cli-new"></strong>
      </button>
      <div class="cli-footer-quota">
        <button id="codex-quota-btn" type="button" popovertarget="codex-quota-card" aria-controls="codex-quota-card" aria-haspopup="dialog" aria-expanded="false">
          <svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" aria-hidden="true"><path d="M3.5 13.5a6.5 6.5 0 1 1 11 0H3.5ZM9 10l2.6-3"/></svg>
          <span>额度暂无</span>
        </button>
        <section id="codex-quota-card" popover="auto" role="dialog" aria-labelledby="codex-quota-heading">
          <div class="quota-head">
            <h2 id="codex-quota-heading">Codex 剩余额度</h2>
            <button type="button" class="quota-close" popovertarget="codex-quota-card" popovertargetaction="hide" aria-label="关闭额度详情" autofocus>×</button>
          </div>
          <div class="quota-plan" hidden></div>
          <div class="quota-empty">本机 Codex 日志中暂无额度记录。</div>
          <div class="quota-window" hidden>
            <div class="quota-window-head"><strong id="quota-primary-label">主窗口</strong><span class="quota-value"></span></div>
            <meter min="0" max="100" aria-labelledby="quota-primary-label"></meter>
            <div class="quota-reset"></div><time></time>
          </div>
          <div class="quota-window" hidden>
            <div class="quota-window-head"><strong id="quota-secondary-label">次窗口</strong><span class="quota-value"></span></div>
            <meter min="0" max="100" aria-labelledby="quota-secondary-label"></meter>
            <div class="quota-reset"></div><time></time>
          </div>
          <div class="quota-source"><time class="quota-updated" hidden></time><span>基于本机最新 Codex 日志</span></div>
        </section>
      </div>
      <small id="monitor-version"></small>
    </div>
  </section>
</div>
<script>${js}</script>
</body>
</html>`;

const outPath = path.join(outDir, 'app.html');
fs.writeFileSync(outPath, html, 'utf8');
console.log(`Built ${outPath} (${Buffer.byteLength(html, 'utf8')} bytes)`);
