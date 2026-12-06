// Erzeugt banner-light.svg aus banner.svg (dunkle Vorlage) und rendert beide als PNG.
// Aufruf: node docs/img/build.js   (braucht Playwright mit Chromium)
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

const dir = __dirname;
const dark = fs.readFileSync(path.join(dir, 'banner.svg'), 'utf8');

// Farbtausch dunkel -> hell (Tag)
const swaps = [
  ['stop-color="#040a17"', 'stop-color="#9ccaf5"'],
  ['stop-color="#0a1c36"', 'stop-color="#cfe6fb"'],
  ['stop-color="#0d2645"', 'stop-color="#eaf4fd"'],
  ['stop-color="#0b1a30"', 'stop-color="#e3edf7"'],
  ['stop-color="#03070f"', 'stop-color="#b8cadd"'],
  ['fill="#0c1f38" opacity="0.9"', 'fill="#8fb0d3" opacity="0.9"'],
  ['<g fill="#071426">', '<g fill="#4d6f8f">'],
  ['stroke="#1d4b7a" stroke-width="1" opacity="0.35"', 'stroke="#7d9cbd" stroke-width="1" opacity="0.35"'],
  ['fill="#e8f1fb" opacity="0.55"', 'fill="#ffffff" opacity="0.95"'],
  ['<stop offset="0" stop-color="#ffffff"/>\n      <stop offset="1" stop-color="#9fd4ff"/>', '<stop offset="0" stop-color="#0b2a4a"/>\n      <stop offset="1" stop-color="#1f6fb2"/>'],
  ['fill="#ffb35c">Truma LevelControl', 'fill="#d96f0a">Truma LevelControl'],
  ['<tspan fill="#9fd4ff">', '<tspan fill="#1f6fb2">'],
  ['fill="#a9bdd6">Gasfüllstand', 'fill="#3a5270">Gasfüllstand'],
  // Fenster: tagsüber dunkel getönt statt warm beleuchtet
  ['<stop offset="0" stop-color="#ffcf7a"/>', '<stop offset="0" stop-color="#3b4654"/>'],
  ['<stop offset="1" stop-color="#d9822b"/>', '<stop offset="1" stop-color="#151b23"/>'],
  // warmer Lichtschein unter dem Van nur nachts
  ['fill="#ffb35c" opacity="0.15"', 'fill="#ffb35c" opacity="0"'],
  ['<circle cx="1830" cy="95" r="30" fill="#fff6dc"/>', '<circle cx="1830" cy="95" r="34" fill="#ffd34d"/>'],
];
let light = dark;
for (const [a, b] of swaps) {
  if (!light.includes(a)) throw new Error('nicht gefunden: ' + a);
  light = light.split(a).join(b);
}
// Sterne aus, Schneeflocken grau-weiß, Titel ohne Leuchten
light = light.replace(/<g fill="#ffffff">\s*<circle cx="120"[\s\S]*?<\/g>/, '');
light = light.replace('fill="url(#titleGrad)" letter-spacing="2" filter="url(#glow)"', 'fill="url(#titleGrad)" letter-spacing="2"');
fs.writeFileSync(path.join(dir, 'banner-light.svg'), light);

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 2048, height: 768 } });
  for (const name of ['banner', 'banner-light']) {
    await page.goto('file://' + path.join(dir, name + '.svg'));
    await page.screenshot({ path: path.join(dir, name + '.png') });
  }
  await browser.close();
})();
