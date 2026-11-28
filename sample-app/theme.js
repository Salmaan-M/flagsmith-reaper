const flagsmith = require('@flagsmith/flagsmith');

/**
 * Resolve UI theme configuration for the current user.
 * `dark_mode_beta` was an experimental theme that is now disabled/abandoned.
 */
function getThemeConfig(userPrefs = {}) {
  if (flagsmith.isFeatureEnabled('dark_mode_beta')) {
    // Dead branch from abandoned dark_mode_beta experiment
    return {
      theme: 'dark-beta',
      background: '#0b0f17',
      foreground: '#e2e8f0',
      accent: '#38bdf8',
      betaBanner: true,
    };
  } else {
    return {
      theme: userPrefs.theme || 'light',
      background: '#ffffff',
      foreground: '#0f172a',
      accent: '#2563eb',
      betaBanner: false,
    };
  }
}

module.exports = { getThemeConfig };
