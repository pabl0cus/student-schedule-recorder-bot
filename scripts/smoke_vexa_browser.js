// Offline video/audio source using the browser bundled with the pinned Vexa image.
const { launchPersistentBrowser } = require('/app/core/meetings/modules/remote-browser/dist/browser.js');
const { getJoinBrowserArgs } = require('/app/core/meetings/modules/join/dist/browser-args.js');
const assert = require('node:assert/strict');
(async () => {
  const {context, page} = await launchPersistentBrowser({
    dataDir: process.env.KPI_SMOKE_BROWSER_DIR,
    args: getJoinBrowserArgs(),
  });
  async function checkFullscreen() {
    const viewport = await page.evaluate(() => [innerWidth, innerHeight]);
    assert.deepEqual(viewport, [1920, 1080], 'Browser toolbar must not reduce the viewport');
  }
  await checkFullscreen();
  await page.setContent('<html><body style="margin:0;background:#17436c;color:white;font:70px sans-serif"><p>KPI Vexa offline capture</p><canvas width="1000" height="600"></canvas></body></html>');
  await page.evaluate(({frequency, color}) => {
    const canvas = document.querySelector('canvas'), c = canvas.getContext('2d');
    let i = 0;
    setInterval(() => {
      c.fillStyle = color; c.fillRect(0,0,1000,600);
      c.fillStyle = 'white'; c.font = '40px sans-serif'; c.fillText(String(i++), 50, 80);
    }, 100);
    const audio = new AudioContext(), tone = audio.createOscillator();
    tone.frequency.value = frequency; tone.connect(audio.destination); tone.start();
    window.testAudio = audio;
  }, {frequency: Number(process.env.KPI_SMOKE_FREQUENCY || 440), color: process.env.KPI_SMOKE_COLOR || '#ff0000'});
  console.log('READY');
  process.stdin.resume();
  process.stdin.once('data', async () => {
    try { await checkFullscreen(); await context.close(); process.exit(0); }
    catch (error) { console.error(error.message); await context.close(); process.exit(1); }
  });
})().catch(() => {console.error('Offline browser failed'); process.exit(1);});
