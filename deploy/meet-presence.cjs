const fs = require('node:fs/promises');
const path = require('node:path');

// Runs in the page. Only an explicit total from the People control is evidence;
// visible video tiles are not a roster (presentation mode hides most of them).
function readMeetPresence() {
  const visible = element => element.getClientRects().length > 0
    && getComputedStyle(element).visibility !== 'hidden';
  const controls = [...document.querySelectorAll('button, [role="button"]')].filter(visible);
  const label = element => element.getAttribute('aria-label') || element.getAttribute('data-tooltip') || '';
  const inCall = controls.some(element => /leave (?:the )?call|hang up/i.test(label(element)));
  if (!inCall) return {in_call: false, participant_count: null};
  const people = controls.filter(element => /^(?:people|participants|meeting participants|show everyone|show people|view people)\b/i.test(label(element)));
  const counts = [];
  const add = value => {
    if (/^\d{1,5}$/.test(value.trim())) {
      const count = Number(value.trim());
      if (count > 0 && count <= 10000) counts.push(count);
    }
  };
  for (const control of people) {
    const match = label(control).match(/^(?:people|participants|meeting participants)\s*[-:(]?\s*(\d{1,5})\b/i);
    if (match) add(match[1]);
    let root = control;
    for (let depth = 0; root && depth < 3; depth++, root = root.parentElement) {
      if (root !== control && root.querySelectorAll('button, [role="button"]').length !== 1) break;
      for (const child of [root, ...root.querySelectorAll('*')]) {
        if (visible(child) && child.children.length === 0) add(child.textContent || '');
      }
    }
  }
  return {in_call: true, participant_count: counts.length ? Math.max(...counts) : null};
}

function watchMeetParticipants(context, invocation, folder = process.env.VEXA_DATA_DIR || '/recordings') {
  if (invocation.platform !== 'google_meet' || !Number.isSafeInteger(invocation.meeting_id)
      || invocation.meeting_id <= 0) return;
  const nativeId = invocation.nativeMeetingId;
  if (!/^[a-z]{3}-[a-z]{4}-[a-z]{3}$/.test(nativeId || '')) return;
  const target = path.join(folder, `meet-presence-${invocation.meeting_id}.json`);
  const temporary = target + `.${process.pid}.tmp`;
  let closed = false, timer;
  const tick = async () => {
    try {
      const pages = context.pages().filter(page => {
        try {
          const url = new URL(page.url());
          return url.hostname === 'meet.google.com' && url.pathname.replace(/\/$/, '') === '/' + nativeId;
        } catch { return false; }
      });
      let presence = {in_call: false, participant_count: null};
      if (pages.length === 1) presence = await pages[0].evaluate(readMeetPresence);
      if (!closed) {
        await fs.writeFile(temporary, JSON.stringify({
          meeting_id: invocation.meeting_id, observed_at: Date.now() / 1000, ...presence,
        }), {mode: 0o600});
        await fs.rename(temporary, target);
      }
    } catch { /* Navigation or unreadable UI is unknown; an old sample expires in the worker. */ }
    finally { if (!closed) { timer = setTimeout(tick, 2000); timer.unref(); } }
  };
  context.once('close', () => { closed = true; clearTimeout(timer); });
  void tick();
}

module.exports = {readMeetPresence, watchMeetParticipants};
