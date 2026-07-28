// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

// The dashboard stylesheet, lifted verbatim from the local generator in
// .claude/sitrep/sitrep.sh. Kept as a TS string rather than a .css import so no
// bundler loader rule is needed for it to inline into the page.

export const styles = `
:root{--bg:#0B0D10;--s1:#11151B;--s2:#161C25;--s3:#1D2531;--line:#2A323D;--amber:#FFB454;--amberdim:#FFD9A0;--teal:#5FD3C4;--coral:#FF8C6B;--violet:#9B8CFF;--ink:#E9E5D9;--mute:#97A0AB;--serif:'Fraunces',Georgia,serif;--sans:'Hanken Grotesk',-apple-system,system-ui,sans-serif}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);font-size:14px;line-height:1.45;-webkit-font-smoothing:antialiased}
.wrap{max-width:1180px;margin:0 auto;padding:24px 22px 60px}
header{display:flex;align-items:center;gap:18px;flex-wrap:wrap;padding-bottom:18px;border-bottom:1px solid var(--line);margin-bottom:22px}
.wv{display:flex;gap:3px;align-items:center;height:30px}
.wv span{width:8px;background:var(--amber);border-radius:4px;height:40%;animation:wv 1.1s ease-in-out infinite alternate}
@keyframes wv{from{height:22%}to{height:92%}}
@keyframes pulse{from{opacity:.62}to{opacity:1}}
.mark{font-family:var(--serif);font-weight:900;letter-spacing:.14em;font-size:22px}
.mark .dot{color:var(--amber)}
.sub{font-family:var(--serif);font-weight:600;color:var(--amber);letter-spacing:.28em;font-size:12px;text-transform:uppercase}
.meta{margin-left:auto;text-align:right;color:var(--mute);font-size:12px}
.meta b{color:var(--ink);font-weight:600}
h2{font-family:var(--serif);font-weight:600;font-size:15px;color:var(--amberdim);margin:28px 0 12px}
.grid{display:grid;gap:14px}
.cards{grid-template-columns:repeat(auto-fit,minmax(210px,1fr))}
.card{background:var(--s1);border:1px solid var(--line);border-radius:14px;padding:16px}
.card .k{color:var(--mute);font-size:11px;letter-spacing:.08em;text-transform:uppercase}
.card .v{font-family:var(--serif);font-size:26px;font-weight:600;margin-top:4px}
.pill{display:inline-flex;align-items:center;gap:8px;padding:6px 13px;border-radius:999px;font-weight:700;font-size:13px}
.pill.run{background:rgba(95,211,196,.14);color:var(--teal);border:1px solid rgba(95,211,196,.4)}
.pill.pause{background:rgba(255,140,107,.14);color:var(--coral);border:1px solid rgba(255,140,107,.4)}
.dotwrap{display:flex;gap:9px;flex-wrap:wrap;margin-top:10px}
.rn{display:flex;align-items:center;gap:7px;font-size:12px;color:var(--mute);background:var(--s2);border:1px solid var(--line);border-radius:9px;padding:5px 9px}
.led{width:8px;height:8px;border-radius:50%;background:#3a434f}
.led.on{background:var(--teal);box-shadow:0 0 8px rgba(95,211,196,.8)}
.led.busy{background:var(--amber);box-shadow:0 0 8px rgba(255,180,84,.85)}
.bar{height:9px;background:var(--s3);border-radius:999px;overflow:hidden;display:flex}
.bar>i{display:block;height:100%;flex:0 0 auto;background:linear-gradient(90deg,var(--amber),var(--amberdim))}
.bar>i.c{background:linear-gradient(90deg,var(--amber),var(--amberdim))}
.bar>i.d{background:repeating-linear-gradient(115deg,rgba(255,180,84,.5) 0 5px,rgba(255,180,84,.14) 5px 10px)}
.bar>i.g{background:linear-gradient(90deg,var(--violet),#B7ACFF);animation:pulse 1.9s ease-in-out infinite alternate}
.bar>i.r{background:var(--teal)}
.bar>i.k{background:repeating-linear-gradient(115deg,#3d4652 0 5px,#2f3742 5px 10px)}
.bar>i.h{background:var(--coral)}
.legend{display:flex;gap:15px;align-items:center;flex-wrap:wrap;color:var(--mute);font-size:11px;margin:2px 0 14px}
.legend span{display:flex;align-items:center;gap:6px}
.legend b{display:block;width:20px;height:9px;border-radius:999px}
.legend .c{background:linear-gradient(90deg,var(--amber),var(--amberdim))}
.legend .d{background:repeating-linear-gradient(115deg,rgba(255,180,84,.5) 0 5px,rgba(255,180,84,.14) 5px 10px)}
.legend .g{background:linear-gradient(90deg,var(--violet),#B7ACFF)}
.legend .r{background:var(--teal)}
.legend .k{background:repeating-linear-gradient(115deg,#3d4652 0 5px,#2f3742 5px 10px)}
.legend .h{background:var(--coral)}
.ms{display:flex;align-items:center;gap:12px;margin:9px 0;flex-wrap:wrap}
.ms .break{flex-basis:100%;margin:-1px 0 6px 262px;display:flex;gap:14px;font-size:10.5px;color:var(--mute)}
.ms .bd{display:flex;align-items:center;gap:5px}
.ms .bd:before{content:"";width:7px;height:7px;border-radius:50%;background:var(--mute)}
.ms .bd.g:before{background:var(--violet)}
.ms .bd.r:before{background:var(--teal)}
.ms .bd.k:before{background:#4a5563}
.ms .bd.h:before{background:var(--coral)}
.ms .name{width:250px;flex:0 0 250px;font-size:13px}
.ms .promo.shut{color:var(--mute);border-color:var(--line);background:var(--s2)}
.ms .promo{margin-left:8px;font-size:10px;letter-spacing:.07em;text-transform:uppercase;color:var(--teal);border:1px solid rgba(95,211,196,.45);background:rgba(95,211,196,.12);border-radius:999px;padding:1px 7px}
.ms .name.done{color:var(--mute)}
.ms .bar{flex:1}
.ms .num{width:104px;flex:0 0 104px;text-align:right;color:var(--mute);font-size:12px;font-variant-numeric:tabular-nums}
.epics{grid-template-columns:repeat(auto-fit,minmax(250px,1fr))}
.epic .t{font-size:13px;font-weight:600;margin-bottom:9px}
.epic .t .n{color:var(--amber)}
.epic .rowb{display:flex;align-items:center;gap:10px}
.epic .rowb .num{color:var(--mute);font-size:12px;flex:0 0 46px;text-align:right;font-variant-numeric:tabular-nums}
.board{grid-template-columns:repeat(5,1fr)}
@media(max-width:900px){.board{grid-template-columns:repeat(2,1fr)}}
.col{background:var(--s1);border:1px solid var(--line);border-radius:14px;padding:13px;min-height:70px}
.col h3{margin:0 0 10px;font-size:11px;letter-spacing:.09em;text-transform:uppercase;display:flex;justify-content:space-between;align-items:center}
.col h3 .c{background:var(--s3);color:var(--ink);border-radius:999px;padding:1px 8px;font-size:11px}
.col.ready h3{color:var(--teal)}.col.prog h3{color:var(--amber)}.col.test h3{color:var(--amberdim)}.col.block h3{color:var(--coral)}.col.done h3{color:var(--mute)}
.chip{background:var(--s2);border:1px solid var(--line);border-radius:9px;padding:8px 10px;margin-bottom:7px}
.chip .id{color:var(--amber);font-weight:700;font-size:12px}
.chip .ti{font-size:12px;color:var(--ink);margin-top:2px;line-height:1.3}
.chip .mtag{font-size:10px;color:var(--mute);margin-top:4px}
.pr{display:flex;align-items:center;gap:11px;background:var(--s1);border:1px solid var(--line);border-radius:11px;padding:10px 13px;margin-bottom:8px}
.pr .st{width:9px;height:9px;border-radius:50%;flex:0 0 9px;background:#3a434f}
.st.g{background:var(--teal)}.st.r{background:var(--coral)}.st.p{background:var(--amber)}
.pr .id{color:var(--amber);font-weight:700;font-size:12px}
.pr .ti{font-size:13px;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pr .rv{font-size:10px;color:var(--mute);letter-spacing:.05em;text-transform:uppercase}
.mg{font-size:12.5px;color:var(--mute);padding:5px 0;border-bottom:1px solid var(--s2)}
.mg .id{color:var(--teal);font-weight:600}
.empty{color:var(--mute);font-size:12px;font-style:italic;padding:4px 2px}
details{margin-top:10px}summary{color:var(--mute);font-size:12px;cursor:pointer}
pre{background:var(--s2);border:1px solid var(--line);border-radius:9px;padding:11px;overflow:auto;font-size:11.5px;color:var(--amberdim)}
.foot{margin-top:34px;color:var(--mute);font-size:11px;text-align:center}
`
