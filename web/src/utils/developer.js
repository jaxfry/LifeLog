// Developer surfaces (system health, scheduler, configuration,
// capability grids) are ops tools, not user interface
// (STUPIDITY item 24). One flag, off by default, shared by the nav
// and every page that would otherwise render health taxonomy.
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
}
