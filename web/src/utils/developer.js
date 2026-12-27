// Developer surfaces (system health, scheduler, configuration,
// capability grids) are ops tools, not user interface
// (STUPIDITY item 24). One flag, off by default, shared by the nav
// and every page that would otherwise render health taxonomy.
// The only switch lives in Settings (CW): the drawer never shows a
// developer checkbox to everyone, it only lists the tools once the
// flag is already on.
export const DEVELOPER_EVENT = 'lifelog:developer-changed';

export function developerEnabled() {
  try {
    return window.localStorage.getItem('lifelog:developer') === '1';
  } catch {
    return false;
  }
}

export function setDeveloperEnabled(on) {
  try {
    window.localStorage.setItem('lifelog:developer', on ? '1' : '0');
  } catch { /* flag just won't persist */ }
  // Same-tab listeners (nav, Settings) don't get a storage event.
  window.dispatchEvent(new Event(DEVELOPER_EVENT));
}
