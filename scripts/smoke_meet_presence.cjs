// Real Chromium + local HTML only; network is disabled by the Docker runner.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {launchPersistentBrowser} = require('/app/core/meetings/modules/remote-browser/dist/browser.js');
const {getJoinBrowserArgs} = require('/app/core/meetings/modules/join/dist/browser-args.js');
const {readMeetPresence} = require('/opt/kpi-recorder/deploy/meet-presence.cjs');

(async () => {
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'kpi-meet-presence-'));
  process.env.VEXA_DATA_DIR = folder;
  process.env.VEXA_BOT_CONFIG = JSON.stringify({platform: 'google_meet', meeting_id: 42, nativeMeetingId: 'abc-defg-hij'});
  const {context, page} = await launchPersistentBrowser({dataDir: path.join(folder, 'browser'), args: getJoinBrowserArgs()});
  const leave = '<button aria-label="Leave call">call_end</button>';
  const people = count => `<div><div>${count}</div><button aria-label="Show everyone">people</button></div>`;
  const cases = [
    [people(1), {in_call: false, participant_count: null}],
    [leave + people(15), {in_call: true, participant_count: 15}],
    [leave + people(1), {in_call: true, participant_count: 1}],
    [leave + '<button aria-label="People (2)">people</button>', {in_call: true, participant_count: 2}],
    [leave + '<button aria-label="Participants - 1">people</button>', {in_call: true, participant_count: 1}],
    [leave + '<div data-participant-id="self">You</div>', {in_call: true, participant_count: null}],
    [leave + '<div><span style="display:none">1</span><button aria-label="People">people</button></div>', {in_call: true, participant_count: null}],
    [leave + '<div><button aria-label="People">people</button><button aria-label="Chat">1</button></div>', {in_call: true, participant_count: null}],
    [leave + people(0), {in_call: true, participant_count: null}],
    [leave + people(1) + people(5), {in_call: true, participant_count: 5}],
  ];
  try {
    for (const [html, expected] of cases) {
      await page.setContent(html);
      assert.deepEqual(await page.evaluate(readMeetPresence), expected);
    }
    await page.route('**/*', route => route.fulfill({contentType: 'text/html', body: leave + people(2)}));
    await page.goto('https://meet.google.com/abc-defg-hij');
    async function sampleMatches(expected) {
      for (let i = 0; i < 40; i++) {
        try {
          const sample = JSON.parse(await fs.readFile(path.join(folder, 'meet-presence-42.json'), 'utf8'));
          if (sample.participant_count === expected && sample.meeting_id === 42) return sample;
        } catch {}
        await new Promise(resolve => setTimeout(resolve, 100));
      }
      throw Error('Presence publisher did not report expected count');
    }
    assert.equal((await sampleMatches(2)).in_call, true);
    await page.setContent(leave + people(1));
    assert.equal((await sampleMatches(1)).in_call, true);
    await page.goto('https://meet.google.com/xyz-abcd-efg');
    assert.equal((await sampleMatches(null)).in_call, false);
    console.log(JSON.stringify({dom_cases: cases.length, real_browser_publisher: 'passed', wrong_meeting: 'ignored'}));
  } finally { await context.close(); await fs.rm(folder, {recursive: true, force: true}); }
})().catch(error => {console.error(error.message); process.exit(1);});
