// Loaded ahead of the stylesheet, so the page never flashes the wrong theme.
(() => {
  const COOKIE = "circadiand_theme";
  const MAX_AGE_SECONDS = 365 * 24 * 60 * 60;
  const DARK = "dark";
  const LIGHT = "light";

  const root = document.documentElement;
  const saved = document.cookie
    .split("; ")
    .find((pair) => pair.startsWith(`${COOKIE}=`))
    ?.slice(COOKIE.length + 1);
  root.dataset.theme = saved === LIGHT ? LIGHT : DARK;

  const other = () => (root.dataset.theme === DARK ? LIGHT : DARK);

  document.addEventListener("DOMContentLoaded", () => {
    const button = document.getElementById("theme-toggle");
    const label = () => {
      button.title = `Switch to ${other()} theme`;
      button.setAttribute("aria-label", button.title);
    };

    button.addEventListener("click", () => {
      root.dataset.theme = other();
      document.cookie =
        `${COOKIE}=${root.dataset.theme}; Max-Age=${MAX_AGE_SECONDS}; SameSite=Lax`;
      label();
    });
    label();
  });
})();
