// Apply only in Vexa's bot process. Use the same Playwright instance as its
// browser module; keep upstream sources and the meeting join logic unchanged.
const { createRequire } = require('node:module');
const requireVexa = createRequire('/app/core/meetings/modules/remote-browser/dist/browser.js');
const { chromium } = requireVexa('playwright-extra');
const { watchMeetParticipants } = require('./meet-presence.cjs');
const launch = chromium.launchPersistentContext.bind(chromium);
chromium.launchPersistentContext = async (profile, options = {}) => {
  const context = await launch(profile, {
    ...options,
    args: [...(options.args || []), '--kiosk', '--start-fullscreen',
      '--window-position=0,0', '--window-size=1920,1080'],
  });
  try { watchMeetParticipants(context, JSON.parse(process.env.VEXA_BOT_CONFIG || '{}')); }
  catch { /* Vexa validates its own invocation; never log the secret-bearing config. */ }
  return context;
};
