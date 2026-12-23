/**
 * Resolve UI theme configuration for the current user.
 * `dark_mode_beta` was an experimental theme that is now disabled/abandoned.
 */
function getThemeConfig(userPrefs = {}) {
  return {
    theme: userPrefs.theme || 'light',
    background: '#ffffff',
    foreground: '#0f172a',
    accent: '#2563eb',
    betaBanner: false,
  };
}

module.exports = { getThemeConfig };
