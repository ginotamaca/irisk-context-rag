// Sets the page's light or dark scheme before it's drawn, so a dark page doesn't flash white while
// it loads. It does what Mantine's ColorSchemeScript does, with defaultColorScheme "auto", from a
// file instead of inline, because the page's Content-Security-Policy refuses inline script. The
// key and values must match Mantine's local storage colour scheme manager.
(function () {
  try {
    var saved = window.localStorage.getItem('mantine-color-scheme-value');
    var scheme =
      saved === 'light' || saved === 'dark'
        ? saved
        : window.matchMedia('(prefers-color-scheme: dark)').matches
          ? 'dark'
          : 'light';
    document.documentElement.setAttribute('data-mantine-color-scheme', scheme);
  } catch (error) {
    // Storage or matchMedia unavailable: Mantine sets the scheme once the page has loaded.
  }
})();
